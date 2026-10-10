# scraper/settings.py
"""Mutable, DB-backed configuration (`RuntimeSettings`).

Unlike `scraper.config.BootstrapSettings` (env-derived, fixed for the life
of the process), these are the settings editable from the Settings UI and
meant to take effect on the next scrape cycle without a restart: SMTP
credentials, cycle intervals, vision quotas, notification provider, etc.

Resolution order for each field is: value stored in the `settings` DB table
> matching environment variable (read live on every load, not cached) >
the current `BootstrapSettings` value > a hardcoded fallback.
"""

import os
import sqlite3
from typing import Dict, Optional

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from scraper.config import BootstrapSettings, get_settings


def _str(settings_dict: Dict[str, str], db_key: str, env_key: str, default: str) -> str:
    db_val = settings_dict.get(db_key)
    if db_val is not None and db_val.strip():
        return db_val.strip()
    val = os.getenv(env_key)
    if val is not None and val.strip("'\"").strip():
        return val.strip("'\"").strip()
    return default


def _int(settings_dict: Dict[str, str], db_key: str, env_key: str, default: int) -> int:
    db_val = settings_dict.get(db_key)
    if db_val is not None and str(db_val).strip():
        try:
            return int(str(db_val).strip())
        except (ValueError, TypeError):
            pass
    val = os.getenv(env_key)
    if val is not None:
        try:
            return int(val.strip("'\"").strip())
        except (ValueError, TypeError):
            pass
    return default


