import os
import time
import random
import datetime as dt

from scraper.logging import log, log_event
from scraper.config import get_settings
from scraper.state import health_state
from scraper.resilience import session_breaker, get_group_breaker, get_next_sleep_seconds
from scraper.error_reporting import notify_exception
from scraper.db import (
    init_db,
    prune_old_posts,
    set_setting,
    load_db_keywords,
)
from scraper.settings import RuntimeSettings
from scraper.resources import get_open_fd_count
from scraper.blob_store import prune_orphaned_screenshots
from scraper import worker_status
from scraper.browser import (
    cleanup_temp_files,
    ensure_driver,
    is_browser_responsive,
    reap_zombie_children,
    safe_quit_driver,
    should_recycle_browser,
    capture_element_screenshot_base64,
)
from scraper.facebook_parser import verify_matched_links_validity
from scraper.runtime_state import runtime_state
from scraper.notifications import dispatch_pending_alerts
from scraper.db_posts import save_posts
from scraper.scrape_phases import (
    build_scrape_context,
    repair_session_if_needed,
    scroll_and_prepare_feed,
    load_funnel_state,
    run_match_funnel,
    finalize_scrape,
)

__all__ = [
    "main_loop",
    "scrape_once",
    "save_posts",
    "capture_element_screenshot_base64",
]


