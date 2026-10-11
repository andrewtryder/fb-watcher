# app/routers/health.py
"""Dashboard status endpoint (metrics + groups/keywords snapshot for the UI).

Not to be confused with app/health.py, which exposes the Fly.io/uptime
healthchecks (/healthz, /readyz, /api/health).
"""

import sqlite3

from fastapi import APIRouter, Depends

from app.auth import verify_api_auth, verify_csrf
from app.db import get_db
from app.services.metrics import get_system_metrics
from scraper.config import get_settings
from scraper.db import get_image_stats, get_parse_stats, get_vision_usage_stats
from scraper.logging import get_log_buffer
from scraper.runtime_state import runtime_state

router = APIRouter(dependencies=[Depends(verify_api_auth), Depends(verify_csrf)])


@router.get("/api/status")
def get_status(db: sqlite3.Connection = Depends(get_db)):
    active_keywords = []
    active_groups = []
    try:
        cur = db.cursor()
        cur.execute("SELECT word FROM keywords ORDER BY word")
        active_keywords = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT id, name, url FROM groups ORDER BY name")
        active_groups = [dict(row) for row in cur.fetchall()]
    except Exception:
        pass

    sys_metrics = get_system_metrics()
    parse_stats = get_parse_stats(db)
    image_stats = get_image_stats(db)
    vision_usage = get_vision_usage_stats(db)

    settings = get_settings()
    return {
        "status": "active",
        "headless": settings.HEADLESS,
        "targets": [g["url"] for g in active_groups] if active_groups else settings.TARGET_URLS,
        "groups": active_groups,
        "keywords_count": len(active_keywords),
        "keywords": active_keywords,
        "log_buffer": get_log_buffer(),
        "last_run": runtime_state.get_last_run(),
        "session_status": runtime_state.get_session_status(),
        "system_metrics": sys_metrics,
        "parse_stats": parse_stats,
        "image_stats": image_stats,
        "vision_usage": vision_usage,
    }
