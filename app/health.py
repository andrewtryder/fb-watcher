# app/health.py
import sqlite3
import datetime as dt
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
        import scraper.config as config
        db_path = getattr(config, "DB_PATH", "data/posts.db")
        conn = sqlite3.connect(db_path)
        conn.execute("SELECT 1")
        conn.close()
        return {"status": "ready"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Database unreachable: {e}")

@router.get("/api/health", dependencies=[Depends(verify_api_auth)])
def api_health(db = Depends(get_db)):
    from scraper.state import health_state
    import scraper.scraper as scr
    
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
            parse_stats = scr.get_parse_stats(db)
            image_stats = scr.get_image_stats(db)
            vision_usage = scr.get_vision_usage_stats(db)
        except Exception:
            pass

    # Retrieve persisted properties from settings table if in-memory ones are empty
    last_successful_cycle_at = state_snapshot.get("last_successful_cycle_at")
    if not last_successful_cycle_at and db_reachable:
        last_successful_cycle_at = scr.get_setting(db, "last_successful_cycle_at", None)

    last_successful_group_scrape_at = state_snapshot.get("last_successful_group_scrape_at")
    if not last_successful_group_scrape_at and db_reachable:
        last_successful_group_scrape_at = scr.get_setting(db, "last_successful_group_scrape_at", None)

    last_successful_group = state_snapshot.get("last_successful_group")
    if not last_successful_group and db_reachable:
        last_successful_group = scr.get_setting(db, "last_successful_group", None)

    last_match_saved_at = state_snapshot.get("last_match_saved_at")
    if not last_match_saved_at and db_reachable:
        last_match_saved_at = scr.get_setting(db, "last_match_saved_at", None)

    last_alert_sent_at = state_snapshot.get("last_alert_sent_at")
    if not last_alert_sent_at and db_reachable:
        last_alert_sent_at = scr.get_setting(db, "last_alert_sent_at", None)

    # Alias handling: define explicitly as group success
    last_successful_scrape_at = last_successful_group_scrape_at

    fb_session_status = state_snapshot.get("facebook_session_status")
    if (not fb_session_status or fb_session_status == "UNKNOWN") and db_reachable:
        fb_session_status = scr.get_setting(db, "facebook_session_status", "UNKNOWN")

    health_info = {
        "web_alive": True,
        "db_reachable": db_reachable,
        "scraper_loop_alive": state_snapshot.get("scraper_loop_alive", False),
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
        
        "last_error_summary": {
            "component": state_snapshot.get("last_error_component"),
            "message": state_snapshot.get("last_error_message"),
            "timestamp": state_snapshot.get("last_error_at")
        },
        
        "metrics": {
            "parse_stats": parse_stats,
            "image_stats": image_stats,
            "vision_usage": vision_usage
        }
    }
    return health_info