def scrape_once(driver, conn, group_id: int, group_name: str, group_url: str, settings=None, run_id=None):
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
    browser_created_at = None
    browser_cycles_completed = 0

    settings = get_settings()
    log_event(
        "INFO",
        "scraper",
        "scraper_startup",
        "Starting background scraper thread",
        {"db_path": os.path.abspath(settings.DB_PATH), "headless": settings.HEADLESS},
    )

    health_state.record_heartbeat("running")
    health_state.update(
        scraper_started_at=dt.datetime.now(dt.UTC).isoformat(),
        scraper_loop_alive=True,
        worker_status="running",
    )

    try:
        while stop_event is None or not stop_event.is_set():
            # 1. Load runtime settings
            settings = RuntimeSettings.load_from_db(conn)

            # 2. Heartbeat
            health_state.record_heartbeat("scraping")

            cycle_start = dt.datetime.now(dt.UTC).isoformat()
            runtime_state.set_last_run(cycle_start)
            health_state.update(last_cycle_started_at=cycle_start)

            log_event(
                "INFO",
                "scraper",
                "cycle_start",
                f"=== New cycle at {cycle_start} UTC ===",
                {"min_interval": settings.min_interval_seconds, "max_interval": settings.max_interval_seconds},
            )

            # Replay any alerts from posts committed before a prior crash
            dispatch_pending_alerts(conn)

            # 3. Cleanup temp files and orphaned screenshots
            cleanup_temp_files()
            worker_status.clean_stale_tmp_files()
            prune_orphaned_screenshots(conn)
            reap_zombie_children()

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
                        log_event(
                            "WARNING",
                            "scraper",
                            "session_breaker_active",
                            "Facebook session circuit breaker is OPEN. Skipping scraping phase for this cycle.",
                        )
                        runtime_state.set_session_status("CIRCUIT_BREAKER_OPEN")
                        health_state.update(facebook_session_status="CIRCUIT_BREAKER_OPEN")
                    else:
                        log(
                            f"[main] Processing {len(active_groups_to_scrape)} watched group(s) with {len(global_keywords)} global keyword(s)"
                        )

                        # Check if browser needs recycling due to cycle count or age limit
                        if driver is not None:
                            recycle, reason = should_recycle_browser(
                                driver,
                                created_at=browser_created_at,
                                cycle_count=browser_cycles_completed,
                                max_age_seconds=getattr(settings, "browser_max_age_seconds", 3600),
                                max_cycles=getattr(settings, "browser_max_cycles", 10),
                            )
                            if recycle:
                                log(f"[main] Recycling browser: {reason}")
                                safe_quit_driver(driver)
                                reap_zombie_children()
                                health_state.increment_failure("browser_clean_exits_total")
                                driver = None
                                browser_created_at = None
                                browser_cycles_completed = 0

                        prev_driver = driver
                        driver = ensure_driver(driver)
                        if driver is not prev_driver:
                            browser_created_at = time.time()
                            browser_cycles_completed = 0
                            if prev_driver is not None:
                                health_state.increment_failure("browser_restarts_total")
                            else:
                                health_state.increment_failure("browser_starts_total")

                        browser_cycles_completed += 1

                        # 6. Scrape groups
                        for group_row in active_groups_to_scrape:
                            group_id, group_name, group_url = group_row

                            # Check group-specific circuit breaker
                            group_breaker = get_group_breaker(group_url)
                            if not group_breaker.allow_execution():
                                log_event(
                                    "WARNING",
                                    "scraper",
                                    "group_breaker_active",
                                    f"Group circuit breaker is OPEN for '{group_name}'. Skipping.",
                                )
                                continue

                            log(f"[main] Processing group: '{group_name}' ({group_url})")
                            try:
                                scrape_once(
                                    driver,
                                    conn,
                                    group_id,
                                    group_name,
                                    group_url,
                                    run_id=cycle_run_id,
                                    settings=settings,
                                )
                                group_breaker.record_success()
                                health_state.reset_failure("consecutive_group_failures")
                                now_iso = dt.datetime.now(dt.UTC).isoformat()
                                health_state.update(
                                    last_successful_group_scrape_at=now_iso,
                                    last_successful_group=group_name,
                                    last_successful_scrape_at=now_iso,
                                )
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
                                    last_error_at=dt.datetime.now(dt.UTC).isoformat(),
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
                health_state.increment_failure("cycles_completed_total")
                now_iso = dt.datetime.now(dt.UTC).isoformat()
                current_fds = get_open_fd_count() or 0
                peak_fds = max(health_state.get_snapshot().get("peak_open_fds", 0), current_fds)
                health_state.update(
                    last_successful_cycle_at=now_iso,
                    peak_open_fds=peak_fds,
                )
                set_setting(conn, "last_successful_cycle_at", now_iso)

            except Exception as e:
                log(f"[main] Error during cycle: {e}")
                health_state.increment_failure("consecutive_cycle_failures")
                health_state.increment_failure("cycles_failed_total")
                health_state.update(
                    last_error_component="scraper",
                    last_error_message=f"Cycle execution error: {e}",
                    last_error_at=dt.datetime.now(dt.UTC).isoformat(),
                )
                notify_exception(e, context={"component": "scraper", "phase": "cycle"})
                if driver is not None and not is_browser_responsive(driver):
                    log("[driver] Browser became unresponsive during cycle error; closing driver")
                    safe_quit_driver(driver)
                    health_state.increment_failure("browser_clean_exits_total")
                    driver = None
                    browser_created_at = None
                    browser_cycles_completed = 0

            finally:
                # If browser reuse is disabled, close the driver at cycle end
                if not getattr(settings, "reuse_browser", True) and driver is not None:
                    log("[driver] Browser reuse disabled; closing Chrome instance")
                    safe_quit_driver(driver)
                    health_state.increment_failure("browser_clean_exits_total")
                    driver = None
                    browser_created_at = None
                    browser_cycles_completed = 0

            cycle_end = dt.datetime.now(dt.UTC).isoformat()
            health_state.update(last_cycle_finished_at=cycle_end)

            log_event("INFO", "scraper", "cycle_end", f"=== Cycle completed at {cycle_end} UTC ===")

            # 10. Compute next sleep
            consec_failures = health_state.get_snapshot()["consecutive_cycle_failures"]
            wait_s = get_next_sleep_seconds(
                consec_failures, settings.min_interval_seconds, settings.max_interval_seconds
            )
            health_state.update(current_backoff_seconds=wait_s)

            reap_zombie_children()
            log(f"[main] Sleeping for {int(wait_s)} seconds...")
            health_state.record_heartbeat("sleeping")
            if stop_event is not None:
                stop_event.wait(timeout=wait_s)
            else:
                time.sleep(wait_s)

    finally:
        if driver is not None:
            log("[main] Scraper loop exiting; closing active Chrome instance")
            safe_quit_driver(driver)
            reap_zombie_children()
            health_state.increment_failure("browser_clean_exits_total")
            driver = None
        else:
            reap_zombie_children()

    health_state.update(scraper_loop_alive=False, worker_status="stopped")
    log("[main] Scraper loop stopped (shutdown requested)")
