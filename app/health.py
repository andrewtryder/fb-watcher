# app/health.py
import sqlite3
from fastapi import APIRouter, Depends, HTTPException

from app.auth import verify_api_auth
from app.db import get_db

router = APIRouter()


@router.get("/healthz")
def healthz():
    return {"status": "healthy"}


@router.get("/readyz")
def readyz():
    try:
        from scraper.config import get_settings

        db_path = get_settings().DB_PATH
        conn = sqlite3.connect(db_path)
        conn.execute("SELECT 1")
        conn.close()
        return {"status": "ready"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Database unreachable: {e}")


@router.get("/api/health", dependencies=[Depends(verify_api_auth)])
def api_health(db=Depends(get_db)):
    from scraper.state import health_state
    from scraper.db import (
        get_image_stats,
        get_parse_stats,
        get_setting,
        get_vision_usage_stats,
    )

    state_snapshot = health_state.get_snapshot()
    db_reachable = True
    try:
        db.execute("SELECT 1")
    except Exception:
        db_reachable = False

    parse_stats = {}
    image_stats = {}
    vision_usage = {}
    if db_reachable:
        try:
            parse_stats = get_parse_stats(db)
            image_stats = get_image_stats(db)
            vision_usage = get_vision_usage_stats(db)
        except Exception:
            pass

    # Retrieve persisted properties from settings table if in-memory ones are empty
    last_successful_cycle_at = state_snapshot.get("last_successful_cycle_at")
    if not last_successful_cycle_at and db_reachable:
        last_successful_cycle_at = get_setting(db, "last_successful_cycle_at", None)

    last_successful_group_scrape_at = state_snapshot.get("last_successful_group_scrape_at")
    if not last_successful_group_scrape_at and db_reachable:
        last_successful_group_scrape_at = get_setting(db, "last_successful_group_scrape_at", None)

    last_successful_group = state_snapshot.get("last_successful_group")
    if not last_successful_group and db_reachable:
        last_successful_group = get_setting(db, "last_successful_group", None)

    last_match_saved_at = state_snapshot.get("last_match_saved_at")
    if not last_match_saved_at and db_reachable:
        last_match_saved_at = get_setting(db, "last_match_saved_at", None)

    last_alert_sent_at = state_snapshot.get("last_alert_sent_at")
    if not last_alert_sent_at and db_reachable:
        last_alert_sent_at = get_setting(db, "last_alert_sent_at", None)

    # Alias handling: define explicitly as group success
    last_successful_scrape_at = last_successful_group_scrape_at

    fb_session_status = state_snapshot.get("facebook_session_status")
    if (not fb_session_status or fb_session_status == "UNKNOWN") and db_reachable:
        fb_session_status = get_setting(db, "facebook_session_status", "UNKNOWN")

    # Retrieve supervisor status if running in supervised container
    supervisor_status = None
    try:
        from supervisor import get_supervisor_status

        supervisor_status = get_supervisor_status()
    except Exception:
        pass

    worker_status = state_snapshot.get("worker_status", "unknown")
    is_stale = state_snapshot.get("is_stale", False)
    scraper_loop_alive = state_snapshot.get("scraper_loop_alive", False)

    # Component-level health indicators
    web_component = {"status": "healthy", "alive": True}
    db_component = {
        "status": "healthy" if db_reachable else "unhealthy",
        "reachable": db_reachable,
    }

    if not scraper_loop_alive:
        worker_comp_status = (
            "unhealthy" if worker_status in ("crashed", "stopped") else ("degraded" if is_stale else "inactive")
        )
    else:
        worker_comp_status = "healthy"

    worker_component = {
        "status": worker_comp_status,
        "worker_status": worker_status,
        "pid": state_snapshot.get("worker_pid"),
        "is_stale": is_stale,
        "heartbeat_age_seconds": state_snapshot.get("heartbeat_age_seconds"),
        "published_at": state_snapshot.get("published_at"),
    }

    scraper_component = {
        "status": "healthy" if scraper_loop_alive and not is_stale else "degraded",
        "loop_alive": scraper_loop_alive,
        "consecutive_cycle_failures": state_snapshot.get("consecutive_cycle_failures", 0),
        "consecutive_group_failures": state_snapshot.get("consecutive_group_failures", 0),
        "facebook_session_status": fb_session_status,
        "circuit_breakers": state_snapshot.get("circuit_breakers", {}),
    }

    # Evaluate overall status
    if not db_reachable or worker_status in ("crashed", "stopped", "failed"):
        overall_status = "unhealthy"
    elif is_stale or state_snapshot.get("consecutive_cycle_failures", 0) > 0 or worker_status in ("stale", "error"):
        overall_status = "degraded"
    else:
        overall_status = "healthy"

    supervisor_restarts = 0
    if supervisor_status and isinstance(supervisor_status.get("children"), dict):
        for child_info in supervisor_status["children"].values():
            if isinstance(child_info, dict):
                supervisor_restarts += child_info.get("restarts_total", 0)

    trends = {
        "browser_starts_total": state_snapshot.get("browser_starts_total", 0),
        "browser_restarts_total": state_snapshot.get("browser_restarts_total", 0),
        "browser_clean_exits_total": state_snapshot.get("browser_clean_exits_total", 0),
        "cycles_completed_total": state_snapshot.get("cycles_completed_total", 0),
        "cycles_failed_total": state_snapshot.get("cycles_failed_total", 0),
        "peak_open_fds": state_snapshot.get("peak_open_fds", 0),
        "process_restarts_total": supervisor_restarts,
    }

    health_info = {
        "status": overall_status,
        "overall_status": overall_status,
        "web_alive": True,
        "db_reachable": db_reachable,
        "scraper_loop_alive": scraper_loop_alive,
        "scraper_loop_last_heartbeat_at": state_snapshot.get("scraper_loop_last_heartbeat_at"),
        "last_cycle_started_at": state_snapshot.get("last_cycle_started_at"),
        "last_cycle_finished_at": state_snapshot.get("last_cycle_finished_at"),
        "last_successful_cycle_at": last_successful_cycle_at,
        "last_successful_group_scrape_at": last_successful_group_scrape_at,
        "last_successful_group": last_successful_group,
        "last_match_saved_at": last_match_saved_at,
        "last_successful_scrape_at": last_successful_scrape_at,
        "facebook_session_status": fb_session_status,
        "facebook_session_last_checked_at": state_snapshot.get("facebook_session_last_checked_at"),
        "last_alert_sent_at": last_alert_sent_at,
        "consecutive_cycle_failures": state_snapshot.get("consecutive_cycle_failures", 0),
        "consecutive_group_failures": state_snapshot.get("consecutive_group_failures", 0),
        "consecutive_facebook_session_failures": state_snapshot.get("consecutive_facebook_session_failures", 0),
        "consecutive_vision_failures": state_snapshot.get("consecutive_vision_failures", 0),
        "consecutive_smtp_failures": state_snapshot.get("consecutive_smtp_failures", 0),
        "circuit_breakers": state_snapshot.get("circuit_breakers", {}),
        "current_backoff_seconds": state_snapshot.get("current_backoff_seconds", 0.0),
        "worker_status": worker_status,
        "worker_pid": state_snapshot.get("worker_pid"),
        "is_stale": is_stale,
        "heartbeat_age_seconds": state_snapshot.get("heartbeat_age_seconds"),
        "components": {
            "web": web_component,
            "database": db_component,
            "worker": worker_component,
            "scraper": scraper_component,
            "supervisor": supervisor_status,
        },
        "trends": trends,
        "last_error_summary": {
            "component": state_snapshot.get("last_error_component"),
            "message": state_snapshot.get("last_error_message"),
            "timestamp": state_snapshot.get("last_error_at"),
        },
        "metrics": {
            "parse_stats": parse_stats,
            "image_stats": image_stats,
            "vision_usage": vision_usage,
        },
    }
    return health_info
