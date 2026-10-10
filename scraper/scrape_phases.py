# scraper/scrape_phases.py
"""Scrape-once phase functions extracted from jobs.py."""

from __future__ import annotations

import json
import os
import re
import time
import random
import datetime as dt
import uuid
from dataclasses import dataclass, field

from bs4 import BeautifulSoup
from selenium.common.exceptions import StaleElementReferenceException

import scraper.browser as browser
import scraper.facebook_parser as facebook_parser
from scraper.facebook_parser import check_keyword_filters
from scraper.notifications import send_alert
from scraper.vision import analyze_post_images_with_vision, download_images_base64
from scraper.db import (
    all_images_cached_with_no_match,
    get_exclude_keywords,
    get_required_keywords,
    insert_post_processing_log,
    load_db_keywords,
    load_existing_fb_post_ids,
    load_existing_signatures,
    load_expired_seen_signatures,
    record_seen_post,
)
from scraper.db_posts import save_posts
from scraper.browser import capture_element_screenshot_base64, dump_dom_via_js, dump_screenshot_for_debug
from scraper.config import get_settings
from scraper.logging import log, log_event
from scraper.state import health_state
from scraper.resilience import session_breaker
from scraper.runtime_state import runtime_state
from scraper.settings import RuntimeSettings
from scraper.freecycle import classify_freecycle_post
from scraper.matching_rules import matching_rules_fingerprint
from scraper.scrape_types import ScrapedCandidate, ScrapedMatch, TextMatchResult


def capture_scrape_debug_bundle(
    driver,
    group_name: str,
    group_url: str,
    reason: str,
    context: dict | None = None,
) -> str | None:
    """Capture a debug bundle on scrape failure. See jobs.py docstring."""
    try:
        base_dir = os.environ.get("SCRAPE_DEBUG_DIR", "data/debug/scrape")
        ts = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", group_name)[:30]
        reason_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", reason)[:30]
        bundle_dir = os.path.join(base_dir, f"{ts}_{slug}_{reason_slug}")
        os.makedirs(bundle_dir, exist_ok=True)

        try:
            dump_screenshot_for_debug(driver, os.path.join(bundle_dir, "screenshot.png"))
        except Exception as e:
            log(f"[debug-bundle] Screenshot failed: {e}")

        try:
            dump_dom_via_js(driver, os.path.join(bundle_dir, "dom.html"))
        except Exception as e:
            log(f"[debug-bundle] DOM dump failed: {e}")

        try:
            current_url = "unknown"
            try:
                current_url = driver.current_url
            except Exception:
                pass
            metadata = {
                "timestamp": ts,
                "group_name": group_name,
                "group_url": group_url,
                "current_url": current_url,
                "reason": reason,
                "context": context or {},
            }
            with open(os.path.join(bundle_dir, "metadata.json"), "w") as f:
                json.dump(metadata, f, indent=2)
        except Exception as e:
            log(f"[debug-bundle] Metadata write failed: {e}")

        log(f"[debug-bundle] Scrape debug bundle saved to {bundle_dir}")
        return bundle_dir
    except Exception as exc:
        log(f"[debug-bundle] Failed to capture scrape debug bundle: {exc}")
        return None


def _default_cycle_metrics() -> dict:
    return {
        "skipped_seen": 0,
        "rechecked_after_ttl": 0,
        "text_matches": 0,
        "vision_runs": 0,
        "vision_matches": 0,
        "extract_success": 0,
        "extract_stale_skips": 0,
        "extract_invalid_body_skips": 0,
        "extract_no_content_skips": 0,
        "expand_clicks": 0,
        "refresh_success": 0,
        "refresh_failed": 0,
    }


@dataclass
class ScrapeContext:
    conn: object
    group_id: int
    group_name: str
    group_url: str
    settings: RuntimeSettings
    run_id: str
    cycle_metrics: dict = field(default_factory=_default_cycle_metrics)


@dataclass
class FunnelState:
    existing_signatures: set
    existing_fb_post_ids: set
    expired_seen_signatures: set
    seen_signatures_this_cycle: set
    seen_fb_post_ids_this_cycle: set
    db_keywords: list
    exclude_keywords: list
    required_keywords: list
    rules_fingerprint: str = ""


def build_scrape_context(conn, group_id, group_name, group_url, settings=None, run_id=None) -> ScrapeContext:
    if run_id is None:
        run_id = f"run_{dt.datetime.now(dt.UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    if settings is None:
        settings = RuntimeSettings.load_from_db(conn)
    return ScrapeContext(
        conn=conn,
        group_id=group_id,
        group_name=group_name,
        group_url=group_url,
        settings=settings,
        run_id=run_id,
    )


def _positive_int_setting(settings, name: str, fallback_name: str, default: int = 25) -> int:
    value = getattr(settings, name, None)
    if not isinstance(value, int):
        value = getattr(settings, fallback_name, None)
    if not isinstance(value, int) or value <= 0:
        return default
    return value