def _bool(settings_dict: Dict[str, str], db_key: str, env_key: str, default: bool) -> bool:
    db_val = settings_dict.get(db_key)
    if db_val is not None and str(db_val).strip():
        val = str(db_val).strip().lower()
        return val not in ("0", "false", "no", "off")
    val = os.getenv(env_key)
    if val is not None and val.strip("'\"").strip():
        val = val.strip("'\"").strip().lower()
        return val not in ("0", "false", "no", "off")
    return default


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    smtp_server: str
    smtp_port: int
    smtp_user: str
    alert_recipient: str
    min_interval_seconds: int
    max_interval_seconds: int
    max_new_posts_per_cycle: int
    scan_target_candidates: int
    max_matches_per_cycle: int
    vision_max_images_per_post: int
    unmatched_recheck_hours: int
    vision_on_text_miss: bool
    google_vision_enabled: bool
    azure_vision_enabled: bool
    azure_vision_endpoint: str
    azure_vision_api_version: str
    azure_vision_monthly_limit: int
    google_vision_monthly_limit: int
    notification_provider: str
    pushover_user_key: str
    pushover_app_key: str
    reuse_browser: bool
    browser_max_cycles: int
    browser_max_age_seconds: int

    @field_validator("smtp_port")
    @classmethod
    def validate_smtp_port(cls, v: int) -> int:
        if v <= 0 or v > 65535:
            raise ValueError(f"Invalid SMTP port: {v}")
        return v

    @field_validator("min_interval_seconds")
    @classmethod
    def validate_min_interval(cls, v: int) -> int:
        if v < 10:
            raise ValueError(f"Minimum interval must be at least 10 seconds, got {v}")
        return v

    @field_validator("notification_provider")
    @classmethod
    def validate_notification_provider(cls, v: str) -> str:
        clean = v.strip().lower()
        if clean not in ("none", "pushover", "email"):
            raise ValueError(f"Invalid notification provider '{v}'; must be 'none', 'pushover', or 'email'")
        return clean

    @model_validator(mode="after")
    def validate_intervals(self) -> "RuntimeSettings":
        if self.max_interval_seconds < self.min_interval_seconds:
            raise ValueError(
                f"max_interval_seconds ({self.max_interval_seconds}) must be >= "
                f"min_interval_seconds ({self.min_interval_seconds})"
            )
        return self

    @classmethod
    def from_dict(
        cls,
        settings_dict: Dict[str, str],
        bootstrap: Optional[BootstrapSettings] = None,
    ) -> "RuntimeSettings":
        bootstrap = bootstrap or get_settings()

        smtp_server = _str(settings_dict, "smtp_server", "SMTP_SERVER", bootstrap.SMTP_SERVER)

        smtp_port = _int(settings_dict, "smtp_port", "SMTP_PORT", bootstrap.SMTP_PORT)
        if smtp_port <= 0 or smtp_port > 65535:
            smtp_port = 587

        smtp_user = _str(settings_dict, "smtp_user", "SMTP_USER", bootstrap.SMTP_USER)

        alert_recipient_default = bootstrap.ALERT_RECIPIENT
        if not alert_recipient_default:
            alert_recipient_default = os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")).strip("'\"")
        alert_recipient = _str(settings_dict, "alert_recipient", "ALERT_RECIPIENT", alert_recipient_default)

        try:
            min_default = int(os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240")).strip("'\""))
        except ValueError:
            min_default = bootstrap.MIN_INTERVAL_SECONDS
        min_interval_seconds = _int(settings_dict, "min_interval_seconds", "MIN_INTERVAL_SECONDS", min_default)
        if min_interval_seconds < 10:
            min_interval_seconds = 240

        try:
            max_default = int(os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600")).strip("'\""))
        except ValueError:
            max_default = bootstrap.MAX_INTERVAL_SECONDS
        max_interval_seconds = _int(settings_dict, "max_interval_seconds", "MAX_INTERVAL_SECONDS", max_default)
        if max_interval_seconds < min_interval_seconds:
            max_interval_seconds = max(min_interval_seconds, 600)

        max_new_posts_per_cycle = _int(
            settings_dict, "max_new_posts_per_cycle", "MAX_NEW_POSTS_PER_CYCLE", bootstrap.MAX_NEW_POSTS_PER_CYCLE
        )
        if max_new_posts_per_cycle <= 0:
            max_new_posts_per_cycle = 25

        scan_target_candidates = _int(
            settings_dict,
            "scan_target_candidates",
            "SCAN_TARGET_CANDIDATES",
            bootstrap.SCAN_TARGET_CANDIDATES,
        )
        if scan_target_candidates <= 0:
            scan_target_candidates = max_new_posts_per_cycle

        max_matches_per_cycle = _int(
            settings_dict,
            "max_matches_per_cycle",
            "MAX_MATCHES_PER_CYCLE",
            bootstrap.MAX_MATCHES_PER_CYCLE,
        )
        if max_matches_per_cycle <= 0:
            max_matches_per_cycle = max_new_posts_per_cycle

        vision_max_images_per_post = _int(
            settings_dict,
            "vision_max_images_per_post",
            "VISION_MAX_IMAGES_PER_POST",
            bootstrap.VISION_MAX_IMAGES_PER_POST,
        )
        if vision_max_images_per_post < 0:
            vision_max_images_per_post = 2

        unmatched_recheck_hours = _int(
            settings_dict,
            "unmatched_recheck_hours",
            "UNMATCHED_RECHECK_HOURS",
            bootstrap.UNMATCHED_RECHECK_HOURS,
        )
        if unmatched_recheck_hours < 0:
            unmatched_recheck_hours = bootstrap.UNMATCHED_RECHECK_HOURS

        vision_on_text_miss = _bool(
            settings_dict, "vision_on_text_miss", "VISION_ON_TEXT_MISS", bootstrap.VISION_ON_TEXT_MISS
        )
        google_vision_enabled = _bool(
            settings_dict, "google_vision_enabled", "GOOGLE_VISION_ENABLED", bootstrap.GOOGLE_VISION_ENABLED
        )
        azure_vision_enabled = _bool(
            settings_dict, "azure_vision_enabled", "AZURE_VISION_ENABLED", bootstrap.AZURE_VISION_ENABLED
        )

        azure_vision_endpoint = _str(
            settings_dict, "azure_vision_endpoint", "AZURE_VISION_ENDPOINT", bootstrap.AZURE_VISION_ENDPOINT
        )
        # 2023-10-01 is the current GA version (2023-07-01-preview was retired 2025-03-31).
        azure_vision_api_version = (
            _str(
                settings_dict,
                "azure_vision_api_version",
                "AZURE_VISION_API_VERSION",
                bootstrap.AZURE_VISION_API_VERSION,
            )
            or "2023-10-01"
        )

        azure_vision_monthly_limit = _int(
            settings_dict,
            "azure_vision_monthly_limit",
            "AZURE_VISION_MONTHLY_LIMIT",
            bootstrap.AZURE_VISION_MONTHLY_LIMIT,
        )
        if azure_vision_monthly_limit < 0:
            azure_vision_monthly_limit = 5000

        google_vision_monthly_limit = _int(
            settings_dict,
            "google_vision_monthly_limit",
            "GOOGLE_VISION_MONTHLY_LIMIT",
            bootstrap.GOOGLE_VISION_MONTHLY_LIMIT,
        )
        if google_vision_monthly_limit < 0:
            google_vision_monthly_limit = 1000

        notification_provider = (
            _str(settings_dict, "notification_provider", "NOTIFICATION_PROVIDER", "none").strip().lower()
        )
        if notification_provider not in ("none", "pushover", "email"):
            notification_provider = "none"

        pushover_user_key = _str(settings_dict, "pushover_user_key", "PUSHOVER_USER_KEY", bootstrap.PUSHOVER_USER_KEY)
        pushover_app_key = _str(settings_dict, "pushover_app_key", "PUSHOVER_APP_KEY", bootstrap.PUSHOVER_APP_KEY)

        reuse_browser = _bool(settings_dict, "reuse_browser", "REUSE_BROWSER", bootstrap.REUSE_BROWSER)
        browser_max_cycles = _int(
            settings_dict, "browser_max_cycles", "BROWSER_MAX_CYCLES", bootstrap.BROWSER_MAX_CYCLES
        )
        if browser_max_cycles <= 0:
            browser_max_cycles = 10
        browser_max_age_seconds = _int(
            settings_dict, "browser_max_age_seconds", "BROWSER_MAX_AGE_SECONDS", bootstrap.BROWSER_MAX_AGE_SECONDS
        )
        if browser_max_age_seconds <= 0:
            browser_max_age_seconds = 3600

        return cls(
            smtp_server=smtp_server,
            smtp_port=smtp_port,
            smtp_user=smtp_user,
            alert_recipient=alert_recipient,
            min_interval_seconds=min_interval_seconds,
            max_interval_seconds=max_interval_seconds,
            max_new_posts_per_cycle=max_new_posts_per_cycle,
            scan_target_candidates=scan_target_candidates,
            max_matches_per_cycle=max_matches_per_cycle,
            vision_max_images_per_post=vision_max_images_per_post,
            unmatched_recheck_hours=unmatched_recheck_hours,
            vision_on_text_miss=vision_on_text_miss,
            google_vision_enabled=google_vision_enabled,
            azure_vision_enabled=azure_vision_enabled,
            azure_vision_endpoint=azure_vision_endpoint,
            azure_vision_api_version=azure_vision_api_version,
            azure_vision_monthly_limit=azure_vision_monthly_limit,
            google_vision_monthly_limit=google_vision_monthly_limit,
            notification_provider=notification_provider,
            pushover_user_key=pushover_user_key,
            pushover_app_key=pushover_app_key,
            reuse_browser=reuse_browser,
            browser_max_cycles=browser_max_cycles,
            browser_max_age_seconds=browser_max_age_seconds,
        )

    @classmethod
    def load_from_db(cls, conn: sqlite3.Connection, bootstrap: Optional[BootstrapSettings] = None) -> "RuntimeSettings":
        settings_dict: Dict[str, str] = {}
        try:
            cur = conn.cursor()
            cur.execute("SELECT key, value FROM settings")
            for row in cur.fetchall():
                settings_dict[row[0]] = row[1]
        except sqlite3.Error:
            pass
        return cls.from_dict(settings_dict, bootstrap=bootstrap)
