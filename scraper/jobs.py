# scraper/jobs.py
import os
import re
import time
import random
import datetime as dt
import sqlite3
import json
from bs4 import BeautifulSoup

from scraper.logging import log, log_event
from scraper.state import health_state
from scraper.resilience import session_breaker, get_group_breaker, get_next_sleep_seconds
from scraper.error_reporting import notify_exception
from selenium.common.exceptions import StaleElementReferenceException
from scraper.db import (
    init_db,
    prune_old_posts,
    get_parse_stats,
    get_image_stats,
    get_vision_usage_stats,
    get_setting,
    set_setting,
    increment_parsed_posts_total,
    record_seen_post,
    all_images_cached_with_no_match,
    load_db_keywords,
    get_exclude_keywords,
    get_required_keywords,
)
from scraper.settings import RuntimeSettings
from scraper.browser import (
    ensure_driver,
    cleanup_temp_files,
    check_session_status,
    dismiss_continue_as_dialog,
    reinject_cookies_and_refresh,
    detect_risk_checkpoint,
    attempt_auto_login,
    ensure_on_group_feed,
    scroll_feed,
    scroll_feed_adaptive,
    dump_screenshot_for_debug,
    dump_dom_via_js,
    capture_login_debug,
)
from scraper.facebook_parser import (
    verify_matched_links_validity,
    install_copy_link_hook,
    collect_post_containers,
    expand_post_text,
    extract_post_from_container,
    make_post_signature,
    find_matching_keyword,
    check_keyword_filters,
    click_into_post,
    canonicalize_url,
    expand_signature_aliases,
)
from scraper.vision import analyze_post_images_with_vision
from scraper.notifications import send_alert
from scraper.freecycle import classify_freecycle_post


# ---------------------------------------------------------------------------
# Debug bundle helper (Part I)
# ---------------------------------------------------------------------------

def capture_scrape_debug_bundle(
    driver,
    group_name: str,
    group_url: str,
    reason: str,
    context: dict | None = None,
) -> str | None:
    """Capture a debug bundle (screenshot + DOM + metadata) on a scrape failure.

    Saves to SCRAPE_DEBUG_DIR/{timestamp}_{group_name_slug}_{reason}/.
    Returns the directory path or None on failure.
    Does NOT include any passwords, cookies, or API keys in metadata.
    """
    try:
        import hashlib
        base_dir = os.environ.get("SCRAPE_DEBUG_DIR", "data/debug/scrape")
        ts = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", group_name)[:30]
        reason_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", reason)[:30]
        bundle_dir = os.path.join(base_dir, f"{ts}_{slug}_{reason_slug}")
        os.makedirs(bundle_dir, exist_ok=True)

        # Screenshot
        try:
            dump_screenshot_for_debug(driver, os.path.join(bundle_dir, "screenshot.png"))
        except Exception as e:
            log(f"[debug-bundle] Screenshot failed: {e}")

        # DOM dump
        try:
            dump_dom_via_js(driver, os.path.join(bundle_dir, "dom.html"))
        except Exception as e:
            log(f"[debug-bundle] DOM dump failed: {e}")

        # Metadata JSON (no secrets)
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

def capture_element_screenshot_base64(driver, element) -> str | None:
    """
    Capture a screenshot of a specific element by:
    1. Scrolling the element to the center of the viewport
    2. Taking a full-viewport screenshot
    3. Cropping to the element's bounding rect using PIL

    This avoids clipping caused by Facebook's fixed-height virtual DOM containers
    that prevent element.screenshot_as_png from capturing the full post card.
    """
    try:
        from PIL import Image
        import io
        import base64

        # Scroll element to center of viewport
        driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'});", element)
        time.sleep(0.7)  # Let the DOM settle after scrolling

        # Get element's bounding rect relative to the viewport
        rect = driver.execute_script(
            "var r = arguments[0].getBoundingClientRect();"
            "return {x: r.x, y: r.y, w: r.width, h: r.height};",
            element
        )
        if not rect or rect['w'] <= 0 or rect['h'] <= 0:
            log("[screenshot] Element has zero size, falling back to element.screenshot_as_png")
            png_bytes = element.screenshot_as_png
        else:
            # Take a full-viewport PNG
            viewport_png = driver.get_screenshot_as_png()
            if not viewport_png:
                log("[screenshot] get_screenshot_as_png() returned empty bytes")
                return None

            img = Image.open(io.BytesIO(viewport_png))
            vp_w, vp_h = img.size

            # Compute crop box — clamp to viewport bounds
            left   = max(0, int(rect['x']))
            top    = max(0, int(rect['y']))
            right  = min(vp_w, int(rect['x'] + rect['w']))
            bottom = min(vp_h, int(rect['y'] + rect['h']))

            if right <= left or bottom <= top:
                log("[screenshot] Crop box is empty, falling back to element.screenshot_as_png")
                png_bytes = element.screenshot_as_png
            else:
                cropped = img.crop((left, top, right, bottom))
                out = io.BytesIO()
                cropped.save(out, format="PNG")
                png_bytes = out.getvalue()
                log(f"[screenshot] Viewport crop: rect=({left},{top},{right},{bottom}) from viewport {vp_w}x{vp_h}")

        if png_bytes:
            try:
                img = Image.open(io.BytesIO(png_bytes))
                width, height = img.size
                max_width = 800
                if width > max_width:
                    new_height = int((max_width / width) * height)
                    img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
                    out_bytes = io.BytesIO()
                    img.save(out_bytes, format="PNG")
                    png_bytes = out_bytes.getvalue()
                    log(f"[screenshot] Resized from {width}x{height} to {max_width}x{new_height}")
            except Exception as img_err:
                log(f"[screenshot] Resize failed, using original: {img_err}")
            return base64.b64encode(png_bytes).decode("utf-8")
    except Exception as e:
        log(f"[screenshot] Failed to capture element screenshot: {e}")
    return None

