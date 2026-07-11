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


@router.get("/api/settings")
def get_settings(db: sqlite3.Connection = Depends(get_db)):
    settings = RuntimeSettings.load_from_db(db)
    return {
        "smtp_server": settings.smtp_server,
        "smtp_port": settings.smtp_port,
        "smtp_user": settings.smtp_user,
        "alert_recipient": settings.alert_recipient,
        "has_password": bool(os.getenv("SMTP_PASSWORD", "").strip("'\"")),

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
        "pushover_user_key": settings.pushover_user_key,
        "pushover_app_key": settings.pushover_app_key,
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
    max_matches_per_cycle: int = Form(25),
    unmatched_recheck_hours: int = Form(0),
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
    db: sqlite3.Connection = Depends(get_db)
):
    if min_interval_seconds < 10:
        raise HTTPException(status_code=400, detail="Minimum interval must be at least 10 seconds")
    if max_interval_seconds < min_interval_seconds:
        raise HTTPException(status_code=400, detail="Maximum interval must be greater than or equal to minimum interval")
    if smtp_port <= 0:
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
            raise HTTPException(status_code=400, detail="SMTP User and Alert Recipient are required when Email notifications are enabled")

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
        "pushover_user_key": pushover_user_key.strip(),
        "pushover_app_key": pushover_app_key.strip(),
    }

    for key, val in settings_to_save.items():
        cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, val))

    db.commit()
    return {"status": "success", "message": "Settings updated successfully"}


@router.post("/api/test-notification")
def test_notification(
    notification_provider: str = Form(...),
    smtp_server: str = Form(""),
    smtp_port: int = Form(587),
    smtp_user: str = Form(""),
    alert_recipient: str = Form(""),
    pushover_user_key: str = Form(""),
    pushover_app_key: str = Form(""),
):
    return send_test_notification(
        notification_provider=notification_provider,
        smtp_server=smtp_server,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        alert_recipient=alert_recipient,
        pushover_user_key=pushover_user_key,
        pushover_app_key=pushover_app_key,
    )
