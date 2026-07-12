# scraper/jobs.py
import os
import time
import random
import datetime as dt
import sqlite3
import json

from scraper.logging import log, log_event
from scraper.config import get_settings
from scraper.state import health_state
from scraper.resilience import session_breaker, get_group_breaker, get_next_sleep_seconds
from scraper.error_reporting import notify_exception
from scraper.db import (
    init_db,
    prune_old_posts,
    set_setting,
    increment_parsed_posts_total,
    record_seen_post,
    load_db_keywords,
)
from scraper.settings import RuntimeSettings
from scraper.browser import (
    ensure_driver,
    cleanup_temp_files,
)
from scraper.facebook_parser import (
    verify_matched_links_validity,
    find_matching_keyword,
    canonicalize_url,
    expand_signature_aliases,
    filter_display_media_urls,
)
from scraper.runtime_state import runtime_state
from scraper.notifications import dispatch_pending_alerts
from scraper.blob_store import save_post_screenshot
from scraper.scrape_types import ScrapedMatch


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

def save_posts(conn, posts: list[ScrapedMatch], db_keywords, group_name: str) -> int:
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
    matched_seen_records: list[tuple[str, str, str | None]] = []

    for match in posts:
        signature = match.signature
        fb_post_id = match.fb_post_id
        url = match.url
        fb_post_time = match.fb_post_time
        author = match.author
        body = match.body
        image_urls = match.image_urls
        group_url = match.group_url
        screenshot_b64 = match.screenshot_b64
        matched_keyword = match.matched_keyword
        match_rationale = match.match_rationale
        link_status = match.link_status
        link_source = match.link_source
        link_error = match.link_error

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

        image_urls = filter_display_media_urls(image_urls or [], author=author)
        image_json = json.dumps(image_urls)
        screenshot_path = save_post_screenshot(screenshot_b64)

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
                    screenshot_path,
                    link_status,
                    link_source,
                    link_error,
                    link_valid
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    screenshot_path,
                    link_status,
                    link_source,
                    link_error,
                    1 if canon_url else None,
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

                now_iso = dt.datetime.now(dt.UTC).isoformat()
                health_state.update(
                    last_match_saved_at=now_iso,
                    last_successful_scrape_at=now_iso,
                )
                set_setting(conn, "last_match_saved_at", now_iso)
                set_setting(conn, "last_successful_scrape_at", now_iso)

                if signature and group_url:
                    matched_seen_records.append((signature, group_url, fb_post_id))

            log("[db]   INSERTED")
        except sqlite3.IntegrityError:
            log("[db]   SKIP: UNIQUE(url, group_url) constraint")
            continue
        except sqlite3.Error as e:
            log(f"[db]   SQLite error inserting row: {e}")

    conn.commit()
    log(f"[db] Commit done, {inserted} rows inserted this cycle")

    if inserted:
        dispatch_pending_alerts(conn)

    for signature, group_url, fb_post_id in matched_seen_records:
        record_seen_post(conn, signature, group_url, fb_post_id)

    return inserted


def scrape_once(driver, conn, group_id: int, group_name: str, group_url: str, settings=None, run_id=None):
    from scraper.scrape_phases import (
        build_scrape_context,
        repair_session_if_needed,
        scroll_and_prepare_feed,
        load_funnel_state,
        run_match_funnel,
        finalize_scrape,
    )

    ctx = build_scrape_context(conn, group_id, group_name, group_url, settings=settings, run_id=run_id)
    if not repair_session_if_needed(driver, conn, ctx):
        return
    scroll_and_prepare_feed(driver, ctx)
    state = load_funnel_state(conn, ctx)
    posts_to_save = run_match_funnel(driver, conn, ctx, state)
    finalize_scrape(conn, ctx, posts_to_save, state.db_keywords)


def main_loop(stop_event=None):
    """Run the scrape cycle loop until `stop_event` is set (if provided).

    `stop_event` is a `threading.Event` used for cooperative, graceful
    shutdown: it is checked at the top of every cycle and used in place of a
    plain `time.sleep()` between cycles so a shutdown request interrupts the
    inter-cycle wait immediately instead of blocking for up to
    `max_interval_seconds`. When `stop_event` is None (the default, and what
    all existing tests exercise), behavior is unchanged from before.
    """
    conn = init_db()
    driver = None

    settings = get_settings()
    log_event("INFO", "scraper", "scraper_startup", "Starting background scraper thread", {
        "db_path": os.path.abspath(settings.DB_PATH),
        "headless": settings.HEADLESS
    })

    health_state.update(
        scraper_started_at=dt.datetime.now(dt.UTC).isoformat(),
        scraper_loop_alive=True
    )

    while stop_event is None or not stop_event.is_set():
        # 1. Load runtime settings
        settings = RuntimeSettings.load_from_db(conn)

        # 2. Heartbeat
        health_state.update(
            scraper_loop_last_heartbeat_at=dt.datetime.now(dt.UTC).isoformat(),
            scraper_loop_alive=True
        )

        cycle_start = dt.datetime.now(dt.UTC).isoformat()
        runtime_state.set_last_run(cycle_start)
        health_state.update(last_cycle_started_at=cycle_start)

        log_event("INFO", "scraper", "cycle_start", f"=== New cycle at {cycle_start} UTC ===", {
            "min_interval": settings.min_interval_seconds,
            "max_interval": settings.max_interval_seconds
        })

        # Replay any alerts from posts committed before a prior crash
        dispatch_pending_alerts(conn)

        # 3. Cleanup temp files
        cleanup_temp_files()

        # Generate unique run_id for this scraping cycle
        import uuid
        cycle_run_id = f"run_{dt.datetime.now(dt.UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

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
                    runtime_state.set_session_status("CIRCUIT_BREAKER_OPEN")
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
        if stop_event is not None:
            stop_event.wait(timeout=wait_s)
        else:
            time.sleep(wait_s)

    health_state.update(scraper_loop_alive=False)
    log("[main] Scraper loop stopped (shutdown requested)")
