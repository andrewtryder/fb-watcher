# scraper/db_settings.py
"""Runtime settings and keyword persistence for SQLite."""

from __future__ import annotations

import json
import os
import sqlite3

from scraper.logging import log


def seed_default_settings(conn: sqlite3.Connection) -> None:
    """Seed initial runtime settings into the settings table if missing."""
    cur = conn.cursor()
    defaults = {
        "smtp_server": os.getenv("SMTP_SERVER", "smtp.gmail.com"),
        "smtp_port": os.getenv("SMTP_PORT", "587"),
        "smtp_user": os.getenv("SMTP_USER", ""),
        "alert_recipient": os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")),
        "min_interval_seconds": os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240")),
        "max_interval_seconds": os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600")),
        "max_new_posts_per_cycle": os.getenv("MAX_NEW_POSTS_PER_CYCLE", "25"),
        "scan_target_candidates": os.getenv("SCAN_TARGET_CANDIDATES", os.getenv("MAX_NEW_POSTS_PER_CYCLE", "25")),
        "max_matches_per_cycle": os.getenv("MAX_MATCHES_PER_CYCLE", os.getenv("MAX_NEW_POSTS_PER_CYCLE", "5")),
        "vision_max_images_per_post": os.getenv("VISION_MAX_IMAGES_PER_POST", "2"),
        "unmatched_recheck_hours": os.getenv("UNMATCHED_RECHECK_HOURS", "48"),
        "vision_on_text_miss": os.getenv("VISION_ON_TEXT_MISS", "1"),
        "google_vision_enabled": os.getenv("GOOGLE_VISION_ENABLED", "1"),
        "azure_vision_enabled": os.getenv("AZURE_VISION_ENABLED", "1"),
        "azure_vision_endpoint": os.getenv("AZURE_VISION_ENDPOINT", ""),
        "azure_vision_api_version": os.getenv("AZURE_VISION_API_VERSION", "2023-10-01"),
        "azure_vision_monthly_limit": os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"),
        "google_vision_monthly_limit": os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000"),
        "notification_provider": os.getenv("NOTIFICATION_PROVIDER", "none"),
        "pushover_user_key": os.getenv("PUSHOVER_USER_KEY", ""),
        "pushover_app_key": os.getenv("PUSHOVER_APP_KEY", ""),
    }
    for key, val in defaults.items():
        if val is not None:
            val_str = str(val).strip("'\"").strip()
            cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, val_str))
    conn.commit()


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    """Retrieve a configuration string value from the settings table."""
    cur = conn.cursor()
    try:
        cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cur.fetchone()
        if row is not None and row[0] is not None:
            return str(row[0])
    except sqlite3.Error as e:
        log(f"[db] Error reading setting '{key}': {e}")
    return default


def set_setting(conn: sqlite3.Connection, key: str, value: str, commit: bool = True) -> None:
    """Insert or update a configuration key/value pair in the settings table."""
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, str(value)),
        )
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error saving setting '{key}': {e}")
        raise


def clear_db_pushover_credentials(conn: sqlite3.Connection) -> None:
    """Safely clear Pushover credentials from the SQLite settings table.

    Used when migrating secrets to environment variables / Fly secrets.
    Does not log or expose the values being deleted.
    """
    cur = conn.cursor()
    cur.execute("DELETE FROM settings WHERE key IN ('pushover_user_key', 'pushover_app_key')")
    conn.commit()


def load_db_keywords(conn: sqlite3.Connection, group_id: int | None = None) -> list[str]:
    """Load all configured matching keywords from the keywords table."""
    cur = conn.cursor()
    # group_id is reserved for future group-scoped keywords; currently global
    cur.execute("SELECT word FROM keywords ORDER BY word")
    return [row[0] for row in cur.fetchall()]


def get_exclude_keywords(conn: sqlite3.Connection) -> list[str]:
    """Load global exclude keywords from the settings table (stored as a JSON array)."""
    try:
        raw = get_setting(conn, "exclude_keywords")
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(w).strip().lower() for w in parsed if w]
    except Exception as e:
        log(f"[db] Error loading exclude_keywords: {e}")
    return []


def get_required_keywords(conn: sqlite3.Connection) -> list[str]:
    """Load global required keywords from the settings table (stored as a JSON array)."""
    try:
        raw = get_setting(conn, "required_keywords")
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(w).strip().lower() for w in parsed if w]
    except Exception as e:
        log(f"[db] Error loading required_keywords: {e}")
    return []
