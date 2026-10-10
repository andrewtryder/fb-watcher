# app/routers/settings.py
"""Runtime settings persistence and notification test-send endpoint."""

import os
import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException

from app.auth import verify_api_auth, verify_csrf
from app.db import get_db
from app.services.notification_test import send_test_notification
from scraper.settings import RuntimeSettings

router = APIRouter(dependencies=[Depends(verify_api_auth), Depends(verify_csrf)])

SECRET_MASK = "••••••••"


def is_secret_masked(val: str | None) -> bool:
    """Check if a submitted secret value is a redacted mask string."""
    if not val:
        return False
    clean = val.strip()
    return clean == SECRET_MASK or clean.startswith("••••") or clean.startswith("****")


@router.get("/api/settings")
def get_settings(db: sqlite3.Connection = Depends(get_db)):
    settings = RuntimeSettings.load_from_db(db)
    has_push_user = bool(settings.pushover_user_key)
    has_push_app = bool(settings.pushover_app_key)
    return {
        "smtp_server": settings.smtp_server,
        "smtp_port": settings.smtp_port,
        "smtp_user": settings.smtp_user,
        "alert_recipient": settings.alert_recipient,
        "has_password": bool(os.getenv("SMTP_PASSWORD", "").strip("'\"")),
        "has_pushover_user_key": has_push_user,
        "has_pushover_app_key": has_push_app,
        "min_interval_seconds": settings.min_interval_seconds,
        "max_interval_seconds": settings.max_interval_seconds,
        "max_new_posts_per_cycle": settings.max_new_posts_per_cycle,
        "scan_target_candidates": settings.scan_target_candidates,
        "max_matches_per_cycle": settings.max_matches_per_cycle,
        "unmatched_recheck_hours": settings.unmatched_recheck_hours,
        "vision_max_images_per_post": settings.vision_max_images_per_post,
        "vision_on_text_miss": settings.vision_on_text_miss,
        "google_vision_enabled": settings.google_vision_enabled,
        "azure_vision_enabled": settings.azure_vision_enabled,
        "azure_vision_endpoint": settings.azure_vision_endpoint,
        "azure_vision_api_version": settings.azure_vision_api_version,
        "azure_vision_monthly_limit": settings.azure_vision_monthly_limit,
        "google_vision_monthly_limit": settings.google_vision_monthly_limit,
        "notification_provider": settings.notification_provider,
        "pushover_user_key": SECRET_MASK if has_push_user else "",
        "pushover_app_key": SECRET_MASK if has_push_app else "",
    }