def save_posts(conn, posts, db_keywords, group_name: str) -> int:
    from scraper.facebook_parser import canonicalize_url, expand_signature_aliases, find_matching_keyword
    from scraper.db import increment_parsed_posts_total, record_seen_post, set_setting
    from scraper.notifications import send_alert
    if not posts:
        log("[db] No posts to save")
        return 0

    cur = conn.cursor()

    existing_url_group_pairs = set()
    cur.execute("SELECT url, group_url FROM posts WHERE url IS NOT NULL")
    for row_url, row_group in cur.fetchall():
        if row_url:
            canon = canonicalize_url(row_url) or row_url
            existing_url_group_pairs.add((canon, row_group or ""))

    cur.execute("SELECT fb_post_id FROM posts WHERE fb_post_id IS NOT NULL")
    existing_ids = {row[0] for row in cur.fetchall() if row[0]}

    existing_signatures = set()
    cur.execute("SELECT signature FROM posts WHERE signature IS NOT NULL")
    for (row_sig,) in cur.fetchall():
        if row_sig:
            existing_signatures.update(expand_signature_aliases(row_sig))

    inserted = 0
    created_at = dt.datetime.now(dt.UTC).isoformat()
    seen_signatures_this_batch = set()

    for post_tuple in posts:
        match_rationale = None
        alert_images_b64 = []
        if len(post_tuple) >= 12:
            (
                signature,
                fb_post_id,
                url,
                fb_post_time,
                author,
                body,
                image_urls,
                group_url,
                screenshot_b64,
                matched_keyword,
                match_rationale,
                alert_images_b64,
            ) = post_tuple[:12]
        elif len(post_tuple) == 10:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls, group_url, screenshot_b64, matched_keyword = post_tuple
        elif len(post_tuple) == 9:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls, group_url, screenshot_b64 = post_tuple
            matched_keyword = None
        elif len(post_tuple) == 8:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls, group_url = post_tuple
            screenshot_b64 = None
            matched_keyword = None
        else:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls = post_tuple
            group_url = None
            screenshot_b64 = None
            matched_keyword = None

        canon_url = canonicalize_url(url) if url else url
        sig_for_log = signature or ""
        snippet = (body or "")[:80].replace("\n", " ")

        log(
            "[db] Considering post: "
            f"author='{author}', time='{fb_post_time}', "
            f"sig='{sig_for_log}', url='{canon_url}', group_url='{group_url}', body_snippet='{snippet}'"
        )

        sig_aliases = expand_signature_aliases(signature) if signature else set()
        if sig_aliases & seen_signatures_this_batch:
            log("[db]   SKIP: signature already seen in this batch")
            continue
        seen_signatures_this_batch.update(sig_aliases)

        if sig_aliases & existing_signatures:
            log("[db]   SKIP: signature already in DB")
            continue

        if fb_post_id and fb_post_id in existing_ids:
            log("[db]   SKIP: fb_post_id already in DB")
            continue

        url_group_key = (canon_url, group_url or "")
        if canon_url and url_group_key in existing_url_group_pairs:
            log("[db]   SKIP: (url, group_url) pair already in DB")
            continue

        if not matched_keyword:
            matched_keyword = find_matching_keyword(body, db_keywords)

        image_json = json.dumps(image_urls or [])

        try:
            cur.execute(
                """
                INSERT INTO posts (
                    created_at,
                    author,
                    body,
                    url,
                    image_urls,
                    fb_post_id,
                    fb_post_time,
                    signature,
                    group_url,
                    matched_keyword,
                    alert_sent,
                    screenshot
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    author,
                    body,
                    canon_url,
                    image_json,
                    fb_post_id,
                    fb_post_time,
                    signature,
                    group_url,
                    matched_keyword,
                    0,
                    screenshot_b64,
                ),
            )
            inserted += 1
            increment_parsed_posts_total(conn)

            if signature:
                existing_signatures.update(sig_aliases)
            if canon_url:
                existing_url_group_pairs.add(url_group_key)
            if fb_post_id:
                existing_ids.add(fb_post_id)

            if matched_keyword:
                if not match_rationale:
                    match_rationale = f'Keyword match in post text: "{matched_keyword}"'
                
                # Dynamic metrics
                now_iso = dt.datetime.now(dt.UTC).isoformat()
                health_state.update(
                    last_match_saved_at=now_iso,
                    last_successful_scrape_at=now_iso
                )
                set_setting(conn, "last_match_saved_at", now_iso)
                set_setting(conn, "last_successful_scrape_at", now_iso)
                
                send_alert(
                    conn,
                    "keyword_match",
                    f"Keyword '{matched_keyword}' matched in post by {author} in group '{group_name}' — {canon_url}",
                    subject_prefix=group_name,
                    screenshot_base64=screenshot_b64,
                    post_url=canon_url,
                    author=author,
                    keyword=matched_keyword,
                    post_text=body,
                    match_rationale=match_rationale,
                    images_base64=alert_images_b64,
                )
                cur.execute(
                    "UPDATE posts SET alert_sent = 1 WHERE id = ?",
                    (cur.lastrowid,),
                )
                if signature and group_url:
                    record_seen_post(conn, signature, group_url, fb_post_id)

            log("[db]   INSERTED")
        except sqlite3.IntegrityError:
            log("[db]   SKIP: UNIQUE(url, group_url) constraint")
            continue
        except sqlite3.Error as e:
            log(f"[db]   SQLite error inserting row: {e}")

    conn.commit()
    log(f"[db] Commit done, {inserted} rows inserted this cycle")
    return inserted


def scrape_once(driver, conn, group_id: int, group_name: str, group_url: str, settings=None, run_id=None):
    from scraper.settings import RuntimeSettings
    import scraper.scraper as scr
    import uuid

    if run_id is None:
        run_id = f"run_{dt.datetime.now(dt.UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    if settings is None:
        settings = RuntimeSettings.load_from_db(conn)

    scr.ensure_on_group_feed(driver, group_url)
    scr.dump_screenshot_for_debug(driver)
    scr.dump_dom_via_js(driver)

    is_ok, reason = scr.check_session_status(driver)
    health_state.update(facebook_session_last_checked_at=dt.datetime.now(dt.UTC).isoformat())

    if not is_ok:
        log(f"[session] WARNING: {reason}")
        log_event("WARNING", "browser", "session_check_failed", f"Session check failed: {reason}")
        health_state.increment_failure("consecutive_facebook_session_failures")

        dialog_dismissed = scr.dismiss_continue_as_dialog(driver)
        if dialog_dismissed:
            log("[session] Continue dialog dismissed. Re-checking session status...")
            time.sleep(random.uniform(2, 4))
            is_ok, reason = scr.check_session_status(driver)
            if is_ok:
                scr.SESSION_STATUS = "OK"
                health_state.update(facebook_session_status="OK")
                health_state.reset_failure("consecutive_facebook_session_failures")
                session_breaker.record_success()
                log("[session] Session restored after dismissing Continue dialog.")
            else:
                log(f"[session] Still not OK after dismissing dialog: {reason}. Will attempt full re-login.")

        cookies_json_path = scr.COOKIES_JSON_PATH
        if not is_ok and os.path.exists(cookies_json_path):
            log("[session] Attempting cookie re-injection before password login...")
            if scr.reinject_cookies_and_refresh(driver, group_url):
                is_ok, reason = True, "OK"
                scr.SESSION_STATUS = "OK"
                health_state.update(facebook_session_status="OK")
                health_state.reset_failure("consecutive_facebook_session_failures")
                session_breaker.record_success()
            else:
                is_ok, reason = scr.check_session_status(driver)

        if not is_ok:
            checkpoint = scr.detect_risk_checkpoint(driver)
            if checkpoint:
                scr.SESSION_STATUS = checkpoint
                health_state.update(facebook_session_status=checkpoint)
                session_breaker.record_failure(checkpoint)
                log(f"[session] Stopping scrape cycle — {checkpoint}")
                scr.capture_login_debug(driver, "checkpoint_detected")
                scr.send_alert(conn, "login_checkpoint", checkpoint, subject_prefix=group_name)
                return

            email = scr.FB_EMAIL
            password = scr.FB_PASSWORD
            if email and password:
                log("[session] Attempting full credential re-login...")
                success = scr.attempt_auto_login(driver, conn, target_url=group_url)
                if success:
                    scr.SESSION_STATUS = "OK"
                    health_state.update(facebook_session_status="OK")
                    health_state.reset_failure("consecutive_facebook_session_failures")
                    session_breaker.record_success()
                    scr.ensure_on_group_feed(driver, group_url)
                    is_ok2, reason2 = scr.check_session_status(driver)
                    if not is_ok2:
                        scr.SESSION_STATUS = reason2
                        health_state.update(facebook_session_status=reason2)
                        session_breaker.record_failure(reason2)
                        log(f"[session] Still not OK after re-login: {reason2}")
                        return
                else:
                    scr.SESSION_STATUS = reason
                    health_state.update(facebook_session_status=reason)
                    session_breaker.record_failure(reason)
                    return
            else:
                scr.SESSION_STATUS = reason
                health_state.update(facebook_session_status=reason)
                session_breaker.record_failure(reason)
                log("[session] No FB_EMAIL/FB_PASSWORD configured. Cannot auto re-login.")
                scr.send_alert(conn, "session_issue", reason, subject_prefix=group_name)
                return
    else:
        scr.SESSION_STATUS = "OK"
        health_state.update(facebook_session_status="OK")
        health_state.reset_failure("consecutive_facebook_session_failures")
        session_breaker.record_success()

    scroll_stats = scr.scroll_feed(
        driver,
        count=15,
        delay=2.5,
        target_candidates=settings.max_new_posts_per_cycle,
        no_growth_limit=3,
        collector=scr.collect_post_containers
    )
    log(f"[scrape] Scroll stats for '{group_name}': {scroll_stats}")
    if scroll_stats.get("final_candidate_count", 0) == 0:
        log(f"[scrape] WARNING: scroll produced 0 candidates for '{group_name}'")
        capture_scrape_debug_bundle(
            driver, group_name, group_url, reason="zero_scroll_candidates",
            context={"scroll_stats": scroll_stats}
        )
    scr.install_copy_link_hook(driver)

    from scraper.db import (
        load_existing_signatures,
        load_existing_fb_post_ids,
        load_expired_seen_signatures,
    )
    existing_signatures = load_existing_signatures(conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours)
    existing_fb_post_ids = load_existing_fb_post_ids(conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours)
    expired_seen_signatures = load_expired_seen_signatures(conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours)
    seen_signatures_this_cycle = set()
    seen_fb_post_ids_this_cycle = set()
    posts_to_save = []
    cycle_metrics = {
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

    db_keywords = scr.load_db_keywords(conn, group_id)
    exclude_keywords = get_exclude_keywords(conn)
    required_keywords = get_required_keywords(conn)
    log(f"[scrape] Active matching keywords for '{group_name}': {db_keywords}")
    if exclude_keywords:
        log(f"[scrape] Exclude keywords: {exclude_keywords}")
    if required_keywords:
        log(f"[scrape] Required keywords: {required_keywords}")

    for _ in range(settings.max_new_posts_per_cycle):
        containers = scr.collect_post_containers(driver)
        if not containers:
            log(f"[scrape] No post containers found for group {group_url}; stopping this cycle")
            break

        processed_this_round = False

        for idx, container in enumerate(containers):
            try:
                # 1. Compute identity before expansion
                try:
                    identity = scr.make_container_identity(container)
                except StaleElementReferenceException:
                    log(f"[scrape] Candidate #{idx} went stale before see-more check; skipping.")
                    cycle_metrics["extract_stale_skips"] += 1
                    continue
                except Exception as e:
                    log(f"[scrape] Error computing identity for candidate #{idx}: {e}")
                    identity = {}

                # 2. Expand post text
                clicks = 0
                try:
                    clicks = scr.expand_post_text(driver, container)
                    cycle_metrics["expand_clicks"] += clicks
                except StaleElementReferenceException:
                    log(f"[scrape] Stale element during expand_post_text for candidate #{idx}; proceeding with refresh attempt")
                except Exception as e:
                    log(f"[scrape] Error expanding See more: {e}")

                # 3. Refresh container if clicks occurred
                refreshed_container = container
                if clicks > 0:
                    log(f"[scrape] Refreshed DOM due to {clicks} see-more clicks. Re-finding container...")
                    try:
                        refreshed = scr.refresh_container_after_dom_change(driver, container, identity)
                        if refreshed:
                            refreshed_container = refreshed
                            cycle_metrics["refresh_success"] += 1
                        else:
                            cycle_metrics["refresh_failed"] += 1
                            log(f"[scrape] Could not refresh container #{idx} after see-more click.")
                    except StaleElementReferenceException:
                        log(f"[scrape] Refreshed container check hit stale element; skipping candidate.")
                        cycle_metrics["extract_stale_skips"] += 1
                        continue
                    except Exception as e:
                        log(f"[scrape] Error during container refresh: {e}")

                # 4. Extract post details
                try:
                    extracted = scr.extract_post_from_container(refreshed_container)
                except StaleElementReferenceException:
                    log(f"[scrape] Refreshed container #{idx} went stale during extraction; skipping.")
                    cycle_metrics["extract_stale_skips"] += 1
                    continue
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
                    continue

                cycle_metrics["extract_success"] += 1

                if len(extracted) == 7:
                    author, fb_post_time, body, body_el, image_urls, fb_post_id_from_card, candidate_url = extracted
                else:
                    author, fb_post_time, body, body_el, image_urls, fb_post_id_from_card = extracted
                    candidate_url = None
                original_body = body

                log(f"[scrape] Candidate #{idx}: author='{author}', time='{fb_post_time}', body='{body}'")

                process_steps = []
                process_steps.append("Extracted candidate post container.")
                process_steps.append(f"Post details: author='{author}', post_time='{fb_post_time}', body_length={len(body) if body else 0}, image_count={len(image_urls)}")

                post_matched = False
                post_matched_keyword = None
                post_skip_reason = None
                post_vision_run = False
                post_vision_results = None

                def _mark_seen(sig: str, post_id: str | None) -> None:
                    scr.record_seen_post(conn, sig, group_url, post_id)
                    seen_signatures_this_cycle.add(sig)
                    existing_signatures.add(sig)
                    if post_id:
                        seen_fb_post_ids_this_cycle.add(post_id)
                        existing_fb_post_ids.add(post_id)

                if fb_post_id_from_card and (
                    fb_post_id_from_card in existing_fb_post_ids
                    or fb_post_id_from_card in seen_fb_post_ids_this_cycle
                ):
                    log("[scrape]   SKIP: fb_post_id from card already known")
                    process_steps.append(f"SKIP: fb_post_id '{fb_post_id_from_card}' already exists in DB or seen this cycle.")
                    post_skip_reason = "Duplicate Post ID"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, None, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps)
                    )
                    continue

                preliminary_sig = scr.make_post_signature(
                    author, fb_post_time, body, image_urls, fb_post_id_from_card
                )
                log(f"[scrape]   Preliminary signature: '{preliminary_sig}'")
                process_steps.append(f"Generated preliminary signature: '{preliminary_sig}'")

                if preliminary_sig and preliminary_sig in existing_signatures:
                    cycle_metrics["skipped_seen"] += 1
                    log("[scrape]   SKIP: preliminary signature already in DB")
                    process_steps.append("SKIP: preliminary signature already exists in DB.")
                    post_skip_reason = "Duplicate Signature"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps)
                    )
                    continue

                if preliminary_sig and preliminary_sig in seen_signatures_this_cycle:
                    log("[scrape]   SKIP: preliminary signature already seen in this cycle")
                    process_steps.append("SKIP: preliminary signature already seen in this cycle.")
                    post_skip_reason = "Duplicate in cycle"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps)
                    )
                    continue

                if preliminary_sig and preliminary_sig in expired_seen_signatures:
                    cycle_metrics["rechecked_after_ttl"] += 1
                    log("[scrape]   RECHECK: signature past "
                        f"{settings.unmatched_recheck_hours}h TTL, re-evaluating for keyword match")
                    process_steps.append(f"RECHECK: signature past {settings.unmatched_recheck_hours}h TTL, re-evaluating for keyword match")

                matched_keyword, skip_reason = check_keyword_filters(
                    body, db_keywords,
                    exclude_keywords=exclude_keywords,
                    required_keywords=required_keywords,
                )
                match_rationale = None
                alert_images_b64 = []
                screenshot_b64 = None
                log(f"[scrape]   Found {len(image_urls)} image(s)")
                process_steps.append(f"Keyword check: matched='{matched_keyword}', blocked='{skip_reason}'")

                # Freecycle classification
                fc_classification = None
                if body:
                    try:
                        fc_classification = classify_freecycle_post(body)
                        if fc_classification["post_type"] != "unknown":
                            log(
                                f"[scrape]   Freecycle: type={fc_classification['post_type']}, "
                                f"status={fc_classification['availability_status']}, "
                                f"confidence={fc_classification['confidence']}, "
                                f"terms={fc_classification['matched_terms']}"
                            )
                            process_steps.append(f"Freecycle classification: type={fc_classification['post_type']}, status={fc_classification['availability_status']}")
                    except Exception as fc_err:
                        log(f"[scrape]   Freecycle classification error: {fc_err}")
                        process_steps.append(f"Freecycle error: {fc_err}")

                if skip_reason:
                    log(f"[scrape]   SKIP: keyword filter blocked match — {skip_reason}")
                    process_steps.append(f"SKIP: keyword filter blocked match - {skip_reason}")
                    post_skip_reason = f"Keyword Filter Blocked: {skip_reason}"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps)
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                if matched_keyword:
                    cycle_metrics["text_matches"] += 1
                    match_rationale = f'Keyword match in post text: "{matched_keyword}"'
                    if fc_classification and fc_classification["post_type"] != "unknown":
                        match_rationale += (
                            f' | Freecycle: {fc_classification["post_type"]}'
                            f' ({fc_classification["availability_status"]})'
                        )
                    log(f"[scrape] Keyword '{matched_keyword}' matched! Capturing post screenshot...")
                    screenshot_b64 = scr.capture_element_screenshot_base64(driver, refreshed_container)
                    if screenshot_b64:
                        log("[scrape]   Screenshot captured successfully")
                    else:
                        log("[scrape]   Screenshot capture failed or empty")
                    if image_urls:
                        alert_images_b64 = scr.download_images_base64(image_urls)
                    if not alert_images_b64 and screenshot_b64:
                        alert_images_b64 = [screenshot_b64]

                    # Use candidate_url from snapshot if available
                    url = candidate_url
                    fb_post_id = fb_post_id_from_card
                    if not url:
                        url, fb_post_id = scr.click_into_post(driver, refreshed_container, author)
                    log(f"[scrape]   Navigation result: url='{url}', fb_post_id={fb_post_id}")
                    if not url:
                        log("[scrape]   SKIP: text match but could not get permalink")
                        process_steps.append("SKIP: text match but could not retrieve permalink URL.")
                        post_skip_reason = "No Permalink URL"
                        from scraper.db import insert_post_processing_log
                        insert_post_processing_log(
                            conn, run_id, group_url, author, fb_post_time, body, image_urls,
                            fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                            post_skip_reason, "\n".join(process_steps)
                        )
                        continue

                    effective_fb_post_id = fb_post_id or fb_post_id_from_card
                    signature = scr.make_post_signature(
                        author, fb_post_time, original_body, image_urls, effective_fb_post_id
                    )
                    log(f"[scrape]   Final signature: '{signature}'")

                    posts_to_save.append(
                        (
                            signature,
                            effective_fb_post_id,
                            url,
                            fb_post_time,
                            author,
                            original_body,
                            image_urls,
                            group_url,
                            screenshot_b64,
                            matched_keyword,
                            match_rationale,
                            alert_images_b64,
                        )
                    )
                    seen_signatures_this_cycle.add(signature)
                    if effective_fb_post_id:
                        seen_fb_post_ids_this_cycle.add(effective_fb_post_id)
                    processed_this_round = True
                    
                    # LOG HIT
                    post_matched = True
                    post_matched_keyword = matched_keyword
                    process_steps.append(f"Decision: HIT. Matched keyword '{matched_keyword}'. Navigation succeeded: url='{url}', final_sig='{signature}'")
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        effective_fb_post_id, signature, post_matched, post_matched_keyword,
                        None, "\n".join(process_steps)
                    )
                    break

                if image_urls and settings.vision_on_text_miss and scr.all_images_cached_with_no_match(conn, image_urls):
                    log("[scrape]   SKIP vision: all images cached with no prior keyword match")
                    process_steps.append("SKIP: all images already cached with no prior keyword match.")
                    post_skip_reason = "Vision Cached Miss"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps)
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                if image_urls and not settings.vision_on_text_miss:
                    log("[scrape]   SKIP vision: VISION_ON_TEXT_MISS disabled")
                    process_steps.append("SKIP: vision on text miss is disabled.")
                    post_skip_reason = "Vision Disabled"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps)
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                if image_urls and settings.vision_on_text_miss:
                    cycle_metrics["vision_runs"] += 1
                    log(f"[scrape] No text match. Running vision analysis on {len(image_urls)} images...")
                    post_vision_run = True
                    process_steps.append(f"Running vision analysis on {len(image_urls)} image(s)...")
                    vision_keyword, alert_images_b64, match_rationale = scr.analyze_post_images_with_vision(
                        conn, image_urls, db_keywords, settings=settings
                    )
                    post_vision_results = match_rationale or "No match"
                    process_steps.append(f"Vision analysis completed. Results: {post_vision_results}")
                    if vision_keyword:
                        cycle_metrics["vision_matches"] += 1
                        log(f"[scrape] Vision API match found: keyword '{vision_keyword}'!")
                        matched_keyword = vision_keyword
                        screenshot_b64 = alert_images_b64[0] if alert_images_b64 else None

                        url, fb_post_id = scr.click_into_post(driver, refreshed_container, author)
                        log(f"[scrape]   Navigation result: url='{url}', fb_post_id={fb_post_id}")
                        if not url:
                            log("[scrape]   SKIP: vision match but could not get permalink")
                            process_steps.append("SKIP: vision match but could not retrieve permalink URL.")
                            post_skip_reason = "No Permalink URL (Vision)"
                            from scraper.db import insert_post_processing_log
                            insert_post_processing_log(
                                conn, run_id, group_url, author, fb_post_time, body, image_urls,
                                fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                                post_skip_reason, "\n".join(process_steps),
                                vision_run=post_vision_run, vision_results=post_vision_results
                            )
                            continue

                        effective_fb_post_id = fb_post_id or fb_post_id_from_card
                        signature = scr.make_post_signature(
                            author, fb_post_time, original_body, image_urls, effective_fb_post_id
                        )
                        log(f"[scrape]   Final signature: '{signature}'")

                        posts_to_save.append(
                            (
                                signature,
                                effective_fb_post_id,
                                url,
                                fb_post_time,
                                author,
                                original_body,
                                image_urls,
                                group_url,
                                screenshot_b64,
                                matched_keyword,
                                match_rationale,
                                alert_images_b64,
                            )
                        )
                        seen_signatures_this_cycle.add(signature)
                        if effective_fb_post_id:
                            seen_fb_post_ids_this_cycle.add(effective_fb_post_id)
                        processed_this_round = True
                        
                        # LOG HIT
                        post_matched = True
                        post_matched_keyword = matched_keyword
                        process_steps.append(f"Decision: HIT (Vision). Matched keyword '{matched_keyword}'. Navigation succeeded: url='{url}', final_sig='{signature}'")
                        from scraper.db import insert_post_processing_log
                        insert_post_processing_log(
                            conn, run_id, group_url, author, fb_post_time, body, image_urls,
                            effective_fb_post_id, signature, post_matched, post_matched_keyword,
                            None, "\n".join(process_steps),
                            vision_run=post_vision_run, vision_results=post_vision_results
                        )
                        break

                    log("[scrape] Vision API: No matching objects/labels found.")
                    process_steps.append("Decision: MISS (Vision). No matching labels found.")
                    post_skip_reason = "Vision Miss"
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author, fb_post_time, body, image_urls,
                        fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                        post_skip_reason, "\n".join(process_steps),
                        vision_run=post_vision_run, vision_results=post_vision_results
                    )
                    _mark_seen(preliminary_sig, fb_post_id_from_card)
                    processed_this_round = True
                    continue

                log("[scrape]   No text or image content to analyze; marking seen")
                process_steps.append("Decision: MISS. No text keywords matched, and no image URLs available for vision check.")
                post_skip_reason = "No match"
                from scraper.db import insert_post_processing_log
                insert_post_processing_log(
                    conn, run_id, group_url, author, fb_post_time, body, image_urls,
                    fb_post_id_from_card, preliminary_sig, post_matched, post_matched_keyword,
                    post_skip_reason, "\n".join(process_steps)
                )
                _mark_seen(preliminary_sig, fb_post_id_from_card)
                processed_this_round = True
                continue
            except StaleElementReferenceException as e:
                log(f"[scrape] Candidate #{idx} became stale during processing; skipping candidate.")
                cycle_metrics["extract_stale_skips"] += 1
                if 'process_steps' in locals():
                    process_steps.append(f"ERROR: Candidate became stale: {e}")
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author if 'author' in locals() else None,
                        fb_post_time if 'fb_post_time' in locals() else None,
                        body if 'body' in locals() else None,
                        image_urls if 'image_urls' in locals() else None,
                        fb_post_id_from_card if 'fb_post_id_from_card' in locals() else None,
                        preliminary_sig if 'preliminary_sig' in locals() else None,
                        False, None, f"Stale Element Error: {e}", "\n".join(process_steps)
                    )
            except Exception as e:
                log(f"[scrape] Error processing candidate #{idx}: {e}")
                if 'process_steps' in locals():
                    process_steps.append(f"ERROR: Exception occurred: {e}")
                    from scraper.db import insert_post_processing_log
                    insert_post_processing_log(
                        conn, run_id, group_url, author if 'author' in locals() else None,
                        fb_post_time if 'fb_post_time' in locals() else None,
                        body if 'body' in locals() else None,
                        image_urls if 'image_urls' in locals() else None,
                        fb_post_id_from_card if 'fb_post_id_from_card' in locals() else None,
                        preliminary_sig if 'preliminary_sig' in locals() else None,
                        False, None, f"Exception: {e}", "\n".join(process_steps)
                    )

        if not processed_this_round:
            log(f"[scrape] No more new posts found on current feed view for group {group_url}")
            break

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
    inserted = scr.save_posts(conn, posts_to_save, db_keywords, group_name)
    log(f"[scrape] Inserted {inserted} new posts into DB for group {group_url}")

    scr.dump_dom_via_js(driver)
    scr.dump_screenshot_for_debug(driver)


def main_loop():
    conn = init_db()
    driver = None

    import scraper.scraper as scr
    log_event("INFO", "scraper", "scraper_startup", "Starting background scraper thread", {
        "db_path": os.path.abspath(scr.DB_PATH),
        "headless": scr.HEADLESS
    })

    health_state.update(
        scraper_started_at=dt.datetime.now(dt.UTC).isoformat(),
        scraper_loop_alive=True
    )

    while True:
        # 1. Load runtime settings
        settings = RuntimeSettings.load_from_db(conn)

        # 2. Heartbeat
        health_state.update(
            scraper_loop_last_heartbeat_at=dt.datetime.now(dt.UTC).isoformat(),
            scraper_loop_alive=True
        )

        cycle_start = dt.datetime.now(dt.UTC).isoformat()
        scr.LAST_RUN = cycle_start
        health_state.update(last_cycle_started_at=cycle_start)

        log_event("INFO", "scraper", "cycle_start", f"=== New cycle at {cycle_start} UTC ===", {
            "min_interval": settings.min_interval_seconds,
            "max_interval": settings.max_interval_seconds
        })

        # 3. Cleanup temp files
        cleanup_temp_files()

        # Generate unique run_id for this scraping cycle
        import uuid
        cycle_run_id = f"run_{dt.datetime.now(dt.UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

        cycle_failed = False
        try:
            # 4. Load groups/keywords
            cur = conn.cursor()
            cur.execute("SELECT id, name, url FROM groups ORDER BY id")
            db_groups = cur.fetchall()

            if not db_groups:
                log("[main] No groups configured in database. Skipping this cycle.")
                active_groups_to_scrape = []
            else:
                global_keywords = load_db_keywords(conn)
                if not global_keywords:
                    log("[main] No active keywords configured. Skipping this cycle.")
                    active_groups_to_scrape = []
                else:
                    active_groups_to_scrape = db_groups

            # 5. Check session / prepare browser
            if active_groups_to_scrape:
                # Check Facebook session circuit breaker
                if not session_breaker.allow_execution():
                    log_event("WARNING", "scraper", "session_breaker_active", "Facebook session circuit breaker is OPEN. Skipping scraping phase for this cycle.")
                    scr.SESSION_STATUS = "CIRCUIT_BREAKER_OPEN"
                    health_state.update(facebook_session_status="CIRCUIT_BREAKER_OPEN")
                else:
                    log(f"[main] Processing {len(active_groups_to_scrape)} watched group(s) with {len(global_keywords)} global keyword(s)")
                    driver = ensure_driver(None)

                    # 6. Scrape groups
                    for group_row in active_groups_to_scrape:
                        group_id, group_name, group_url = group_row
                        
                        # Check group-specific circuit breaker
                        group_breaker = get_group_breaker(group_url)
                        if not group_breaker.allow_execution():
                            log_event("WARNING", "scraper", "group_breaker_active", f"Group circuit breaker is OPEN for '{group_name}'. Skipping.")
                            continue

                        log(f"[main] Processing group: '{group_name}' ({group_url})")
                        try:
                            scrape_once(driver, conn, group_id, group_name, group_url, run_id=cycle_run_id, settings=settings)
                            group_breaker.record_success()
                            health_state.reset_failure("consecutive_group_failures")
                            now_iso = dt.datetime.now(dt.UTC).isoformat()
                            health_state.update(
                                last_successful_group_scrape_at=now_iso,
                                last_successful_group=group_name,
                                last_successful_scrape_at=now_iso
                            )
                            from scraper.db import set_setting
                            set_setting(conn, "last_successful_group_scrape_at", now_iso)
                            set_setting(conn, "last_successful_group", group_name)
                            set_setting(conn, "last_successful_scrape_at", now_iso)
                        except Exception as e:
                            log(f"[main] Error scraping group '{group_name}': {e}")
                            group_breaker.record_failure(str(e))
                            health_state.increment_failure("consecutive_group_failures")
                            health_state.update(
                                last_error_component="scraper",
                                last_error_message=f"Group '{group_name}' scrape error: {e}",
                                last_error_at=dt.datetime.now(dt.UTC).isoformat()
                            )
                            notify_exception(e, context={"component": "scraper", "group": group_name})

                        time.sleep(random.uniform(3, 7))

                    # 7. Verify matched links
                    if driver is not None:
                        try:
                            verify_matched_links_validity(driver, conn)
                        except Exception as e:
                            log(f"[main] Error checking link validity: {e}")
                            notify_exception(e, context={"component": "link_validity_check"})

            # 8. Prune DB
            prune_old_posts(conn)

            # Reset cycle failure counter on complete cycle success
            health_state.reset_failure("consecutive_cycle_failures")
            now_iso = dt.datetime.now(dt.UTC).isoformat()
            health_state.update(last_successful_cycle_at=now_iso)
            from scraper.db import set_setting
            set_setting(conn, "last_successful_cycle_at", now_iso)

        except Exception as e:
            cycle_failed = True
            log(f"[main] Error during cycle: {e}")
            health_state.increment_failure("consecutive_cycle_failures")
            health_state.update(
                last_error_component="scraper",
                last_error_message=f"Cycle execution error: {e}",
                last_error_at=dt.datetime.now(dt.UTC).isoformat()
            )
            notify_exception(e, context={"component": "scraper", "phase": "cycle"})

        finally:
            # 11. Close browser
            if driver is not None:
                try:
                    driver.quit()
                    log("[driver] Closed Chrome instance to release memory")
                except Exception as e:
                    log(f"[driver] Error closing Chrome instance: {e}")
                driver = None

        cycle_end = dt.datetime.now(dt.UTC).isoformat()
        health_state.update(last_cycle_finished_at=cycle_end)

        log_event("INFO", "scraper", "cycle_end", f"=== Cycle completed at {cycle_end} UTC ===")

        # 10. Compute next sleep
        consec_failures = health_state.get_snapshot()["consecutive_cycle_failures"]
        wait_s = get_next_sleep_seconds(consec_failures, settings.min_interval_seconds, settings.max_interval_seconds)
        health_state.update(current_backoff_seconds=wait_s)
        
        log(f"[main] Sleeping for {int(wait_s)} seconds...")
        time.sleep(wait_s)