def repair_session_if_needed(driver, conn, ctx: ScrapeContext) -> bool:
    """Return False to abort the group scrape."""
    group_name = ctx.group_name
    group_url = ctx.group_url
    browser.ensure_on_group_feed(driver, group_url)

    is_ok, reason = browser.check_session_status(driver)
    health_state.update(facebook_session_last_checked_at=dt.datetime.now(dt.UTC).isoformat())

    if not is_ok:
        log(f"[session] WARNING: {reason}")
        log_event("WARNING", "browser", "session_check_failed", f"Session check failed: {reason}")
        health_state.increment_failure("consecutive_facebook_session_failures")

        dialog_dismissed = browser.dismiss_continue_as_dialog(driver)
        if dialog_dismissed:
            log("[session] Continue dialog dismissed. Re-checking session status...")
            time.sleep(random.uniform(2, 4))
            is_ok, reason = browser.check_session_status(driver)
            if is_ok:
                runtime_state.set_session_status("OK")
                health_state.update(facebook_session_status="OK")
                health_state.reset_failure("consecutive_facebook_session_failures")
                session_breaker.record_success()
                log("[session] Session restored after dismissing Continue dialog.")
            else:
                log(f"[session] Still not OK after dismissing dialog: {reason}. Will attempt full re-login.")

        cookies_json_path = get_settings().COOKIES_JSON_PATH
        if not is_ok and os.path.exists(cookies_json_path):
            log("[session] Attempting cookie re-injection before password login...")
            if browser.reinject_cookies_and_refresh(driver, group_url):
                is_ok, reason = True, "OK"
                runtime_state.set_session_status("OK")
                health_state.update(facebook_session_status="OK")
                health_state.reset_failure("consecutive_facebook_session_failures")
                session_breaker.record_success()
            else:
                is_ok, reason = browser.check_session_status(driver)

        if not is_ok:
            checkpoint = browser.detect_risk_checkpoint(driver)
            if checkpoint:
                runtime_state.set_session_status(checkpoint)
                health_state.update(facebook_session_status=checkpoint)
                session_breaker.record_failure(checkpoint)
                log(f"[session] Stopping scrape cycle — {checkpoint}")

                screenshot_b64 = None
                try:
                    screenshot_b64 = driver.get_screenshot_as_base64()
                except Exception as ss_err:
                    log(f"[session] Failed to capture checkpoint screenshot: {ss_err}")

                try:
                    from scraper.login_debug import (
                        start_login_debug_attempt,
                        record_login_debug_stage,
                        finalize_login_debug_bundle,
                    )

                    attempt_id = start_login_debug_attempt(
                        conn, trigger="checkpoint_detected", target_group_url=group_url
                    )
                    record_login_debug_stage(conn, attempt_id, driver, stage="checkpoint_detected")
                    classification = browser.classify_login_page(driver)
                    final_status = "checkpoint"
                    if classification == "captcha":
                        final_status = "captcha"
                    finalize_login_debug_bundle(
                        conn=conn,
                        attempt_id=attempt_id,
                        status=final_status,
                        failure_stage="checkpoint_detected",
                        login_classification=classification,
                        session_status_reason=checkpoint,
                    )
                except Exception as bundle_err:
                    log(f"[login-debug] Failed to save checkpoint login debug bundle: {bundle_err}")

                capture_scrape_debug_bundle(
                    driver,
                    group_name,
                    group_url,
                    reason="login_checkpoint",
                    context={"checkpoint": checkpoint, "session_reason": reason},
                )
                send_alert(
                    conn,
                    "login_checkpoint",
                    checkpoint,
                    subject_prefix=group_name,
                    screenshot_base64=screenshot_b64,
                )
                return False

            settings = get_settings()
            email = settings.FB_EMAIL
            password = settings.FB_PASSWORD
            if email and password:
                log("[session] Attempting full credential re-login...")
                success = browser.attempt_auto_login(driver, conn, target_url=group_url)
                if success:
                    browser.ensure_on_group_feed(driver, group_url)
                    is_ok2, reason2 = browser.check_session_status(driver)
                    if is_ok2:
                        runtime_state.set_session_status("OK")
                        health_state.update(facebook_session_status="OK")
                        health_state.reset_failure("consecutive_facebook_session_failures")
                        session_breaker.record_success()
                        log("[session] Session restored after credential re-login.")
                        return True

                    runtime_state.set_session_status(reason2)
                    health_state.update(facebook_session_status=reason2)
                    session_breaker.record_failure(reason2)
                    log(f"[session] Still not OK after re-login: {reason2}")
                    capture_scrape_debug_bundle(
                        driver,
                        group_name,
                        group_url,
                        reason="post_relogin_still_failed",
                        context={"session_reason": reason2},
                    )
                    return False
                else:
                    runtime_state.set_session_status(reason)
                    health_state.update(facebook_session_status=reason)
                    session_breaker.record_failure(reason)
                capture_scrape_debug_bundle(
                    driver, group_name, group_url, reason="relogin_failed", context={"session_reason": reason}
                )
                return False
            else:
                runtime_state.set_session_status(reason)
                health_state.update(facebook_session_status=reason)
                session_breaker.record_failure(reason)
                log("[session] No FB_EMAIL/FB_PASSWORD configured. Cannot auto re-login.")
                capture_scrape_debug_bundle(
                    driver,
                    group_name,
                    group_url,
                    reason="logged_out_no_credentials",
                    context={"session_reason": reason},
                )
                send_alert(conn, "session_issue", reason, subject_prefix=group_name)
                return False
    else:
        runtime_state.set_session_status("OK")
        health_state.update(facebook_session_status="OK")
        health_state.reset_failure("consecutive_facebook_session_failures")
        session_breaker.record_success()

    return True


