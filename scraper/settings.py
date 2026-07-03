import os
import sqlite3
import sys
from typing import Dict, Any

class RuntimeSettings:
    def __init__(self, settings_dict: Dict[str, str]):
        self.settings_dict = settings_dict

        # Check scraper.scraper and scraper.config for monkeypatched/default constants
        _scr = sys.modules.get("scraper.scraper")
        _cfg = sys.modules.get("scraper.config")
        
        class ConfigFallback:
            def __getattr__(self, name):
                if _scr and hasattr(_scr, name):
                    return getattr(_scr, name)
                if _cfg and hasattr(_cfg, name):
                    return getattr(_cfg, name)
                return getattr(_scr, name) if _scr else getattr(_cfg, name) if _cfg else None
        
        scr = ConfigFallback()

        # smtp_server
        default_server = getattr(scr, "SMTP_SERVER", "smtp.gmail.com") if scr else "smtp.gmail.com"
        self.smtp_server = self._get_str("smtp_server", "SMTP_SERVER", default_server)
        
        # smtp_port
        default_port = getattr(scr, "SMTP_PORT", 587) if scr else 587
        self.smtp_port = self._get_int("smtp_port", "SMTP_PORT", default_port)
        if self.smtp_port <= 0:
            self.smtp_port = 587
            
        # smtp_user
        default_user = getattr(scr, "SMTP_USER", "") if scr else ""
        self.smtp_user = self._get_str("smtp_user", "SMTP_USER", default_user)
        
        # alert_recipient
        default_recipient_val = getattr(scr, "ALERT_RECIPIENT", "") if scr else ""
        if not default_recipient_val:
            default_recipient_val = os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")).strip("'\"")
        self.alert_recipient = self._get_str("alert_recipient", "ALERT_RECIPIENT", default_recipient_val)
        
        # min_interval_seconds
        # Legacy fallback CYCLE_MIN_SECONDS
        cycle_min = os.getenv("CYCLE_MIN_SECONDS", "240")
        default_min_str = os.getenv("MIN_INTERVAL_SECONDS", cycle_min)
        try:
            default_min_val = int(default_min_str.strip("'\""))
        except ValueError:
            default_min_val = getattr(scr, "MIN_INTERVAL_SECONDS", 240) if scr else 240
            
        self.min_interval_seconds = self._get_int("min_interval_seconds", "MIN_INTERVAL_SECONDS", default_min_val)
        if self.min_interval_seconds < 10:  # Prevent too low values
            self.min_interval_seconds = 240
            
        # max_interval_seconds
        # Legacy fallback CYCLE_MAX_SECONDS
        cycle_max = os.getenv("CYCLE_MAX_SECONDS", "600")
        default_max_str = os.getenv("MAX_INTERVAL_SECONDS", cycle_max)
        try:
            default_max_val = int(default_max_str.strip("'\""))
        except ValueError:
            default_max_val = getattr(scr, "MAX_INTERVAL_SECONDS", 600) if scr else 600

        self.max_interval_seconds = self._get_int("max_interval_seconds", "MAX_INTERVAL_SECONDS", default_max_val)
        if self.max_interval_seconds < self.min_interval_seconds:
            self.max_interval_seconds = max(self.min_interval_seconds, 600)
            
        # max_new_posts_per_cycle
        default_max_posts = getattr(scr, "MAX_NEW_POSTS_PER_CYCLE", 5) if scr else 5
        self.max_new_posts_per_cycle = self._get_int("max_new_posts_per_cycle", "MAX_NEW_POSTS_PER_CYCLE", default_max_posts)
        if self.max_new_posts_per_cycle <= 0:
            self.max_new_posts_per_cycle = 5
            
        # vision_max_images_per_post
        default_max_images = getattr(scr, "VISION_MAX_IMAGES_PER_POST", 2) if scr else 2
        self.vision_max_images_per_post = self._get_int("vision_max_images_per_post", "VISION_MAX_IMAGES_PER_POST", default_max_images)
        if self.vision_max_images_per_post < 0:
            self.vision_max_images_per_post = 2
            
        # unmatched_recheck_hours
        default_recheck_hours = getattr(scr, "UNMATCHED_RECHECK_HOURS", 48) if scr else 48
        self.unmatched_recheck_hours = self._get_int("unmatched_recheck_hours", "UNMATCHED_RECHECK_HOURS", default_recheck_hours)
        if self.unmatched_recheck_hours < 0:
            self.unmatched_recheck_hours = 48
            
        # vision_on_text_miss
        default_vision_on_text_miss = getattr(scr, "VISION_ON_TEXT_MISS", True) if scr else True
        self.vision_on_text_miss = self._get_bool("vision_on_text_miss", "VISION_ON_TEXT_MISS", default_vision_on_text_miss)
        
        # google_vision_enabled
        default_google_vision_enabled = getattr(scr, "GOOGLE_VISION_ENABLED", True) if scr else True
        self.google_vision_enabled = self._get_bool("google_vision_enabled", "GOOGLE_VISION_ENABLED", default_google_vision_enabled)

        # azure_vision_enabled
        default_azure_vision_enabled = getattr(scr, "AZURE_VISION_ENABLED", True) if scr else True
        self.azure_vision_enabled = self._get_bool("azure_vision_enabled", "AZURE_VISION_ENABLED", default_azure_vision_enabled)
        
        # azure_vision_endpoint
        self.azure_vision_endpoint = self._get_str("azure_vision_endpoint", "AZURE_VISION_ENDPOINT", "")
        
        # azure_vision_api_version — 2023-10-01 is the current GA version (2023-07-01-preview was retired 2025-03-31)
        self.azure_vision_api_version = self._get_str("azure_vision_api_version", "AZURE_VISION_API_VERSION", "2023-10-01")
        
        # azure_vision_monthly_limit
        default_azure_limit = getattr(scr, "AZURE_VISION_MONTHLY_LIMIT", 5000) if scr else 5000
        self.azure_vision_monthly_limit = self._get_int("azure_vision_monthly_limit", "AZURE_VISION_MONTHLY_LIMIT", default_azure_limit)
        if self.azure_vision_monthly_limit < 0:
            self.azure_vision_monthly_limit = 5000
            
        # google_vision_monthly_limit
        default_google_limit = getattr(scr, "GOOGLE_VISION_MONTHLY_LIMIT", 1000) if scr else 1000
        self.google_vision_monthly_limit = self._get_int("google_vision_monthly_limit", "GOOGLE_VISION_MONTHLY_LIMIT", default_google_limit)
        if self.google_vision_monthly_limit < 0:
            self.google_vision_monthly_limit = 1000

        # Notifications settings
        self.notification_provider = self._get_str("notification_provider", "NOTIFICATION_PROVIDER", "none").strip().lower()
        self.pushover_user_key = self._get_str("pushover_user_key", "PUSHOVER_USER_KEY", "")
        self.pushover_app_key = self._get_str("pushover_app_key", "PUSHOVER_APP_KEY", "")

    def _get_str(self, db_key: str, env_key: str, default: str) -> str:
        if db_key in self.settings_dict:
            return self.settings_dict[db_key].strip()
        val = os.getenv(env_key)
        if val is not None:
            return val.strip("'\"").strip()
        return default

    def _get_int(self, db_key: str, env_key: str, default: int) -> int:
        if db_key in self.settings_dict:
            try:
                return int(self.settings_dict[db_key])
            except (ValueError, TypeError):
                pass
        val = os.getenv(env_key)
        if val is not None:
            try:
                return int(val.strip("'\""))
            except (ValueError, TypeError):
                pass
        return default

    def _get_bool(self, db_key: str, env_key: str, default: bool) -> bool:
        if db_key in self.settings_dict:
            val = self.settings_dict[db_key].strip().lower()
            return val not in ("0", "false", "no", "off")
        val = os.getenv(env_key)
        if val is not None:
            val = val.strip("'\"").strip().lower()
            return val not in ("0", "false", "no", "off")
        return default

    @classmethod
    def load_from_db(cls, conn: sqlite3.Connection) -> "RuntimeSettings":
        settings_dict = {}
        try:
            cur = conn.cursor()
            cur.execute("SELECT key, value FROM settings")
            for row in cur.fetchall():
                settings_dict[row[0]] = row[1]
        except sqlite3.Error:
            pass
        return cls(settings_dict)