@router.post("/api/settings")
def save_settings(
    smtp_user: str = Form(""),
    alert_recipient: str = Form(""),
    smtp_server: str = Form("smtp.gmail.com"),
    smtp_port: int = Form(587),
    smtp_password: str = Form(None),
    min_interval_seconds: int = Form(240),
    max_interval_seconds: int = Form(600),
    max_new_posts_per_cycle: int = Form(25),
    scan_target_candidates: int = Form(25),
    max_matches_per_cycle: int = Form(5),
    unmatched_recheck_hours: int = Form(48),
    vision_max_images_per_post: int = Form(2),
    vision_on_text_miss: bool = Form(True),
    google_vision_enabled: bool = Form(True),
    azure_vision_enabled: bool = Form(True),
    azure_vision_endpoint: str = Form(""),
    azure_vision_api_version: str = Form("2023-10-01"),
    azure_vision_monthly_limit: int = Form(5000),
    google_vision_monthly_limit: int = Form(1000),
    notification_provider: str = Form("none"),
    pushover_user_key: str = Form(""),
    pushover_app_key: str = Form(""),
    clear_pushover_credentials: bool = Form(False),
    db: sqlite3.Connection = Depends(get_db),
):
    if min_interval_seconds < 10:
        raise HTTPException(status_code=400, detail="Minimum interval must be at least 10 seconds")
    if max_interval_seconds < min_interval_seconds:
        raise HTTPException(
            status_code=400, detail="Maximum interval must be greater than or equal to minimum interval"
        )
    if smtp_port <= 0 or smtp_port > 65535:
        raise HTTPException(status_code=400, detail="Invalid SMTP port")
    if max_new_posts_per_cycle <= 0:
        raise HTTPException(status_code=400, detail="Max new posts per cycle must be greater than 0")
    if scan_target_candidates <= 0:
        raise HTTPException(status_code=400, detail="Scan target candidates must be greater than 0")
    if max_matches_per_cycle <= 0:
        raise HTTPException(status_code=400, detail="Max matches per cycle must be greater than 0")
    if vision_max_images_per_post < 0:
        raise HTTPException(status_code=400, detail="Vision max images per post cannot be negative")
    if unmatched_recheck_hours < 0:
        raise HTTPException(status_code=400, detail="Unmatched recheck hours cannot be negative")
    if azure_vision_monthly_limit < 0 or google_vision_monthly_limit < 0:
        raise HTTPException(status_code=400, detail="Vision monthly limits cannot be negative")

    provider_clean = notification_provider.strip().lower()
    if provider_clean not in ("none", "pushover", "email"):
        raise HTTPException(status_code=400, detail="Invalid notification provider")

    if provider_clean == "email":
        if not smtp_user.strip() or not alert_recipient.strip():
            raise HTTPException(
                status_code=400,
                detail="SMTP User and Alert Recipient are required when Email notifications are enabled",
            )

    current_settings = RuntimeSettings.load_from_db(db)

    # Check for explicit purge request
    clean_push_user = pushover_user_key.strip()
    clean_push_app = pushover_app_key.strip()
    should_clear_pushover = (
        clear_pushover_credentials
        or clean_push_user in ("__CLEAR__", "__DELETE__")
        or clean_push_app in ("__CLEAR__", "__DELETE__")
    )

    if provider_clean == "pushover":
        # Determine effective credentials: newly submitted > current effective (DB or env)
        effective_user = (
            clean_push_user
            if (clean_push_user and not is_secret_masked(clean_push_user) and not should_clear_pushover)
            else current_settings.pushover_user_key
        )
        effective_app = (
            clean_push_app
            if (clean_push_app and not is_secret_masked(clean_push_app) and not should_clear_pushover)
            else current_settings.pushover_app_key
        )
        if not effective_user or not effective_app:
            raise HTTPException(
                status_code=400,
                detail="Pushover User Key and Application Key are required when Pushover notifications are enabled",
            )

    cursor = db.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

    settings_to_save = {
        "smtp_server": smtp_server.strip(),
        "smtp_port": str(smtp_port),
        "smtp_user": smtp_user.strip(),
        "alert_recipient": alert_recipient.strip(),
        "min_interval_seconds": str(min_interval_seconds),
        "max_interval_seconds": str(max_interval_seconds),
        "max_new_posts_per_cycle": str(max_new_posts_per_cycle),
        "scan_target_candidates": str(scan_target_candidates),
        "max_matches_per_cycle": str(max_matches_per_cycle),
        "unmatched_recheck_hours": str(unmatched_recheck_hours),
        "vision_max_images_per_post": str(vision_max_images_per_post),
        "vision_on_text_miss": "1" if vision_on_text_miss else "0",
        "google_vision_enabled": "1" if google_vision_enabled else "0",
        "azure_vision_enabled": "1" if azure_vision_enabled else "0",
        "azure_vision_endpoint": azure_vision_endpoint.strip(),
        "azure_vision_api_version": azure_vision_api_version.strip(),
        "azure_vision_monthly_limit": str(azure_vision_monthly_limit),
        "google_vision_monthly_limit": str(google_vision_monthly_limit),
        "notification_provider": provider_clean,
    }

    for key, val in settings_to_save.items():
        cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, val))

    # Handle Pushover credentials in SQLite:
    # 1. If explicit clear was requested, purge them from SQLite.
    # 2. If a brand-new unmasked, non-empty value was provided, update it in SQLite.
    # 3. If masked or blank: DO NOTHING (preserves existing DB credentials without writing env vars to DB).
    if should_clear_pushover:
        cursor.execute("DELETE FROM settings WHERE key IN ('pushover_user_key', 'pushover_app_key')")
    else:
        if clean_push_user and not is_secret_masked(clean_push_user):
            cursor.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("pushover_user_key", clean_push_user)
            )
        if clean_push_app and not is_secret_masked(clean_push_app):
            cursor.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("pushover_app_key", clean_push_app)
            )

    db.commit()
    return {"status": "success", "message": "Settings updated successfully"}


@router.post("/api/settings/clear-pushover-credentials")
def clear_pushover_credentials_endpoint(db: sqlite3.Connection = Depends(get_db)):
    """Explicitly purge stored Pushover credentials from the SQLite database."""
    from scraper.db_settings import clear_db_pushover_credentials

    clear_db_pushover_credentials(db)
    return {"status": "success", "message": "Pushover credentials purged from database"}


@router.post("/api/test-notification")
def test_notification(
    notification_provider: str = Form(...),
    smtp_server: str = Form(""),
    smtp_port: int = Form(587),
    smtp_user: str = Form(""),
    alert_recipient: str = Form(""),
    pushover_user_key: str = Form(""),
    pushover_app_key: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
):
    current = RuntimeSettings.load_from_db(db)

    # If submitted credentials are masked or empty, fall back to configured credentials
    resolved_push_user = (
        current.pushover_user_key
        if (is_secret_masked(pushover_user_key) or not pushover_user_key.strip())
        else pushover_user_key.strip()
    )
    resolved_push_app = (
        current.pushover_app_key
        if (is_secret_masked(pushover_app_key) or not pushover_app_key.strip())
        else pushover_app_key.strip()
    )

    resolved_smtp_server = smtp_server.strip() or current.smtp_server
    resolved_smtp_user = smtp_user.strip() or current.smtp_user
    resolved_alert_recipient = alert_recipient.strip() or current.alert_recipient
    resolved_smtp_port = smtp_port if smtp_port > 0 else current.smtp_port

    return send_test_notification(
        notification_provider=notification_provider,
        smtp_server=resolved_smtp_server,
        smtp_port=resolved_smtp_port,
        smtp_user=resolved_smtp_user,
        alert_recipient=resolved_alert_recipient,
        pushover_user_key=resolved_push_user,
        pushover_app_key=resolved_push_app,
    )