def scroll_and_prepare_feed(driver, ctx: ScrapeContext) -> dict:
    group_name = ctx.group_name
    group_url = ctx.group_url
    settings = ctx.settings
    scan_target = _positive_int_setting(settings, "scan_target_candidates", "max_new_posts_per_cycle")
    scroll_stats = browser.scroll_feed(
        driver,
        count=15,
        delay=2.5,
        target_candidates=scan_target,
        no_growth_limit=3,
        collector=facebook_parser.collect_post_containers,
    )
    log(f"[scrape] Scroll stats for '{group_name}': {scroll_stats}")
    if scroll_stats.get("final_candidate_count", 0) == 0:
        log(f"[scrape] WARNING: scroll produced 0 candidates for '{group_name}'")
        capture_scrape_debug_bundle(
            driver, group_name, group_url, reason="zero_scroll_candidates", context={"scroll_stats": scroll_stats}
        )
    facebook_parser.install_copy_link_hook(driver)
    return scroll_stats


def load_funnel_state(conn, ctx: ScrapeContext) -> FunnelState:
    group_url = ctx.group_url
    group_id = ctx.group_id
    group_name = ctx.group_name
    settings = ctx.settings
    db_keywords = load_db_keywords(conn, group_id)
    exclude_keywords = get_exclude_keywords(conn)
    required_keywords = get_required_keywords(conn)
    rules_fingerprint = matching_rules_fingerprint(
        db_keywords,
        exclude_keywords,
        required_keywords,
        vision_on_text_miss=settings.vision_on_text_miss,
    )
    existing_signatures = load_existing_signatures(
        conn,
        group_url,
        unmatched_recheck_hours=settings.unmatched_recheck_hours,
        rules_fingerprint=rules_fingerprint,
    )
    existing_fb_post_ids = load_existing_fb_post_ids(
        conn,
        group_url,
        unmatched_recheck_hours=settings.unmatched_recheck_hours,
        rules_fingerprint=rules_fingerprint,
    )
    expired_seen_signatures = load_expired_seen_signatures(
        conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours
    )
    seen_signatures_this_cycle = set()
    seen_fb_post_ids_this_cycle = set()

    log(f"[scrape] Active matching keywords for '{group_name}': {db_keywords}")
    log(f"[scrape] Active matching rules fingerprint: {rules_fingerprint}")
    if settings.unmatched_recheck_hours == 0:
        log("[scrape] Unmatched seen_posts TTL suppression is disabled for diagnostics (unmatched_recheck_hours=0)")
    if exclude_keywords:
        log(f"[scrape] Exclude keywords: {exclude_keywords}")
    if required_keywords:
        log(f"[scrape] Required keywords: {required_keywords}")
    return FunnelState(
        existing_signatures=existing_signatures,
        existing_fb_post_ids=existing_fb_post_ids,
        expired_seen_signatures=expired_seen_signatures,
        seen_signatures_this_cycle=seen_signatures_this_cycle,
        seen_fb_post_ids_this_cycle=seen_fb_post_ids_this_cycle,
        db_keywords=db_keywords,
        exclude_keywords=exclude_keywords,
        required_keywords=required_keywords,
        rules_fingerprint=rules_fingerprint,
    )


def extract_candidate(driver, container, idx: int, cycle_metrics: dict) -> ScrapedCandidate | None:
    """Compute a container's identity, expand any "See more" text, refresh
    the container if the DOM changed, and extract its post details.

    Returns `None` (after incrementing the relevant `cycle_metrics` counter)
    when the candidate should be silently skipped this round. Any other
    exception -- notably a malformed extraction result that fails to
    unpack -- is intentionally left to propagate to the caller, so it gets
    attributed to *this* candidate's iteration rather than being swallowed
    here (see the stale-locals regression test for `run_match_funnel`).
    """
    try:
        identity = facebook_parser.make_container_identity(container)
    except StaleElementReferenceException:
        log(f"[scrape] Candidate #{idx} went stale before see-more check; skipping.")
        cycle_metrics["extract_stale_skips"] += 1
        return None
    except Exception as e:
        log(f"[scrape] Error computing identity for candidate #{idx}: {e}")
        identity = {}

    clicks = 0
    try:
        clicks = facebook_parser.expand_post_text(driver, container)
        cycle_metrics["expand_clicks"] += clicks
    except StaleElementReferenceException:
        log(f"[scrape] Stale element during expand_post_text for candidate #{idx}; proceeding with refresh attempt")
    except Exception as e:
        log(f"[scrape] Error expanding See more: {e}")

    refreshed_container = container
    if clicks > 0:
        log(f"[scrape] Refreshed DOM due to {clicks} see-more clicks. Re-finding container...")
        try:
            refreshed = facebook_parser.refresh_container_after_dom_change(driver, container, identity)
            if refreshed:
                refreshed_container = refreshed
                cycle_metrics["refresh_success"] += 1
            else:
                cycle_metrics["refresh_failed"] += 1
                log(f"[scrape] Could not refresh container #{idx} after see-more click.")
        except StaleElementReferenceException:
            log("[scrape] Refreshed container check hit stale element; skipping candidate.")
            cycle_metrics["extract_stale_skips"] += 1
            return None
        except Exception as e:
            log(f"[scrape] Error during container refresh: {e}")

    try:
        extracted = facebook_parser.extract_post_from_container(refreshed_container)
    except StaleElementReferenceException:
        log(f"[scrape] Refreshed container #{idx} went stale during extraction; skipping.")
        cycle_metrics["extract_stale_skips"] += 1
        return None
    except Exception as e:
        log(f"[scrape] Error extracting post from container #{idx}: {e}")
        extracted = None

    if extracted is None:
        # Categorize invalid body vs no content
        try:
            html = refreshed_container.get_attribute("outerHTML")
            if html:
                soup = BeautifulSoup(html, "html.parser")
                raw_text = soup.get_text().strip()
                if not raw_text or len(raw_text) < 15:
                    cycle_metrics["extract_no_content_skips"] += 1
                    log(f"[scrape] Skip candidate #{idx}: no content")
                else:
                    cycle_metrics["extract_invalid_body_skips"] += 1
                    log(f"[scrape] Skip candidate #{idx}: invalid body text (timestamp or UI noise)")
            else:
                cycle_metrics["extract_no_content_skips"] += 1
        except Exception:
            cycle_metrics["extract_no_content_skips"] += 1
        return None

    cycle_metrics["extract_success"] += 1

    if len(extracted) == 7:
        author, fb_post_time, body, body_el, image_urls, fb_post_id_from_card, candidate_url = extracted
    else:
        author, fb_post_time, body, body_el, image_urls, fb_post_id_from_card = extracted
        candidate_url = None

    return ScrapedCandidate(
        author=author,
        fb_post_time=fb_post_time,
        body=body,
        image_urls=image_urls,
        fb_post_id=fb_post_id_from_card,
        element=refreshed_container,
        candidate_url=candidate_url,
    )


def is_duplicate_fb_post_id(fb_post_id_from_card: str | None, state: FunnelState) -> bool:
    """True if this candidate's fb_post_id is already known, either from a
    previous run (DB) or earlier this cycle."""
    return bool(fb_post_id_from_card) and (
        fb_post_id_from_card in state.existing_fb_post_ids or fb_post_id_from_card in state.seen_fb_post_ids_this_cycle
    )


def check_duplicate_signature(
    preliminary_sig: str | None,
    state: FunnelState,
    cycle_metrics: dict,
) -> str | None:
    """Return a skip reason if this candidate's signature is already known
    (by prior DB row or earlier this cycle), or `None` if it's new."""
    if preliminary_sig and preliminary_sig in state.existing_signatures:
        cycle_metrics["skipped_seen"] += 1
        log("[scrape]   SKIP: preliminary signature already in DB")
        return "Duplicate Signature"

    if preliminary_sig and preliminary_sig in state.seen_signatures_this_cycle:
        log("[scrape]   SKIP: preliminary signature already seen in this cycle")
        return "Duplicate in cycle"

    return None


def evaluate_text_match(
    body: str | None,
    db_keywords: list,
    exclude_keywords: list,
    required_keywords: list,
) -> TextMatchResult:
    """Run keyword filtering and freecycle classification against a
    candidate's post body."""
    matched_keyword, skip_reason = check_keyword_filters(
        body,
        db_keywords,
        exclude_keywords=exclude_keywords,
        required_keywords=required_keywords,
    )
    freecycle = None
    freecycle_error = None
    if body:
        try:
            freecycle = classify_freecycle_post(body)
        except Exception as fc_err:
            freecycle_error = fc_err
    return TextMatchResult(
        matched_keyword=matched_keyword,
        skip_reason=skip_reason,
        freecycle=freecycle,
        freecycle_error=freecycle_error,
    )


def _log_decision(
    conn,
    run_id: str,
    group_url: str,
    author,
    fb_post_time,
    body,
    image_urls,
    fb_post_id,
    signature,
    matched: bool,
    matched_keyword: str | None,
    skip_reason: str | None,
    process_steps: list,
    vision_run: bool = False,
    vision_results: str | None = None,
    structured_fields: dict | None = None,
) -> None:
    """Thin wrapper around `insert_post_processing_log` that joins
    `process_steps` for callers, avoiding a repeated local import + join at
    every decision point in `run_match_funnel`."""
    insert_post_processing_log(
        conn,
        run_id,
        group_url,
        author,
        fb_post_time,
        body,
        image_urls,
        fb_post_id,
        signature,
        matched,
        matched_keyword,
        skip_reason,
        "\n".join(process_steps),
        vision_run=vision_run,
        vision_results=vision_results,
        rules_fingerprint=structured_fields.get("rules_fingerprint") if structured_fields else None,
        keywords=structured_fields.get("keywords") if structured_fields else None,
        structured_fields=structured_fields,
    )


def run_match_funnel(driver, conn, ctx: ScrapeContext, state: FunnelState) -> list:
    group_url = ctx.group_url
    settings = ctx.settings
    run_id = ctx.run_id
    cycle_metrics = ctx.cycle_metrics
    existing_signatures = state.existing_signatures
    existing_fb_post_ids = state.existing_fb_post_ids
    expired_seen_signatures = state.expired_seen_signatures
    seen_signatures_this_cycle = state.seen_signatures_this_cycle
    seen_fb_post_ids_this_cycle = state.seen_fb_post_ids_this_cycle
    db_keywords = state.db_keywords
    exclude_keywords = state.exclude_keywords
    required_keywords = state.required_keywords
    rules_fingerprint = state.rules_fingerprint
    posts_to_save: list[ScrapedMatch] = []
    max_matches = _positive_int_setting(settings, "max_matches_per_cycle", "max_new_posts_per_cycle")

    def _mark_seen(sig: str, post_id: str | None) -> None:
        record_seen_post(conn, sig, group_url, post_id, rules_fingerprint=rules_fingerprint)
        seen_signatures_this_cycle.add(sig)
        existing_signatures.add(sig)
        if post_id:
            seen_fb_post_ids_this_cycle.add(post_id)
            existing_fb_post_ids.add(post_id)

    def _decision_fields(
        *,
        skipped_seen: bool = False,
        text_matching_ran: bool = False,
        filter_block_reason: str | None = None,
        vision_ran: bool = False,
        vision_cache_used: bool = False,
        permalink_outcome: str | None = None,
        persisted: bool = False,
        notification_status: str | None = None,
    ) -> dict:
        return {
            "rules_fingerprint": rules_fingerprint,
            "keywords": db_keywords,
            "exclude_keywords": exclude_keywords,
            "required_keywords": required_keywords,
            "skipped_seen": skipped_seen,
            "text_matching_ran": text_matching_ran,
            "filter_block_reason": filter_block_reason,
            "vision_ran": vision_ran,
            "vision_cache_used": vision_cache_used,
            "permalink_outcome": permalink_outcome,
            "persisted": persisted,
            "notification_status": notification_status,
        }

    def _commit_match(
        *,
        candidate: ScrapedCandidate,
        refreshed_container,
        matched_keyword: str,
        match_rationale: str,
        screenshot_b64: str | None,
        alert_images_b64: list[str],
        image_urls: list[str],
        process_steps: list[str],
        vision_run: bool = False,
        vision_results: str | None = None,
    ) -> ScrapedMatch:
        author = candidate.author
        fb_post_time = candidate.fb_post_time
        original_body = candidate.body
        fb_post_id_from_card = candidate.fb_post_id
        candidate_url = candidate.candidate_url

        url, fb_post_id, link_status, link_source, link_error = facebook_parser.resolve_candidate_permalink(
            driver, group_url, refreshed_container, author, candidate_url, fb_post_id_from_card
        )
        permalink_outcome = link_status
        log(f"[scrape]   Navigation result: url='{url}', fb_post_id={fb_post_id}")
        if not url:
            source_desc = "vision match" if vision_run else "text match"
            log(f"[scrape]   WARNING: {source_desc} persisted without permalink")
            process_steps.append(
                f"WARNING: {source_desc} could not retrieve permalink URL; saving match with null post URL."
            )

        effective_fb_post_id = fb_post_id or fb_post_id_from_card
        signature = facebook_parser.make_post_signature(
            author, fb_post_time, original_body, image_urls, effective_fb_post_id
        )
        log(f"[scrape]   Final signature: '{signature}'")

        match_obj = ScrapedMatch(
            signature=signature,
            fb_post_id=effective_fb_post_id,
            url=url,
            fb_post_time=fb_post_time,
            author=author,
            body=original_body,
            image_urls=image_urls,
            group_url=group_url,
            screenshot_b64=screenshot_b64,
            matched_keyword=matched_keyword,
            match_rationale=match_rationale,
            alert_images_b64=alert_images_b64,
            link_status=link_status,
            link_source=link_source,
            link_error=link_error,
        )
        posts_to_save.append(match_obj)
        seen_signatures_this_cycle.add(signature)
        if effective_fb_post_id:
            seen_fb_post_ids_this_cycle.add(effective_fb_post_id)

        hit_label = "HIT (Vision)" if vision_run else "HIT"
        process_steps.append(
            f"Decision: {hit_label}. Matched keyword '{matched_keyword}'. "
            f"permalink_outcome='{permalink_outcome}', url='{url}', final_sig='{signature}'"
        )
        _log_decision(
            conn,
            run_id,
            group_url,
            author,
            fb_post_time,
            original_body,
            image_urls,
            effective_fb_post_id,
            signature,
            True,
            matched_keyword,
            None,
            process_steps,
            vision_run=vision_run,
            vision_results=vision_results,
            structured_fields=_decision_fields(
                text_matching_ran=True,
                vision_ran=vision_run,
                permalink_outcome=permalink_outcome,
                persisted=True,
                notification_status="pending_outbox",
            ),
        )
        return match_obj

    while len(posts_to_save) < max_matches:
        containers = facebook_parser.collect_post_containers(driver)
        if not containers:
            log(f"[scrape] No post containers found for group {group_url}; stopping this cycle")
            break
        html_snapshots = []
        for container in containers:
            try:
                html = container.get_attribute("outerHTML")
                if isinstance(html, str | bytes) and html:
                    html_snapshots.append(html)
            except Exception:
                pass
        repeated_weak_media_norms = facebook_parser.repeated_weak_media_norms_from_html_snapshots(html_snapshots)

        matches_before_round = len(posts_to_save)
        processed_this_round = False

        for idx, container in enumerate(containers):
            # Reset per-candidate tracking variables at the top of every
            # iteration so the exception handlers below never report stale data.
            author = fb_post_time = body = image_urls = None
            fb_post_id_from_card = preliminary_sig = None
            process_steps = []
            try:
                candidate = extract_candidate(driver, container, idx, cycle_metrics)
                if candidate is None:
                    continue

                author = candidate.author
                fb_post_time = candidate.fb_post_time
                body = candidate.body
                image_urls = facebook_parser.suppress_repeated_weak_media_urls(
                    candidate.image_urls,
                    repeated_weak_media_norms,
                )
                fb_post_id_from_card = candidate.fb_post_id
                refreshed_container = candidate.element

                log(f"[scrape] Candidate #{idx}: author='{author}', time='{fb_post_time}', body='{body}'")

                process_steps.append("Extracted candidate post container.")
                process_steps.append(
                    f"Post details: author='{author}', post_time='{fb_post_time}', "
                    f"body_length={len(body) if body else 0}, image_count={len(image_urls)}"
                )
                process_steps.append(f"Rules fingerprint: {rules_fingerprint}")
                process_steps.append(f"Active keywords: {db_keywords}")

                if is_duplicate_fb_post_id(fb_post_id_from_card, state):
                    log("[scrape]   SKIP: fb_post_id from card already known")
                    process_steps.append(
                        f"SKIP: fb_post_id '{fb_post_id_from_card}' already exists in DB or seen this cycle."
                    )
                    _log_decision(
                        conn,
                        run_id,
                        group_url,
                        author,
                        fb_post_time,
                        body,
                        image_urls,
                        fb_post_id_from_card,
                        None,
                        False,
                        None,
                        "Duplicate Post ID",
                        process_steps,
                        structured_fields=_decision_fields(skipped_seen=True),
                    )
                    continue

                preliminary_sig = facebook_parser.make_post_signature(
                    author, fb_post_time, body, image_urls, fb_post_id_from_card
                )
                log(f"[scrape]   Preliminary signature: '{preliminary_sig}'")
                process_steps.append(f"Generated preliminary signature: '{preliminary_sig}'")

                dup_skip_reason = check_duplicate_signature(preliminary_sig, state, cycle_metrics)
                if dup_skip_reason:
                    process_steps.append(f"SKIP: preliminary signature check failed ({dup_skip_reason}).")
                    _log_decision(
                        conn,
                        run_id,
                        group_url,
                        author,
                        fb_post_time,
                        body,
                        image_urls,
                        fb_post_id_from_card,
                        preliminary_sig,
                        False,
                        None,
                        dup_skip_reason,
                        process_steps,
                        structured_fields=_decision_fields(skipped_seen=True),
                    )
                    continue

                if preliminary_sig and preliminary_sig in expired_seen_signatures:
                    cycle_metrics["rechecked_after_ttl"] += 1
                    log(
                        "[scrape]   RECHECK: signature past "
                        f"{settings.unmatched_recheck_hours}h TTL, re-evaluating for keyword match"
                    )
                    process_steps.append(
                        f"RECHECK: signature past {settings.unmatched_recheck_hours}h TTL, re-evaluating for keyword match"
                    )

                text_match = evaluate_text_match(body, db_keywords, exclude_keywords, required_keywords)
                matched_keyword = text_match.matched_keyword
                skip_reason = text_match.skip_reason
                log(f"[scrape]   Found {len(image_urls)} image(s)")
                process_steps.append(f"Keyword check: matched='{matched_keyword}', blocked='{skip_reason}'")

                fc_classification = text_match.freecycle
                if text_match.freecycle_error:
                    log(f"[scrape]   Freecycle classification error: {text_match.freecycle_error}")
                    process_steps.append(f"Freecycle error: {text_match.freecycle_error}")
                elif fc_classification and fc_classification["post_type"] != "unknown":
                    log(
                        f"[scrape]   Freecycle: type={fc_classification['post_type']}, "
                        f"status={fc_classification['availability_status']}, "
                        f"confidence={fc_classification['confidence']}, "
                        f"terms={fc_classification['matched_terms']}"
                    )
                    process_steps.append(
                        f"Freecycle classification: type={fc_classification['post_type']}, status={fc_classification['availability_status']}"
                    )

                if skip_reason:
                    log(f"[scrape]   SKIP: keyword filter blocked match — {skip_reason}")
                    process_steps.append(f"SKIP: keyword filter blocked match - {skip_reason}")
                    _log_decision(
                        conn,
                        run_id,
                        group_url,
                        author,
                        fb_post_time,
                        body,
                        image_urls,
                        fb_post_id_from_card,
                        preliminary_sig,
                        False,
                        None,
                        f"Keyword Filter Blocked: {skip_reason}",
                        process_steps,
                        structured_fields=_decision_fields(
                            text_matching_ran=True,
                            filter_block_reason=skip_reason,
                        ),
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                if matched_keyword:
                    cycle_metrics["text_matches"] += 1
                    match_rationale = f'Keyword match in post text: "{matched_keyword}"'
                    if fc_classification and fc_classification["post_type"] != "unknown":
                        match_rationale += (
                            f" | Freecycle: {fc_classification['post_type']}"
                            f" ({fc_classification['availability_status']})"
                        )
                    log(f"[scrape] Keyword '{matched_keyword}' matched! Capturing post screenshot...")
                    screenshot_b64 = capture_element_screenshot_base64(driver, refreshed_container)
                    if screenshot_b64:
                        log("[scrape]   Screenshot captured successfully")
                    else:
                        log("[scrape]   Screenshot capture failed or empty")
                    alert_images_b64 = []
                    if image_urls:
                        alert_images_b64 = download_images_base64(image_urls)
                    if not alert_images_b64 and screenshot_b64:
                        alert_images_b64 = [screenshot_b64]

                    _commit_match(
                        candidate=candidate,
                        refreshed_container=refreshed_container,
                        matched_keyword=matched_keyword,
                        match_rationale=match_rationale,
                        screenshot_b64=screenshot_b64,
                        alert_images_b64=alert_images_b64,
                        image_urls=image_urls,
                        process_steps=process_steps,
                    )
                    processed_this_round = True
                    break

                if (
                    image_urls
                    and settings.vision_on_text_miss
                    and all_images_cached_with_no_match(conn, image_urls, rules_fingerprint=rules_fingerprint)
                ):
                    log("[scrape]   SKIP vision: all images cached with no prior keyword match")
                    process_steps.append("SKIP: all images already cached with no prior keyword match.")
                    _log_decision(
                        conn,
                        run_id,
                        group_url,
                        author,
                        fb_post_time,
                        body,
                        image_urls,
                        fb_post_id_from_card,
                        preliminary_sig,
                        False,
                        None,
                        "Vision Cached Miss",
                        process_steps,
                        structured_fields=_decision_fields(
                            text_matching_ran=True,
                            vision_cache_used=True,
                        ),
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                if image_urls and not settings.vision_on_text_miss:
                    log("[scrape]   SKIP vision: VISION_ON_TEXT_MISS disabled")
                    process_steps.append("SKIP: vision on text miss is disabled.")
                    _log_decision(
                        conn,
                        run_id,
                        group_url,
                        author,
                        fb_post_time,
                        body,
                        image_urls,
                        fb_post_id_from_card,
                        preliminary_sig,
                        False,
                        None,
                        "Vision Disabled",
                        process_steps,
                        structured_fields=_decision_fields(text_matching_ran=True),
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                if image_urls and settings.vision_on_text_miss:
                    cycle_metrics["vision_runs"] += 1
                    log(f"[scrape] No text match. Running vision analysis on {len(image_urls)} images...")
                    process_steps.append(f"Running vision analysis on {len(image_urls)} image(s)...")
                    vision_keyword, alert_images_b64, match_rationale = analyze_post_images_with_vision(
                        conn, image_urls, db_keywords, settings=settings, rules_fingerprint=rules_fingerprint
                    )
                    vision_results = match_rationale or "No match"
                    process_steps.append(f"Vision analysis completed. Results: {vision_results}")
                    if vision_keyword:
                        cycle_metrics["vision_matches"] += 1
                        log(f"[scrape] Vision API match found: keyword '{vision_keyword}'!")
                        screenshot_b64 = alert_images_b64[0] if alert_images_b64 else None

                        _commit_match(
                            candidate=candidate,
                            refreshed_container=refreshed_container,
                            matched_keyword=vision_keyword,
                            match_rationale=match_rationale,
                            screenshot_b64=screenshot_b64,
                            alert_images_b64=alert_images_b64,
                            image_urls=image_urls,
                            process_steps=process_steps,
                            vision_run=True,
                            vision_results=vision_results,
                        )
                        processed_this_round = True
                        break

                    log("[scrape] Vision API: No matching objects/labels found.")
                    process_steps.append("Decision: MISS (Vision). No matching labels found.")
                    _log_decision(
                        conn,
                        run_id,
                        group_url,
                        author,
                        fb_post_time,
                        body,
                        image_urls,
                        fb_post_id_from_card,
                        preliminary_sig,
                        False,
                        None,
                        "Vision Miss",
                        process_steps,
                        vision_run=True,
                        vision_results=vision_results,
                        structured_fields=_decision_fields(text_matching_ran=True, vision_ran=True),
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                log("[scrape]   No text or image content to analyze; marking seen")
                process_steps.append(
                    "Decision: MISS. No text keywords matched, and no image URLs available for vision check."
                )
                _log_decision(
                    conn,
                    run_id,
                    group_url,
                    author,
                    fb_post_time,
                    body,
                    image_urls,
                    fb_post_id_from_card,
                    preliminary_sig,
                    False,
                    None,
                    "No match",
                    process_steps,
                    structured_fields=_decision_fields(text_matching_ran=True),
                )
                _mark_seen(preliminary_sig, fb_post_id_from_card)
                processed_this_round = True
                continue
            except StaleElementReferenceException as e:
                log(f"[scrape] Candidate #{idx} became stale during processing; skipping candidate.")
                cycle_metrics["extract_stale_skips"] += 1
                process_steps.append(f"ERROR: Candidate became stale: {e}")
                _log_decision(
                    conn,
                    run_id,
                    group_url,
                    author,
                    fb_post_time,
                    body,
                    image_urls,
                    fb_post_id_from_card,
                    preliminary_sig,
                    False,
                    None,
                    f"Stale Element Error: {e}",
                    process_steps,
                    structured_fields=_decision_fields(),
                )
            except Exception as e:
                log(f"[scrape] Error processing candidate #{idx}: {e}")
                process_steps.append(f"ERROR: Exception occurred: {e}")
                _log_decision(
                    conn,
                    run_id,
                    group_url,
                    author,
                    fb_post_time,
                    body,
                    image_urls,
                    fb_post_id_from_card,
                    preliminary_sig,
                    False,
                    None,
                    f"Exception: {e}",
                    process_steps,
                    structured_fields=_decision_fields(),
                )

        if not processed_this_round:
            log(f"[scrape] No more new posts found on current feed view for group {group_url}")
            break
        if len(posts_to_save) == matches_before_round:
            log(f"[scrape] Inspected available candidates for group {group_url} without a new match")
            break
    return posts_to_save


def finalize_scrape(conn, ctx: ScrapeContext, posts_to_save: list, db_keywords: list) -> int:
    group_name = ctx.group_name
    group_url = ctx.group_url
    cycle_metrics = ctx.cycle_metrics
    log(f"[scrape] Prepared {len(posts_to_save)} posts from feed for group {group_url}")
    log(
        f"[scrape] Cycle metrics for '{group_name}': "
        f"skipped_seen={cycle_metrics.get('skipped_seen', 0)}, "
        f"rechecked_after_ttl={cycle_metrics.get('rechecked_after_ttl', 0)}, "
        f"text_matches={cycle_metrics.get('text_matches', 0)}, "
        f"vision_runs={cycle_metrics.get('vision_runs', 0)}, "
        f"vision_matches={cycle_metrics.get('vision_matches', 0)}, "
        f"extract_success={cycle_metrics.get('extract_success', 0)}, "
        f"extract_stale_skips={cycle_metrics.get('extract_stale_skips', 0)}, "
        f"extract_invalid_body_skips={cycle_metrics.get('extract_invalid_body_skips', 0)}, "
        f"extract_no_content_skips={cycle_metrics.get('extract_no_content_skips', 0)}, "
        f"expand_clicks={cycle_metrics.get('expand_clicks', 0)}, "
        f"refresh_success={cycle_metrics.get('refresh_success', 0)}, "
        f"refresh_failed={cycle_metrics.get('refresh_failed', 0)}"
    )
    inserted = save_posts(conn, posts_to_save, db_keywords, group_name)
    log(f"[scrape] Inserted {inserted} new posts into DB for group {group_url}")
    return inserted


def __getattr__(name: str):
    if name == "scr":
        import scraper.scraper as _scr

        return _scr
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
