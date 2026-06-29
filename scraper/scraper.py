# scraper/scraper.py

import os
import time
import random
import json
import sqlite3
import datetime as dt
import re
import subprocess
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
import base64
import hashlib


from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
)
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import undetected_chromedriver as uc
from scraper.settings import RuntimeSettings

# --------------------------------------------------------------------
# Config from environment
# --------------------------------------------------------------------

# Load .env file if it exists locally
env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())


# Support both TARGET_URL (single) and TARGET_URLS (comma-separated) for backward compatibility
TARGET_URL = os.getenv("TARGET_URL")
TARGET_URLS_STR = os.getenv("TARGET_URLS", "")
if TARGET_URLS_STR:
    # Parse comma-separated URLs
    TARGET_URLS = [url.strip() for url in TARGET_URLS_STR.split(",") if url.strip()]
elif TARGET_URL:
    # Backward compatibility: single TARGET_URL
    TARGET_URLS = [TARGET_URL]
else:
    TARGET_URLS = []

# Persistent Chrome profile directory
CHROME_PROFILE_PATH = os.getenv(
    "CHROME_PROFILE_PATH", os.getenv("FIREFOX_PROFILE_PATH", "/app/chrome-profile")
).strip("'\"")

from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version


# Initialize Honeybadger
honeybadger_key = os.getenv("HONEYBADGER_API_KEY")
if honeybadger_key:
    from honeybadger import honeybadger
    honeybadger.configure(api_key=honeybadger_key.strip("'\""))


KEYWORDS = [
    k.strip().lower()
    for k in os.getenv("KEYWORDS", "").split(",")
    if k.strip()
]

DB_PATH = os.getenv("DB_PATH", "data/posts.db").strip("'\"")


def _default_cookies_json_path() -> str:
    parent_dir = os.path.dirname(os.path.abspath(CHROME_PROFILE_PATH)) if CHROME_PROFILE_PATH else "."
    return os.path.join(parent_dir, "cookies.json")


COOKIES_JSON_PATH = os.getenv("COOKIES_JSON_PATH", "").strip("'\"")
if not COOKIES_JSON_PATH:
    COOKIES_JSON_PATH = _default_cookies_json_path()

LOGIN_DEBUG_DIR = os.getenv("LOGIN_DEBUG_DIR", "").strip("'\"")
if not LOGIN_DEBUG_DIR:
    LOGIN_DEBUG_DIR = "/data/debug/login" if os.getenv("FLY_APP_NAME") else "data/debug/login"


def _warn_relative_paths_on_fly() -> None:
    if not os.getenv("FLY_APP_NAME"):
        return
    for name, path in (
        ("DB_PATH", DB_PATH),
        ("CHROME_PROFILE_PATH", CHROME_PROFILE_PATH),
        ("COOKIES_JSON_PATH", COOKIES_JSON_PATH),
        ("LOGIN_DEBUG_DIR", LOGIN_DEBUG_DIR),
    ):
        if path and not os.path.isabs(path):
            print(
                f"[config] WARNING: {name}={path!r} is relative on Fly; "
                "data may not persist across restarts. "
                "Run: fly secrets set DB_PATH=/data/posts.db "
                "CHROME_PROFILE_PATH=/data/chrome-profile "
                "COOKIES_JSON_PATH=/data/cookies.json",
                flush=True,
            )


_warn_relative_paths_on_fly()

if os.getenv("FLY_APP_NAME") and not os.path.isabs(DB_PATH):
    print(
        f"[db] WARNING: DB_PATH={DB_PATH!r} is relative on Fly; "
        "keywords/groups will reset on restart. "
        "Run: fly secrets set DB_PATH=/data/posts.db",
        flush=True,
    )

# Support both old and new env variable names for intervals
MIN_INTERVAL_SECONDS = int(
    os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240"))
)
MAX_INTERVAL_SECONDS = int(
    os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600"))
)

# HEADLESS: 1 => headless, 0 => visible in VNC
HEADLESS = (
    os.getenv("HEADLESS", "0") == "1"
    or os.getenv("FIREFOX_HEADLESS", "0") == "1"
)

# How many *new* posts to click per cycle at most
MAX_NEW_POSTS_PER_CYCLE = int(os.getenv("MAX_NEW_POSTS_PER_CYCLE", "5"))

# Facebook credentials for auto re-login when session expires
FB_EMAIL = os.getenv("FB_EMAIL", "").strip("'\"")
FB_PASSWORD = os.getenv("FB_PASSWORD", "").strip("'\"")

# We can see story.php URLs plus /posts/, /permalink/, and /share/[a-z]/ patterns
POST_ID_RE = re.compile(r"(?:/posts/|/permalink/|/share/[a-z]/|story_fbid=)([a-zA-Z0-9_-]+)")


# --------------------------------------------------------------------
# Logging helper
# --------------------------------------------------------------------

LOG_BUFFER = []
LAST_RUN = None
SESSION_STATUS = "OK"

def log(msg: str) -> None:
    now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M")
    formatted = f"[{now}] {msg}"
    print(formatted, flush=True)
    
    # Truncate for the in-memory web log buffer to keep payload and rendering fast
    truncated = msg
    if len(truncated) > 300:
        truncated = truncated[:300] + "..."
        
    formatted_web = f"[{now}] {truncated}"
    LOG_BUFFER.append(formatted_web)
    if len(LOG_BUFFER) > 100:
        LOG_BUFFER.pop(0)



# --------------------------------------------------------------------
# DB setup
# --------------------------------------------------------------------

def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    configure_sqlite_connection(conn)
    cur = conn.cursor()

    # Base schema (includes signature column for lightweight de-dupe)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   TEXT NOT NULL,
            author       TEXT,
            body         TEXT,
            url          TEXT,
            image_urls   TEXT,
            fb_post_id   TEXT,
            fb_post_time TEXT,
            signature    TEXT,
            group_url    TEXT,
            matched_keyword TEXT,
            alert_sent   INTEGER DEFAULT 0
        )
        """
    )
    conn.commit()

    # Groups schema
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()

    # Keywords schema (global support)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS keywords (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            word TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()

    # Migration check: if old keywords table has group_id, migrate it to the new global unique structure
    try:
        cur.execute("PRAGMA table_info(keywords)")
        columns = [row[1] for row in cur.fetchall()]
        if "group_id" in columns:
            log("[db] Migrating keywords table structure to drop group_id (global keywords)...")
            # 1. Fetch all distinct words and their oldest created_at
            cur.execute("SELECT DISTINCT word, MIN(created_at) FROM keywords GROUP BY word")
            existing_keywords = cur.fetchall()
            
            # 2. Drop the old table
            cur.execute("DROP TABLE keywords")
            
            # 3. Create the new global table
            cur.execute(
                """
                CREATE TABLE keywords (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    word TEXT UNIQUE NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            
            # 4. Re-insert unique keywords
            for word, created_at in existing_keywords:
                cur.execute(
                    "INSERT OR IGNORE INTO keywords (word, created_at) VALUES (?, ?)",
                    (word.strip().lower(), created_at)
                )
            conn.commit()
            log("[db] Successfully migrated keywords table to global schema")
    except sqlite3.Error as migration_err:
        log(f"[db] Failed during keywords table migration: {migration_err}")

    # Settings schema
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )
    conn.commit()

    # Seed default groups from TARGET_URLS if groups table is empty
    try:
        cur.execute("SELECT COUNT(*) FROM groups")
        if cur.fetchone()[0] == 0 and TARGET_URLS:
            log("[db] Seeding initial groups from TARGET_URLS environment variable...")
            now_str = dt.datetime.now(dt.UTC).isoformat()
            for url in TARGET_URLS:
                # Clean and convert www.facebook.com to m.facebook.com for headless scraping
                clean_url = url.replace("www.facebook.com", "m.facebook.com").strip()
                name = clean_url
                match = re.search(r"groups/([^/?]+)", clean_url)
                if match:
                    name = f"FB Group {match.group(1)}"
                else:
                    name = f"FB Group {clean_url[-15:]}"

                try:
                    cur.execute(
                        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
                        (name, clean_url, now_str)
                    )
                    log(f"[db] Seeded initial group: '{name}' ({clean_url})")
                except sqlite3.Error as seed_err:
                    log(f"[db] Error seeding group '{clean_url}': {seed_err}")
            conn.commit()
    except sqlite3.Error as migration_err:
        log(f"[db] Failed during group table seeding: {migration_err}")

    # Migration: add group_url column if it doesn't exist (for existing databases)
    try:
        cur.execute("ALTER TABLE posts ADD COLUMN group_url TEXT")
        conn.commit()
        log("[db] Added group_url column to existing database")
    except sqlite3.OperationalError:
        pass

    # Migration: add matched_keyword column if it doesn't exist
    try:
        cur.execute("ALTER TABLE posts ADD COLUMN matched_keyword TEXT")
        conn.commit()
        log("[db] Added matched_keyword column to existing database")
    except sqlite3.OperationalError:
        pass

    # Migration: add alert_sent column if it doesn't exist
    try:
        cur.execute("ALTER TABLE posts ADD COLUMN alert_sent INTEGER DEFAULT 0")
        conn.commit()
        log("[db] Added alert_sent column to existing database")
    except sqlite3.OperationalError:
        pass

    # Migration: add screenshot column if it doesn't exist
    try:
        cur.execute("ALTER TABLE posts ADD COLUMN screenshot TEXT")
        conn.commit()
        log("[db] Added screenshot column to existing database")
    except sqlite3.OperationalError:
        pass

    # Migration: add link_valid column if it doesn't exist
    try:
        cur.execute("ALTER TABLE posts ADD COLUMN link_valid INTEGER")
        conn.commit()
        log("[db] Added link_valid column to existing database")
    except sqlite3.OperationalError:
        pass

    # Ensure there is a UNIQUE index on url (avoid dup rows by URL)
    try:
        cur.execute("DROP INDEX IF EXISTS idx_posts_url")
        conn.commit()
    except sqlite3.Error:
        pass

    # Create composite unique index on (url, group_url) to allow same URL in different groups
    try:
        cur.execute("CREATE UNIQUE INDEX idx_posts_url_group ON posts(url, group_url)")
        conn.commit()
    except sqlite3.Error:
        pass

    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_posts_matched_keyword ON posts(matched_keyword)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_posts_matched_created ON posts(matched_keyword, created_at DESC)"
    )
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_posts_matched_only_created
        ON posts(created_at DESC) WHERE matched_keyword IS NOT NULL
        """
    )
    conn.commit()

    # Migration: update existing signatures in posts table to remove time_text (convert from 3-part to 2-part format)
    try:
        cur.execute("SELECT id, signature FROM posts WHERE signature IS NOT NULL")
        rows = cur.fetchall()
        updates = []
        for pid, sig in rows:
            parts = sig.split("|", 2)
            if len(parts) == 3:
                # old signature format: author|time_text|body
                new_sig = f"{parts[0]}|{parts[2]}"
                updates.append((new_sig, pid))
        if updates:
            cur.executemany("UPDATE posts SET signature = ? WHERE id = ?", updates)
            conn.commit()
            log(f"[db] Migrated {len(updates)} post signatures to new time-agnostic format")
    except sqlite3.Error as e:
        log(f"[db] Failed to migrate post signatures: {e}")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS vision_image_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            processed_at TEXT NOT NULL,
            image_url_hash TEXT NOT NULL,
            image_url TEXT,
            cache_hit INTEGER DEFAULT 0
        )
        """
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_vision_events_processed_at ON vision_image_events(processed_at)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_vision_events_url_hash ON vision_image_events(image_url_hash)"
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS vision_image_cache (
            image_url_hash TEXT PRIMARY KEY,
            image_url TEXT,
            matched_keyword TEXT,
            match_rationale TEXT,
            image_b64 TEXT,
            processed_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signature TEXT NOT NULL,
            fb_post_id TEXT,
            group_url TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            UNIQUE(signature, group_url)
        )
        """
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_seen_posts_fb_post_id ON seen_posts(fb_post_id, group_url)"
    )
    conn.commit()

    # Seed default keywords from KEYWORDS env if keywords table is empty (legacy bootstrap)
    try:
        cur.execute("SELECT COUNT(*) FROM keywords")
        if cur.fetchone()[0] == 0 and KEYWORDS:
            log("[db] Seeding initial keywords from KEYWORDS environment variable (legacy bootstrap)...")
            now_str = dt.datetime.now(dt.UTC).isoformat()
            for word in KEYWORDS:
                cur.execute(
                    "INSERT OR IGNORE INTO keywords (word, created_at) VALUES (?, ?)",
                    (word.strip().lower(), now_str)
                )
            conn.commit()
    except sqlite3.Error as err:
        log(f"[db] Failed during keywords table seeding: {err}")

    # Seed default settings
    try:
        seed_default_settings(conn)
    except Exception as err:
        log(f"[db] Failed seeding default settings: {err}")

    return conn


def seed_default_settings(conn):
    cur = conn.cursor()
    # We want to pull from environment variables first to preserve backward compatibility during first boot.
    defaults = {
        "smtp_server": os.getenv("SMTP_SERVER", "smtp.gmail.com"),
        "smtp_port": os.getenv("SMTP_PORT", "587"),
        "smtp_user": os.getenv("SMTP_USER", ""),
        "alert_recipient": os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")),
        "min_interval_seconds": os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240")),
        "max_interval_seconds": os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600")),
        "max_new_posts_per_cycle": os.getenv("MAX_NEW_POSTS_PER_CYCLE", "5"),
        "vision_max_images_per_post": os.getenv("VISION_MAX_IMAGES_PER_POST", "2"),
        "unmatched_recheck_hours": os.getenv("UNMATCHED_RECHECK_HOURS", "48"),
        "vision_on_text_miss": os.getenv("VISION_ON_TEXT_MISS", "1"),
        "google_vision_enabled": os.getenv("GOOGLE_VISION_ENABLED", "1"),
        "azure_vision_endpoint": os.getenv("AZURE_VISION_ENDPOINT", ""),
        "azure_vision_api_version": os.getenv("AZURE_VISION_API_VERSION", "2023-07-01-preview"),
        "azure_vision_monthly_limit": os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"),
        "google_vision_monthly_limit": os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000")
    }
    for key, val in defaults.items():
        if val is not None:
            val_str = str(val).strip("'\"").strip()
            cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, val_str))
    conn.commit()




def get_setting(conn, key: str, default: str = "") -> str:
    cur = conn.cursor()
    try:
        cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cur.fetchone()
        return row[0] if row else default
    except sqlite3.Error:
        return default

def set_setting(conn, key: str, value: str):
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, value)
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error saving setting {key}: {e}")


PARSED_POSTS_TOTAL_KEY = "parsed_posts_total"


def increment_parsed_posts_total(conn, count: int = 1) -> None:
    if count <= 0:
        return
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (PARSED_POSTS_TOTAL_KEY, "0"),
        )
        cur.execute(
            """
            UPDATE settings
            SET value = CAST(value AS INTEGER) + ?
            WHERE key = ?
            """,
            (count, PARSED_POSTS_TOTAL_KEY),
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error incrementing {PARSED_POSTS_TOTAL_KEY}: {e}")


def get_parse_stats(conn) -> dict:
    cur = conn.cursor()
    total_raw = get_setting(conn, PARSED_POSTS_TOTAL_KEY, "")
    if not total_raw:
        cur.execute("SELECT COUNT(*) FROM posts")
        total = cur.fetchone()[0]
        set_setting(conn, PARSED_POSTS_TOTAL_KEY, str(total))
    else:
        try:
            total = int(total_raw)
        except ValueError:
            cur.execute("SELECT COUNT(*) FROM posts")
            total = cur.fetchone()[0]
            set_setting(conn, PARSED_POSTS_TOTAL_KEY, str(total))

    now = dt.datetime.now(dt.UTC)
    cutoffs = {
        "last_24h": (now - dt.timedelta(hours=24)).isoformat(),
        "last_12h": (now - dt.timedelta(hours=12)).isoformat(),
        "last_1h": (now - dt.timedelta(hours=1)).isoformat(),
    }

    try:
        cur.execute(
            """
            SELECT
                SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS last_24h,
                SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS last_12h,
                SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS last_1h
            FROM posts
            """,
            (cutoffs["last_24h"], cutoffs["last_12h"], cutoffs["last_1h"]),
        )
        row = cur.fetchone()
        return {
            "total": total,
            "last_24h": int(row[0] or 0),
            "last_12h": int(row[1] or 0),
            "last_1h": int(row[2] or 0),
        }
    except sqlite3.Error as e:
        log(f"[db] Error fetching parse stats: {e}")
        return {
            "total": total,
            "last_24h": 0,
            "last_12h": 0,
            "last_1h": 0,
        }


IMAGES_PROCESSED_TOTAL_KEY = "images_processed_total"

VISION_USAGE_KEYS = {
    "azure": ("azure_vision_usage_month", "azure_vision_usage_count"),
    "google": ("google_vision_usage_month", "google_vision_usage_count"),
}

AZURE_VISION_MONTHLY_LIMIT = int(os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"))
GOOGLE_VISION_MONTHLY_LIMIT = int(os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000"))
GOOGLE_VISION_ENABLED = os.getenv("GOOGLE_VISION_ENABLED", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)
VISION_MAX_IMAGES_PER_POST = int(os.getenv("VISION_MAX_IMAGES_PER_POST", "2"))
UNMATCHED_RECHECK_HOURS = int(os.getenv("UNMATCHED_RECHECK_HOURS", "48"))
VISION_ON_TEXT_MISS = os.getenv("VISION_ON_TEXT_MISS", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)


def _unmatched_seen_cutoff_iso(unmatched_recheck_hours: int = 48) -> str | None:
    """Return ISO cutoff for active seen_posts suppression, or None to disable seen_posts dedupe."""
    if unmatched_recheck_hours <= 0:
        return None
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(hours=unmatched_recheck_hours)
    return cutoff.isoformat()


def _current_vision_month() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m")


def get_vision_usage(conn, provider: str) -> int:
    month_key, count_key = VISION_USAGE_KEYS[provider]
    current_month = _current_vision_month()
    stored_month = get_setting(conn, month_key, "")
    if stored_month != current_month:
        return 0
    try:
        return int(get_setting(conn, count_key, "0") or "0")
    except ValueError:
        return 0


def increment_vision_usage(conn, provider: str, count: int = 1) -> None:
    if count <= 0:
        return
    month_key, count_key = VISION_USAGE_KEYS[provider]
    current_month = _current_vision_month()
    stored_month = get_setting(conn, month_key, "")
    if stored_month != current_month:
        set_setting(conn, month_key, current_month)
        set_setting(conn, count_key, "0")
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (count_key, "0"),
        )
        cur.execute(
            """
            UPDATE settings
            SET value = CAST(value AS INTEGER) + ?
            WHERE key = ?
            """,
            (count, count_key),
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error incrementing {count_key}: {e}")


def get_vision_usage_stats(conn) -> dict:
    current_month = _current_vision_month()
    return {
        "azure": {
            "count": get_vision_usage(conn, "azure"),
            "limit": AZURE_VISION_MONTHLY_LIMIT,
            "month": current_month,
        },
        "google": {
            "count": get_vision_usage(conn, "google"),
            "limit": GOOGLE_VISION_MONTHLY_LIMIT,
            "month": current_month,
        },
    }


def increment_images_processed_total(conn, count: int = 1) -> None:
    if count <= 0:
        return
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (IMAGES_PROCESSED_TOTAL_KEY, "0"),
        )
        cur.execute(
            """
            UPDATE settings
            SET value = CAST(value AS INTEGER) + ?
            WHERE key = ?
            """,
            (count, IMAGES_PROCESSED_TOTAL_KEY),
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error incrementing {IMAGES_PROCESSED_TOTAL_KEY}: {e}")


def record_vision_image_event(
    conn,
    image_url_hash: str,
    image_url: str,
    cache_hit: bool = False,
) -> None:
    now = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO vision_image_events (processed_at, image_url_hash, image_url, cache_hit)
            VALUES (?, ?, ?, ?)
            """,
            (now, image_url_hash, image_url, 1 if cache_hit else 0),
        )
        conn.commit()
        increment_images_processed_total(conn)
    except sqlite3.Error as e:
        log(f"[db] Error recording vision image event: {e}")


def get_image_stats(conn) -> dict:
    cur = conn.cursor()
    total_raw = get_setting(conn, IMAGES_PROCESSED_TOTAL_KEY, "")
    if not total_raw:
        cur.execute("SELECT COUNT(*) FROM vision_image_events")
        total = cur.fetchone()[0]
        set_setting(conn, IMAGES_PROCESSED_TOTAL_KEY, str(total))
    else:
        try:
            total = int(total_raw)
        except ValueError:
            cur.execute("SELECT COUNT(*) FROM vision_image_events")
            total = cur.fetchone()[0]
            set_setting(conn, IMAGES_PROCESSED_TOTAL_KEY, str(total))

    now = dt.datetime.now(dt.UTC)
    cutoffs = {
        "last_24h": (now - dt.timedelta(hours=24)).isoformat(),
        "last_12h": (now - dt.timedelta(hours=12)).isoformat(),
        "last_1h": (now - dt.timedelta(hours=1)).isoformat(),
    }

    try:
        cur.execute(
            """
            SELECT
                SUM(CASE WHEN processed_at >= ? THEN 1 ELSE 0 END) AS last_24h,
                SUM(CASE WHEN processed_at >= ? THEN 1 ELSE 0 END) AS last_12h,
                SUM(CASE WHEN processed_at >= ? THEN 1 ELSE 0 END) AS last_1h
            FROM vision_image_events
            """,
            (cutoffs["last_24h"], cutoffs["last_12h"], cutoffs["last_1h"]),
        )
        row = cur.fetchone()
        return {
            "total": total,
            "last_24h": int(row[0] or 0),
            "last_12h": int(row[1] or 0),
            "last_1h": int(row[2] or 0),
        }
    except sqlite3.Error as e:
        log(f"[db] Error fetching image stats: {e}")
        return {
            "total": total,
            "last_24h": 0,
            "last_12h": 0,
            "last_1h": 0,
        }


def hash_image_url(url: str) -> str:
    if not url:
        return ""
    try:
        from urllib.parse import urlparse
        stable = urlparse(url).path.rstrip("/")
    except Exception:
        stable = url.split("?", 1)[0]
    return hashlib.md5(stable.encode("utf-8", errors="ignore")).hexdigest()


def get_vision_image_cache(conn, image_url_hash: str) -> dict | None:
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT matched_keyword, match_rationale, image_b64
            FROM vision_image_cache
            WHERE image_url_hash = ?
            """,
            (image_url_hash,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "matched_keyword": row[0],
            "match_rationale": row[1],
            "image_b64": row[2],
        }
    except sqlite3.Error as e:
        log(f"[db] Error reading vision image cache: {e}")
        return None


def upsert_vision_image_cache(
    conn,
    image_url_hash: str,
    image_url: str,
    matched_keyword: str | None,
    match_rationale: str | None,
    image_b64: str | None,
) -> None:
    now = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT OR REPLACE INTO vision_image_cache
            (image_url_hash, image_url, matched_keyword, match_rationale, image_b64, processed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (image_url_hash, image_url, matched_keyword, match_rationale, image_b64, now),
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error upserting vision image cache: {e}")


def all_images_cached_with_no_match(conn, image_urls: list[str]) -> bool:
    """True when every image URL was analyzed before and none matched a keyword."""
    if not image_urls:
        return False
    max_images = min(len(image_urls), VISION_MAX_IMAGES_PER_POST)
    for img_url in image_urls[:max_images]:
        cached = get_vision_image_cache(conn, hash_image_url(img_url))
        if not cached or cached.get("matched_keyword"):
            return False
    return True


def record_seen_post(
    conn,
    signature: str,
    group_url: str,
    fb_post_id: str | None = None,
) -> None:
    if not signature or not group_url:
        return
    now = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(signature, group_url) DO UPDATE SET
                seen_at = excluded.seen_at,
                fb_post_id = COALESCE(excluded.fb_post_id, seen_posts.fb_post_id)
            """,
            (signature, fb_post_id, group_url, now),
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error recording seen post: {e}")


def _azure_vision_configured(azure_vision_endpoint: str = "") -> bool:
    endpoint = azure_vision_endpoint or os.environ.get("AZURE_VISION_ENDPOINT", "")
    return bool(
        endpoint.strip()
        and os.environ.get("AZURE_VISION_API_KEY", "").strip()
    )


def _google_vision_configured(google_vision_enabled: bool = True) -> bool:
    if not google_vision_enabled:
        return False
    return bool(
        os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON")
        or os.environ.get("GOOGLE_VISION_API_KEY")
    )


def _get_google_vision_client():
    from google.cloud import vision
    from google.api_core.client_options import ClientOptions

    creds_json = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    if creds_json and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        temp_creds_path = "/tmp/google_creds.json"
        with open(temp_creds_path, "w", encoding="utf-8") as f:
            f.write(creds_json)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = temp_creds_path
        log(f"[vision] Wrote temporary Google credentials file to {temp_creds_path}")

    api_key = os.environ.get("GOOGLE_VISION_API_KEY")
    if api_key:
        client_options = ClientOptions(api_key=api_key)
        return vision.ImageAnnotatorClient(client_options=client_options)
    return vision.ImageAnnotatorClient()


def _parse_azure_vision_response(data: dict) -> tuple[list[str], list[str]]:
    labels: list[str] = []
    objects: list[str] = []
    tags_result = data.get("tagsResult") or {}
    for tag in tags_result.get("values") or []:
        name = tag.get("name")
        if name:
            labels.append(name)
    objects_result = data.get("objectsResult") or {}
    for obj in objects_result.get("values") or []:
        for tag in obj.get("tags") or []:
            name = tag.get("name")
            if name:
                objects.append(name)
    return labels, objects


def _match_from_labels_and_objects(
    labels: list[str],
    objects: list[str],
    keywords: list[str],
    provider_name: str,
) -> tuple[str | None, str | None]:
    found_kw = find_matching_keyword_in_labels(labels, keywords)
    if found_kw:
        tag_str = ", ".join(labels)
        return found_kw, (
            f"{provider_name} matched keyword '{found_kw}' from detected tags: {tag_str}"
        )
    found_kw = find_matching_keyword_in_labels(objects, keywords)
    if found_kw:
        all_tags = list(dict.fromkeys(labels + objects))
        tag_str = ", ".join(all_tags)
        return found_kw, (
            f"{provider_name} matched keyword '{found_kw}' from detected tags: {tag_str}"
        )
    return None, None


def _analyze_image_bytes_with_azure(
    image_bytes: bytes,
    keywords: list[str],
    conn,
    settings=None,
) -> tuple[str | None, str | None, int]:
    import requests

    endpoint = (settings.azure_vision_endpoint if settings else "").strip().rstrip("/")
    if not endpoint:
        endpoint = os.environ.get("AZURE_VISION_ENDPOINT", "").strip().rstrip("/")
    api_version = (settings.azure_vision_api_version if settings else "").strip()
    if not api_version:
        api_version = os.environ.get("AZURE_VISION_API_VERSION", "2024-02-01").strip()
    primary_key = os.environ.get("AZURE_VISION_API_KEY", "").strip()
    secondary_key = os.environ.get("AZURE_VISION_API_KEY_SECONDARY", "").strip()

    url = (
        f"{endpoint}/computervision/imageanalysis:analyze"
        f"?api-version={api_version}&features=tags,objects"
    )
    keys_to_try = [k for k in (primary_key, secondary_key) if k]

    last_error = None
    for key_idx, api_key in enumerate(keys_to_try):
        try:
            resp = requests.post(
                url,
                headers={
                    "Ocp-Apim-Subscription-Key": api_key,
                    "Content-Type": "application/octet-stream",
                },
                data=image_bytes,
                timeout=30,
            )
            if resp.status_code in (401, 403, 429) and key_idx + 1 < len(keys_to_try):
                log(f"[vision] Azure returned {resp.status_code}, retrying with secondary key...")
                continue
            if resp.status_code != 200:
                last_error = f"status {resp.status_code}: {resp.text[:200]}"
                log(f"[vision] Azure analyze failed ({last_error})")
                return None, None, 0

            labels, objects = _parse_azure_vision_response(resp.json())
            log(f"[vision] Azure detected labels: {labels}")
            log(f"[vision] Azure detected objects: {objects}")
            increment_vision_usage(conn, "azure", 1)
            matched_kw, rationale = _match_from_labels_and_objects(
                labels, objects, keywords, "Azure Vision"
            )
            return matched_kw, rationale, 1
        except Exception as e:
            last_error = str(e)
            if key_idx + 1 < len(keys_to_try):
                log(f"[vision] Azure error ({e}), retrying with secondary key...")
                continue
            log(f"[vision] Azure analyze error: {e}")

    if last_error:
        log(f"[vision] Azure analyze failed: {last_error}")
    return None, None, 0


def _analyze_image_bytes_with_google(
    image_bytes: bytes,
    keywords: list[str],
    conn,
    client,
) -> tuple[str | None, str | None, int]:
    from google.cloud import vision

    api_calls = 0
    labels: list[str] = []
    objects: list[str] = []

    if get_vision_usage(conn, "google") >= GOOGLE_VISION_MONTHLY_LIMIT:
        return None, None, api_calls

    image = vision.Image(content=image_bytes)

    log("[vision] Calling Google label detection...")
    label_response = client.label_detection(image=image, max_results=20)
    api_calls += 1
    increment_vision_usage(conn, "google", 1)
    labels = [
        label.description
        for label in label_response.label_annotations
        if label.description
    ]
    log(f"[vision] Google detected labels: {labels}")

    matched_kw, rationale = _match_from_labels_and_objects(
        labels, [], keywords, "Google Vision"
    )
    if matched_kw:
        return matched_kw, rationale, api_calls

    if get_vision_usage(conn, "google") >= GOOGLE_VISION_MONTHLY_LIMIT:
        return None, None, api_calls

    log("[vision] Calling Google object localization...")
    object_response = client.object_localization(image=image, max_results=20)
    api_calls += 1
    increment_vision_usage(conn, "google", 1)
    objects = [
        obj.name
        for obj in object_response.localized_object_annotations
        if obj.name
    ]
    log(f"[vision] Google detected objects: {objects}")

    matched_kw, rationale = _match_from_labels_and_objects(
        labels, objects, keywords, "Google Vision"
    )
    return matched_kw, rationale, api_calls


# --------------------------------------------------------------------
# Alerting and Keyword Matching Helpers
# --------------------------------------------------------------------

SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip("'\"")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip("'\"")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip("'\"")
ALERT_RECIPIENT = os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")).strip("'\"")

def send_alert(
    conn,
    alert_type: str,
    message: str,
    subject_prefix: str = "",
    screenshot_base64: str = None,
    post_url: str = None,
    author: str = None,
    keyword: str = None,
    body_snippet: str = None,
    post_text: str = None,
    match_rationale: str = None,
    images_base64: list[str] = None,
):
    """
    Dispatch an email alert using SMTP parameters from database or environment.
    """
    log(f"🔔 [ALERT] [{alert_type.upper()}] {message}")
    
    # Load settings from DB with env fallback
    smtp_server = get_setting(conn, "smtp_server", SMTP_SERVER)
    try:
        smtp_port = int(get_setting(conn, "smtp_port", str(SMTP_PORT)))
    except ValueError:
        smtp_port = SMTP_PORT
    smtp_user = get_setting(conn, "smtp_user", SMTP_USER)
    smtp_password = get_setting(conn, "smtp_password", SMTP_PASSWORD)
    alert_recipient = get_setting(conn, "alert_recipient", ALERT_RECIPIENT)

    if not smtp_user or not smtp_password:
        log("[alert] SMTP credentials (user/password) not configured, skipping email dispatch.")
        return
        
    try:
        # Build a descriptive subject line
        if keyword and author:
            subject = f"\U0001f514 [{subject_prefix or 'FB Watcher'}] Match: \"{keyword}\" \u2014 by {author}"
        elif subject_prefix:
            subject = f"[FB Watcher] ALERT: {alert_type.upper()} in {subject_prefix}"
        else:
            subject = f"[FB Watcher] ALERT: {alert_type.upper()}"

        msg = MIMEMultipart("related")
        msg['Subject'] = subject
        msg['From'] = smtp_user
        msg['To'] = alert_recipient

        # Build the HTML body — action-first design
        open_btn_html = ""
        if post_url:
            open_btn_html = f"""
            <div style="text-align:center; margin: 24px 0;">
              <a href="{post_url}" style="
                display: inline-block;
                background-color: #1877f2;
                color: #ffffff;
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
                font-size: 16px;
                font-weight: 700;
                text-decoration: none;
                padding: 14px 32px;
                border-radius: 8px;
                letter-spacing: 0.02em;
              ">&#128279; Open Post in Facebook</a>
            </div>"""

        import html as html_module

        meta_parts = []
        if author:  meta_parts.append(f"<b>&#128100; {html_module.escape(author)}</b>")
        if keyword: meta_parts.append(f"Keyword: <b style='color:#7c3aed'>{html_module.escape(keyword)}</b>")

        display_post_text = post_text if post_text is not None else body_snippet
        if display_post_text and display_post_text.strip():
            post_text_html = f"""
            <p style="font-size:13px;color:#888;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.06em;">Post text</p>
            <blockquote style="
              border-left: 4px solid #7c3aed;
              margin: 0 0 20px;
              padding: 10px 16px;
              background: #f5f0ff;
              border-radius: 0 6px 6px 0;
              font-size: 15px;
              color: #333;
            ">{html_module.escape(display_post_text.strip())}</blockquote>"""
        else:
            post_text_html = """
            <p style="font-size:13px;color:#888;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.06em;">Post text</p>
            <blockquote style="
              border-left: 4px solid #ccc;
              margin: 0 0 20px;
              padding: 10px 16px;
              background: #f8f8f8;
              border-radius: 0 6px 6px 0;
              font-size: 15px;
              color: #888;
              font-style: italic;
            ">(No text on this post)</blockquote>"""

        match_html = ""
        if match_rationale:
            match_html = f"""
            <p style="font-size:13px;color:#888;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.06em;">Why it matched</p>
            <div style="
              border-left: 4px solid #059669;
              margin: 0 0 20px;
              padding: 10px 16px;
              background: #ecfdf5;
              border-radius: 0 6px 6px 0;
              font-size: 14px;
              color: #065f46;
            ">{html_module.escape(match_rationale)}</div>"""
        elif body_snippet is None and not display_post_text:
            match_html = f"<p style='color:#444;font-size:15px;'>{html_module.escape(message)}</p>"

        inline_images = [img for img in (images_base64 or []) if img]
        if not inline_images and screenshot_base64:
            inline_images = [screenshot_base64]

        screenshot_html = ""
        if inline_images:
            img_tags = []
            for i, _ in enumerate(inline_images):
                label = f"Photo {i + 1}" if len(inline_images) > 1 else "Post photo"
                img_tags.append(
                    f'<img src="cid:post_image_{i}" alt="{label}" '
                    f'style="max-width:100%;border-radius:8px;border:1px solid #e0e0e0;display:block;margin-bottom:12px;"/>'
                )
            screenshot_html = f"""
            <p style="font-size:13px;color:#888;margin-top:8px;margin-bottom:8px;">
              Post photo{"s" if len(inline_images) > 1 else ""} ({len(inline_images)}):
            </p>
            {"".join(img_tags)}"""

        html_body = f"""
        <!DOCTYPE html>
        <html>
        <body style="margin:0;padding:24px;background:#f0f2f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;">
          <div style="max-width:600px;margin:0 auto;background:#fff;border-radius:12px;padding:32px;box-shadow:0 2px 8px rgba(0,0,0,0.08);">
            <div style="font-size:13px;color:#888;margin-bottom:4px;text-transform:uppercase;letter-spacing:0.08em;">FB Watcher &#128064; Keyword Match</div>
            <h1 style="margin:0 0 8px;font-size:22px;color:#1a1a1a;">{subject_prefix or 'Match Found'}</h1>
            <p style="margin:0 0 16px;color:#555;font-size:14px;">{' &nbsp;&bull;&nbsp; '.join(meta_parts)}</p>
            <hr style="border:none;border-top:1px solid #eee;margin:0 0 20px;"/>
            {open_btn_html}
            {post_text_html}
            {match_html}
            {screenshot_html}
            <hr style="border:none;border-top:1px solid #eee;margin:24px 0 16px;"/>
            <p style="font-size:12px;color:#aaa;text-align:center;">FB Watcher &mdash; Automated Keyword Monitoring</p>
          </div>
        </body>
        </html>"""

        msg_alternative = MIMEMultipart("alternative")
        msg.attach(msg_alternative)
        msg_alternative.attach(MIMEText(message, "plain"))
        msg_alternative.attach(MIMEText(html_body, "html"))

        # Attach inline images
        for i, img_b64 in enumerate(inline_images):
            try:
                image_data = base64.b64decode(img_b64)
                filename = f"post_image_{i + 1}.jpg"
                msg_image = MIMEImage(image_data, name=filename)
                msg_image.add_header("Content-ID", f"<post_image_{i}>")
                msg_image.add_header("Content-Disposition", "inline", filename=filename)
                msg.attach(msg_image)
            except Exception as img_err:
                log(f"[alert] Failed to attach image #{i + 1}: {img_err}")

        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, [alert_recipient], msg.as_string())
        log(f"[alert] Email dispatched successfully to {alert_recipient}")
    except Exception as e:
        log(f"[alert] Failed to send email alert: {e}")


def load_db_keywords(conn, group_id: int = None) -> list[str]:
    cur = conn.cursor()
    try:
        cur.execute("SELECT DISTINCT word FROM keywords")
        return [row[0].strip().lower() for row in cur.fetchall() if row[0]]
    except sqlite3.Error as e:
        log(f"[db] Error loading global keywords: {e}")
        return []

def find_matching_keyword(text: str, keywords: list[str]) -> str | None:
    """Return the first keyword that matches the text, or None if no match."""
    if not keywords:
        return None
    lower = (text or "").lower()
    for kw in keywords:
        if kw in lower:
            return kw
    return None


def find_matching_keyword_in_labels(labels: list[str], keywords: list[str]) -> str | None:
    if not labels or not keywords:
        return None
    for label in labels:
        label_lower = label.lower()
        for kw in keywords:
            kw_lower = kw.lower().strip()
            if not kw_lower:
                continue
            if kw_lower in label_lower:
                return kw
    return None


def download_images_base64(image_urls: list[str], max_images: int = 5) -> list[str]:
    """Download up to max_images post photos and return them as base64 strings."""
    import requests

    images_b64: list[str] = []
    for idx, img_url in enumerate(image_urls[:max_images]):
        try:
            log(f"[images] Downloading image #{idx + 1}: {img_url[:80]}...")
            resp = requests.get(img_url, timeout=10)
            if resp.status_code == 200 and resp.content:
                images_b64.append(base64.b64encode(resp.content).decode("utf-8"))
            else:
                log(f"[images] Failed to download image (status {resp.status_code})")
        except Exception as img_err:
            log(f"[images] Error downloading image #{idx + 1}: {img_err}")
    return images_b64


def analyze_post_images_with_vision(
    conn,
    image_urls: list[str],
    keywords: list[str],
    settings=None,
) -> tuple[str | None, list[str], str | None]:
    """
    Downloads and analyzes up to 5 images. Uses Azure Vision when configured and
    under the monthly quota; falls back to Google Cloud Vision when Google has
    quota remaining. Skips fresh image analysis when both quotas are exhausted.
    Returns (matched_keyword, all_downloaded_images_b64, match_rationale) when a
    keyword matched, or (None, all_downloaded_images_b64, None) when no match.
    """
    if not keywords or not image_urls:
        return None, [], None

    if settings is None:
        settings = RuntimeSettings.load_from_db(conn)

    azure_ok = _azure_vision_configured(settings.azure_vision_endpoint)
    google_ok = _google_vision_configured(settings.google_vision_enabled)
    if not azure_ok and not google_ok:
        log("[vision] No vision provider configured. Skipping image analysis.")
        return None, [], None

    google_client = None
    if google_ok:
        try:
            google_client = _get_google_vision_client()
        except Exception as e:
            log(f"[vision] Failed to initialize Google Vision client: {e}")
            if not azure_ok:
                return None, [], None

    import requests

    max_images = min(len(image_urls), settings.vision_max_images_per_post)
    all_images_b64: list[str] = []
    matched_kw = None
    match_rationale = None
    fresh_count = 0
    cache_hit_count = 0
    azure_quota_logged = False
    google_quota_logged = False
    google_disabled_logged = False
    both_exhausted_logged = False

    for idx, img_url in enumerate(image_urls[:max_images]):
        url_hash = hash_image_url(img_url)
        cached = get_vision_image_cache(conn, url_hash)
        if cached:
            cache_hit_count += 1
            log(f"[vision] SKIP: image already processed (hash={url_hash[:8]}...)")
            record_vision_image_event(conn, url_hash, img_url, cache_hit=True)
            if cached["image_b64"]:
                all_images_b64.append(cached["image_b64"])
            if not matched_kw and cached["matched_keyword"]:
                matched_kw = cached["matched_keyword"]
                match_rationale = cached["match_rationale"]
            if matched_kw:
                break
            continue

        azure_has_quota = (
            azure_ok and get_vision_usage(conn, "azure") < settings.azure_vision_monthly_limit
        )
        google_has_quota = (
            google_ok
            and google_client is not None
            and get_vision_usage(conn, "google") < settings.google_vision_monthly_limit
        )

        if not azure_has_quota and not google_has_quota:
            if not both_exhausted_logged:
                if not settings.google_vision_enabled and azure_ok:
                    log(
                        "[vision] Azure monthly quota exhausted; "
                        "skipping image analysis (Google Vision disabled)"
                    )
                else:
                    log(
                        "[vision] Azure and Google monthly quotas exhausted, "
                        "skipping image analysis"
                    )
                both_exhausted_logged = True
            continue

        try:
            fresh_count += 1
            log(f"[vision] Processing image #{idx+1} (fresh): {img_url[:80]}...")
            resp = requests.get(img_url, timeout=10)
            if resp.status_code != 200:
                log(f"[vision] Failed to download image (status {resp.status_code})")
                continue

            image_bytes = resp.content
            img_b64 = base64.b64encode(image_bytes).decode("utf-8")
            all_images_b64.append(img_b64)

            image_matched_kw = None
            image_match_rationale = None

            used_azure = False
            azure_succeeded = False
            if azure_has_quota:
                log("[vision] Using Azure for image analysis...")
                found_kw, rationale, api_calls = _analyze_image_bytes_with_azure(
                    image_bytes, keywords, conn, settings=settings
                )
                used_azure = True
                azure_succeeded = api_calls > 0
                if found_kw:
                    image_matched_kw = found_kw
                    image_match_rationale = rationale
                    matched_kw = found_kw
                    match_rationale = rationale
            elif azure_ok and not azure_quota_logged:
                log(
                    f"[vision] Azure monthly quota reached "
                    f"({settings.azure_vision_monthly_limit}), using Google fallback..."
                )
                azure_quota_logged = True

            if not image_matched_kw and not azure_succeeded:
                if google_client and google_has_quota:
                    if not used_azure:
                        log("[vision] Using Google for image analysis...")
                    found_kw, rationale, _ = _analyze_image_bytes_with_google(
                        image_bytes, keywords, conn, google_client
                    )
                    if found_kw:
                        image_matched_kw = found_kw
                        image_match_rationale = rationale
                        matched_kw = found_kw
                        match_rationale = rationale
                elif google_ok and not google_quota_logged:
                    log(
                        f"[vision] Google monthly quota reached "
                        f"({settings.google_vision_monthly_limit})"
                    )
                    google_quota_logged = True
                elif not google_ok and used_azure and not google_disabled_logged:
                    log("[vision] Skipping Google fallback (Google Vision disabled or not configured)")
                    google_disabled_logged = True

            record_vision_image_event(conn, url_hash, img_url, cache_hit=False)
            upsert_vision_image_cache(
                conn,
                url_hash,
                img_url,
                image_matched_kw,
                image_match_rationale,
                img_b64,
            )

            if matched_kw:
                break

        except Exception as img_err:
            log(f"[vision] Error analyzing image #{idx+1}: {img_err}")
            continue

    if fresh_count or cache_hit_count:
        log(f"[vision] Cycle summary: {fresh_count} fresh, {cache_hit_count} cache hits")

    return matched_kw, all_images_b64, match_rationale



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



def extract_post_id(url: str | None):
    if not url:
        return None
    m = POST_ID_RE.search(url)
    return m.group(1) if m else None


from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

def canonicalize_url(url: str | None) -> str | None:
    """
    Canonicalize Facebook URLs to strip mutable/tracking parameters.
    - Normalizes hostname to 'www.facebook.com' for consistent DB de-duplication.
    - Keeps only 'story_fbid', 'id', 'fbid' (sorted) for story.php URLs.
    - Strips all query parameters for permalinks, share URLs, posts, etc.
    """
    if not url:
        return None
    url = url.split("#", 1)[0].strip()
    try:
        parsed = urlparse(url)
        netloc = parsed.netloc.lower()
        if "facebook.com" in netloc:
            parsed = parsed._replace(netloc="www.facebook.com")

        if "story.php" in parsed.path:
            query_params = parse_qsl(parsed.query)
            keep_params = []
            for k, v in query_params:
                if k in ("story_fbid", "id", "fbid"):
                    keep_params.append((k, v))
            new_query = urlencode(sorted(keep_params))
            parsed = parsed._replace(query=new_query)
        else:
            parsed = parsed._replace(query="")
        return urlunparse(parsed)
    except Exception as e:
        log(f"[url] Failed to canonicalize URL '{url}': {e}")
        return url



def normalize_for_signature(text: str | None) -> str:
    if not text:
        return ""
    # Collapse whitespace and lowercase
    return " ".join(text.lower().split())


def normalize_image_url_for_signature(url: str) -> str:
    """Strip query params so expiring CDN tokens don't change the signature."""
    if not url:
        return ""
    try:
        return urlparse(url).path.rstrip("/")
    except Exception:
        return url.split("?", 1)[0]


def make_post_signature(author: str, time_text: str, body: str, image_urls: list[str] = None, fb_post_id: str = None) -> str:
    """
    A stable-ish identity for a feed card, ignoring dynamic/relative time updates.
    The time_text parameter is kept for signature compatibility but ignored.
    For image-only posts, uses a hash of the first image URL path to avoid collisions.
    """
    a = normalize_for_signature(author)
    b = normalize_for_signature(body)[:160]  # first ~160 chars is enough
    if fb_post_id:
        return f"{fb_post_id}|{a}|{b}"
    if not b and image_urls:
        import hashlib
        stable_url = normalize_image_url_for_signature(image_urls[0])
        img_sig = hashlib.md5(stable_url.encode("utf-8", errors="ignore")).hexdigest()[:16]
        return f"{a}|image_only|{img_sig}"
    return f"{a}|{b}"


def expand_signature_aliases(signature: str) -> set[str]:
    """Return signature plus dedupe aliases (e.g. fb_post_id|author|body -> author|body)."""
    if not signature:
        return set()
    aliases = {signature}
    parts = signature.split("|", 2)
    if len(parts) == 3 and parts[1] != "image_only":
        aliases.add(f"{parts[1]}|{parts[2]}")
    return aliases


def install_copy_link_hook(driver):
    """
    Monkey-patch navigator.clipboard.writeText so that we can
    capture 'Copy link' permalinks into window.__lastCopiedLink.
    Safe to call multiple times; it no-ops after the first.
    """
    script = """
    (function () {
      if (window.__fbCopyHookInstalled) {
        return;
      }
      window.__fbCopyHookInstalled = true;
      window.__lastCopiedLink = null;
      if (!navigator.clipboard || !navigator.clipboard.writeText) {
        return;
      }
      const origWriteText = navigator.clipboard.writeText.bind(navigator.clipboard);
      navigator.clipboard.writeText = function (text) {
        try {
          window.__lastCopiedLink = text;
        } catch (e) {}
        try {
          return origWriteText(text);
        } catch (e) {
          // ignore errors from the original, we only care about our capture
          return Promise.resolve();
        }
      };
    })();
    """
    try:
        driver.execute_script(script)
        log("[hook] Installed navigator.clipboard.writeText hook")
    except Exception as e:
        log(f"[hook] Failed to install clipboard hook: {e}")


def get_permalink_via_copy_link(driver, author: str, timeout: int = 10):
    """
    Fallback path: use the 'More options for {author}' menu + 'Copy link'
    and read the permalink from our clipboard hook

    Returns (canonical_url, fb_post_id) or (None, None) on failure.
    """
    # aria-label usually like: "More options for Destinee Wise's post"
    xpath_menu = (
        f"//div[@aria-label=\"More options for {author}'s post\"]"
        " | "
        f"//div[starts-with(@aria-label, 'More options for ')"
        f" and contains(@aria-label, \"{author}\")]"
    )

    try:
        menu_btn = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.XPATH, xpath_menu))
        )
    except Exception:
        log(f"[nav] Could not find 'More options' button for author={author}")
        return None, None

    # Scroll into view and click the menu
    try:
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'});", menu_btn
        )
    except Exception:
        pass

    try:
        driver.execute_script("arguments[0].click();", menu_btn)
    except Exception:
        try:
            menu_btn.click()
        except Exception as e:
            log(f"[nav] Failed to click 'More options' for {author}: {e}")
            return None, None

    # Now wait for the 'Copy link' button
    try:
        copy_btn = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable(
                (By.XPATH, "//span[normalize-space()='Copy link']/ancestor::div[@role='button']")
            )
        )
    except Exception:
        log(f"[nav] 'Copy link' not found in menu for author={author}")
        return None, None

    try:
        driver.execute_script("arguments[0].click();", copy_btn)
    except Exception:
        try:
            copy_btn.click()
        except Exception as e:
            log(f"[nav] Failed to click 'Copy link' for {author}: {e}")
            return None, None

    # Give FB a moment to call navigator.clipboard.writeText(...)
    time.sleep(1)

    try:
        link = driver.execute_script("return window.__lastCopiedLink || null;")
    except Exception as e:
        log(f"[nav] Failed to read __lastCopiedLink: {e}")
        return None, None

    if not link:
        log("[nav] Clipboard hook did not capture a link")
        return None, None

    canon = canonicalize_url(link)
    fb_post_id = extract_post_id(link)
    log(f"[nav] Copy-link result: raw='{link}', canonical='{canon}', fb_post_id={fb_post_id}")
    return canon, fb_post_id


# --------------------------------------------------------------------
# Selenium driver bootstrap
# --------------------------------------------------------------------

def cleanup_chrome_profile_locks():
    """
    Remove stale lock files/symlinks from the Chrome user data directory.
    Stale locks (e.g. SingletonLock) from a previous crash/deployment can
    prevent Chrome from launching, resulting in connection errors.
    """
    if not CHROME_PROFILE_PATH:
        return
        
    profile_dir = os.path.abspath(CHROME_PROFILE_PATH)
    if not os.path.isdir(profile_dir):
        return
        
    log(f"[driver] Checking for stale lock files in Chrome profile: {profile_dir}")
    # Standard Chrome/Chromium lock files in the user data directory
    lock_files = ["SingletonLock", "SingletonSocket", "SingletonCookie", "lock"]
    
    for lock_name in lock_files:
        lock_path = os.path.join(profile_dir, lock_name)
        # Check using os.path.lexists because SingletonLock is a symlink and os.path.exists can return False if it's broken
        if os.path.lexists(lock_path):
            try:
                log(f"[driver] Removing stale Chrome lock file: {lock_path}")
                if os.path.islink(lock_path) or os.path.isfile(lock_path):
                    os.unlink(lock_path)
                elif os.path.isdir(lock_path):
                    import shutil
                    shutil.rmtree(lock_path)
            except Exception as e:
                log(f"[driver] Warning: Could not remove Chrome lock file {lock_name}: {e}")

def ensure_driver(current_driver, max_attempts: int = 5, delay_seconds: int = 4):
    """
    Return a live Selenium WebDriver using undetected-chromedriver Chrome.

    - Reuses an existing driver if it's still alive.
    - If not, creates a local Chrome driver with our persistent profile.
    - Retries launch up to `max_attempts` times.
    """
    # Reuse existing driver if it's alive
    if current_driver is not None:
        try:
            _ = current_driver.current_url
            return current_driver
        except Exception:
            try:
                current_driver.quit()
            except Exception:
                pass
            current_driver = None

    # Clean up stale locks before attempting to start Chrome
    cleanup_chrome_profile_locks()

    chrome_version = get_chrome_major_version()
    if chrome_version:
        log(f"[driver] Auto-detected Chrome major version: {chrome_version}")
    else:
        log("[driver] Could not auto-detect Chrome version; letting undetected-chromedriver self-detect.")

    last_exc = None
    for attempt in range(1, max_attempts + 1):
        try:
            options = uc.ChromeOptions()
            
            # Enable headless mode if configured
            if HEADLESS:
                options.headless = True
                options.add_argument("--headless=new")
                
            # Map persistent profile
            if CHROME_PROFILE_PATH:
                options.user_data_dir = os.path.abspath(CHROME_PROFILE_PATH)

            # Disable typical automation flags / bypass detection
            options.add_argument('--no-sandbox')
            options.add_argument('--disable-dev-shm-usage')
            options.add_argument('--disable-gpu')
            options.add_argument('--window-size=1280,720')
            
            # Low-memory Chrome options
            options.add_argument('--disable-extensions')
            options.add_argument('--disable-background-networking')
            options.add_argument('--disable-background-timer-throttling')
            options.add_argument('--disable-renderer-backgrounding')
            options.add_argument('--disable-sync')
            options.add_argument('--mute-audio')
            
            # Avoid Chrome automation flags
            options.add_argument('--disable-blink-features=AutomationControlled')

            # Force the mobile UA
            options.add_argument(f"--user-agent={MOBILE_USER_AGENT}")

            # Disable notifications and credentials popups
            options.add_experimental_option('prefs', {
                'profile.default_content_setting_values.notifications': 2,
                'profile.password_manager_enabled': False,
                'credentials_enable_service': False
            })

            log(
                f"[driver] Launching local Chrome using undetected-chromedriver, "
                f"headless={HEADLESS}, profile={CHROME_PROFILE_PATH}, "
                f"attempt {attempt}/{max_attempts}"
            )
            driver = uc.Chrome(
                options=options,
                user_data_dir=os.path.abspath(CHROME_PROFILE_PATH) if CHROME_PROFILE_PATH else None,
                headless=HEADLESS,
                use_subprocess=True,
                version_main=chrome_version
            )
            # Confirm effective UA from within the browser
            try:
                ua = driver.execute_script("return navigator.userAgent;")
                log(f"[driver] navigator.userAgent = {ua}")
            except Exception as e:
                log(f"[driver] Could not read navigator.userAgent: {e}")

            log(f"[driver] Connected, session id={driver.session_id}")

            inject_cookies_from_file(driver)

            return driver
        except Exception as e:
            last_exc = e
            log(
                f"[driver] Failed to launch Chrome "
                f"(attempt {attempt}/{max_attempts}): {e}"
            )
            time.sleep(delay_seconds)

    raise RuntimeError(
        f"Could not launch Chrome after {max_attempts} attempts: {last_exc}"
    )


# --------------------------------------------------------------------
# DOM helpers for the m.facebook.com group feed
# --------------------------------------------------------------------

UI_NOISE_TOKENS = [
    # NOTE: deliberately *no* bare "like" or "share" here,
    # to avoid hitting real sentences like "feel like" in post text.
    "write a comment",
    "comment as",
    "view previous comments",
    "view more comments",
    "previous comments",
    "comments",
    "top contributor",
    "rising contributor",
    "new contributor",
    "get the best experience on the app",
    "loading",
    "join group",
    "suggested for you",
    "your group suggestions",
    "friends are members",
    "posts a day",
]


def clean_time(text: str | None) -> str:
    """
    Strip FB's invisible / icon glyphs and normalize the time text.
    Examples:
      '‎‎13h‎󰞋󱙫' -> '13h ago'
      'Yesterday at 4:30 PM' -> 'Yesterday at 4:30 PM'
    """
    if not text:
        return ""
    # keep only basic printable ASCII (space through ~)
    cleaned = re.sub(r"[^\x20-\x7E]", "", text)
    cleaned = cleaned.strip()

    # Optional: add 'ago' for relative times like '13h', '2d', '45m'
    if re.fullmatch(r"\d+[hdmw]", cleaned):
        return cleaned + " ago"
    return cleaned


def clean_body(text: str | None) -> str:
    """
    Remove FB zero-width / icon glyphs and normalize whitespace.
    """
    if not text:
        return ""
    # Drop non-printable / non-ASCII (kills emojis + FB icons)
    cleaned = re.sub(r"[^\x09\x0A\x0D\x20-\x7E]", "", text)
    # Collapse all whitespace (including newlines) to single spaces
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def load_existing_fb_post_ids(conn, group_url: str, unmatched_recheck_hours: int = 48) -> set[str]:
    """Load fb_post_ids already stored or recently seen for this group."""
    cur = conn.cursor()
    ids: set[str] = set()
    try:
        cur.execute(
            "SELECT fb_post_id FROM posts WHERE fb_post_id IS NOT NULL AND group_url = ?",
            (group_url,),
        )
        ids.update(row[0] for row in cur.fetchall() if row[0])
    except sqlite3.OperationalError as e:
        log(f"[scrape] Could not load fb_post_ids from posts: {e}")
    cutoff = _unmatched_seen_cutoff_iso(unmatched_recheck_hours)
    if cutoff is not None:
        try:
            cur.execute(
                """
                SELECT fb_post_id FROM seen_posts
                WHERE fb_post_id IS NOT NULL AND group_url = ? AND seen_at >= ?
                """,
                (group_url, cutoff),
            )
            ids.update(row[0] for row in cur.fetchall() if row[0])
        except sqlite3.OperationalError as e:
            log(f"[scrape] Could not load fb_post_ids from seen_posts: {e}")
    log(f"[scrape] Loaded {len(ids)} existing fb_post_ids from DB for group {group_url}")
    return ids


def load_existing_signatures(conn, group_url: str, unmatched_recheck_hours: int = 48) -> set[str]:
    """
    Load signatures from posts and recent seen_posts for a group so we don't re-process cards.
    Unmatched seen_posts older than UNMATCHED_RECHECK_HOURS are excluded so keywords can be re-evaluated.
    """
    cur = conn.cursor()
    sigs: set[str] = set()
    try:
        cur.execute(
            "SELECT signature FROM posts WHERE signature IS NOT NULL AND group_url = ?",
            (group_url,),
        )
        sigs.update(row[0] for row in cur.fetchall() if row[0])
    except sqlite3.OperationalError as e:
        if "no such column" not in str(e).lower():
            raise
        try:
            cur.execute("SELECT signature FROM posts WHERE signature IS NOT NULL")
            sigs.update(row[0] for row in cur.fetchall() if row[0])
        except sqlite3.OperationalError:
            log("[scrape] WARNING: posts.signature column missing; existing-signature de-dupe disabled")
    cutoff = _unmatched_seen_cutoff_iso(unmatched_recheck_hours)
    if cutoff is not None:
        try:
            cur.execute(
                """
                SELECT signature FROM seen_posts
                WHERE signature IS NOT NULL AND group_url = ? AND seen_at >= ?
                """,
                (group_url, cutoff),
            )
            sigs.update(row[0] for row in cur.fetchall() if row[0])
        except sqlite3.OperationalError as e:
            log(f"[scrape] Could not load signatures from seen_posts: {e}")
    expanded = set()
    for sig in sigs:
        expanded.update(expand_signature_aliases(sig))
    sigs = expanded
    log(f"[scrape] Loaded {len(sigs)} existing signatures from DB for group {group_url}")
    return sigs


def load_expired_seen_signatures(conn, group_url: str, unmatched_recheck_hours: int = 48) -> set[str]:
    """Load unmatched seen_posts signatures that are past TTL and eligible for recheck."""
    cutoff = _unmatched_seen_cutoff_iso(unmatched_recheck_hours)
    if cutoff is None:
        return set()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT signature FROM seen_posts
            WHERE signature IS NOT NULL AND group_url = ? AND seen_at < ?
            """,
            (group_url, cutoff),
        )
        expired = {row[0] for row in cur.fetchall() if row[0]}
    except sqlite3.OperationalError as e:
        log(f"[scrape] Could not load expired seen signatures: {e}")
        return set()

    if not expired:
        return set()

    matched_identities: set[str] = set()
    try:
        cur.execute(
            """
            SELECT signature, fb_post_id FROM posts
            WHERE matched_keyword IS NOT NULL AND group_url = ?
            """,
            (group_url,),
        )
        for sig, fb_post_id in cur.fetchall():
            if sig:
                matched_identities.update(expand_signature_aliases(sig))
            if fb_post_id:
                matched_identities.add(fb_post_id)
    except sqlite3.OperationalError as e:
        log(f"[scrape] Could not load matched post identities: {e}")

    eligible = set()
    for sig in expired:
        if sig in matched_identities:
            continue
        aliases = expand_signature_aliases(sig)
        if aliases & matched_identities:
            continue
        eligible.add(sig)
    return eligible


def collect_post_containers(driver):
    """
    Find the top-level "cards" that correspond to posts in the group feed.

    We require:
      - data-tracking-duration-id
      - a post-profile-image avatar (data-testid starts with 'post-profile-image')
      - an author span.f2.a
      - at least one time span.f5

    NOTE: We deliberately do *not* require an ancestor with role='main'
    because the m.facebook.com DOM you shared does not have that wrapper.
    """
    log("[scrape] Collecting post containers from feed (no scrolling)...")
    try:
        containers = driver.find_elements(
            By.XPATH,
            "//div[@data-tracking-duration-id and "
            ".//div[starts-with(@data-testid, 'post-profile-image')] and "
            ".//span[contains(@class,'f2') and contains(@class,'a')] and "
            ".//span[contains(@class,'f5')]]"
        )
    except Exception as e:
        log(f"[scrape] Error while finding post containers: {e}")
        containers = []

    log(f"[scrape] Found {len(containers)} candidate post containers on feed page")
    return containers




def extract_post_from_container(container):
    """
    Given a single post container (one card in the feed), extract:

      - author
      - fb_post_time (cleaned, e.g. '13h ago')
      - body (cleaned)
      - body_el (WebElement for the body text)
      - image_urls (list[str])

    Returns None on failure.
    """
    # --- Author -----------------------------------------------------
    try:
        author_span = container.find_element(By.CSS_SELECTOR, "span.f2.a")
        author = (author_span.text or "").strip()
    except NoSuchElementException:
        return None

    if not author:
        return None

    # --- Time text: prefer aria-label on the time div (more reliable on m.facebook.com)
    # The time container has aria-label like ", 1 hour ago, Private group" or
    # "Rising contributor, , 1 hour ago, Private group"
    fb_post_time_raw = ""
    try:
        time_divs = container.find_elements(
            By.XPATH,
            ".//div[@aria-label and ("
            "contains(@aria-label,' ago') or "
            "contains(@aria-label,' hour') or "
            "contains(@aria-label,' minute') or "
            "contains(@aria-label,' day') or "
            "contains(@aria-label,' week') or "
            "contains(translate(@aria-label,'YESTERDAY','yesterday'),'yesterday')"
            ")]"
        )
    except Exception:
        time_divs = []

    for div in time_divs:
        aria = (div.get_attribute("aria-label") or "").strip()
        if not aria:
            continue
        # Extract the time portion from e.g. ", 1 hour ago, Private group"
        import re as _re
        m = _re.search(
            r'(\d+\s+(?:second|minute|hour|day|week)s?\s+ago|yesterday\s+at\s+[\d:apm ]+)',
            aria, _re.IGNORECASE
        )
        if m:
            fb_post_time_raw = m.group(1)
            break

    # Fallback: scan span.f5 elements
    if not fb_post_time_raw:
        try:
            time_spans = container.find_elements(By.CSS_SELECTOR, "span.f5")
        except NoSuchElementException:
            time_spans = []

        for span in time_spans:
            txt = (span.text or "").strip()
            if not txt:
                continue
            lower = txt.lower()
            # Rough heuristic: '13h', '2d', 'Yesterday at 4:30 PM', etc.
            if any(ch in txt for ch in "hmdw") or "yesterday" in lower or " at " in lower:
                # Make sure it's not UI noise like 'friends are members'
                if not any(tok in lower for tok in UI_NOISE_TOKENS):
                    fb_post_time_raw = txt
                    break

    fb_post_time = clean_time(fb_post_time_raw)

    # --- Body text: largest non-UI native-text block ----------------
    body_raw = ""
    body_el = None
    best_len = 0

    try:
        text_blocks = container.find_elements(
            By.XPATH, ".//div[contains(@class,'native-text')]"
        )
    except NoSuchElementException:
        text_blocks = []

    for el in text_blocks:
        try:
            txt = (el.text or "").strip()
        except Exception:
            continue

        if not txt:
            continue

        lower = txt.lower()

        # Skip author name itself
        if txt == author:
            continue

        # Skip obvious UI / noise if it's short-ish
        if any(tok in lower for tok in UI_NOISE_TOKENS) and len(txt) < 60:
            continue

        # Heuristic: longest remaining block is the body
        if len(txt) > best_len:
            best_len = len(txt)
            body_raw = txt
            body_el = el

    body = clean_body(body_raw)

    # --- Images: anything large that's not clearly an avatar --------
    image_urls: list[str] = []
    try:
        img_elems = container.find_elements(By.TAG_NAME, "img")
    except NoSuchElementException:
        img_elems = []

    for img in img_elems:
        src = img.get_attribute("src") or ""
        if not src:
            continue
        lower_src = src.lower()

        # Skip emoji/icons/ui bits
        if "emoji.php" in lower_src:
            continue
        if lower_src.startswith("data:image/svg+xml"):
            continue
        if "/rsrc.php/" in lower_src:
            continue

        # Ignore tiny icons / likely avatars
        try:
            w = int(img.get_attribute("width") or "0")
            h = int(img.get_attribute("height") or "0")
        except ValueError:
            w = h = 0

        if w and h and (w < 80 or h < 80):
            continue

        if src not in image_urls:
            image_urls.append(src)

    # --- Post ID: extract from permalink/story.php anchors ---
    fb_post_id = None
    try:
        anchors = container.find_elements(By.CSS_SELECTOR, "a[href*='story.php'], a[href*='/permalink/']")
        for a in anchors:
            href = a.get_attribute("href")
            if href:
                extracted_id = extract_post_id(href)
                if extracted_id:
                    fb_post_id = extracted_id
                    break
    except Exception:
        pass

    # If there is no body text AND no images, skip the post
    if not body and not image_urls:
        return None

    return author, fb_post_time, body, body_el, image_urls, fb_post_id


def click_into_post(driver, card_element, author: str, *, timeout: int = 10):
    """
    Navigate from a feed card to its standalone story/permalink URL.

    Strategy:
      1. Prefer explicit <a> anchors with story.php or /permalink/.
      2. If none are present, fall back to the 'Copy link' menu path.

    Returns (url, fb_post_id) or (None, None) on failure.
    """
    try:
        start_url = driver.current_url
    except Exception:
        return None, None

    # --- 1) Try explicit anchors inside the card -------------------
    try:
        anchors = card_element.find_elements(
            By.CSS_SELECTOR,
            "a[href*='story.php'], a[href*='/permalink/']"
        )
    except StaleElementReferenceException:
        log("[nav] Card element went stale before we could find anchors; skipping")
        anchors = []

    if anchors:
        link_el = anchors[0]

        # Scroll into view
        try:
            driver.execute_script(
                "arguments[0].scrollIntoView({block:'center'});", link_el
            )
        except Exception:
            pass

        # Click via JS to avoid overlay issues
        try:
            driver.execute_script("arguments[0].click();", link_el)
        except StaleElementReferenceException:
            log("[nav] Link element became stale during click; skipping anchor path")
        except Exception as e:
            log(f"[nav] Error clicking story/permalink link: {e}")
        else:
            # Wait for URL to change
            try:
                WebDriverWait(driver, timeout).until(EC.url_changes(start_url))
            except Exception:
                try:
                    current = driver.current_url
                except Exception:
                    current = None
                log(
                    f"[nav] URL did not change after clicking link; "
                    f"start='{start_url}', current='{current}'"
                )
            else:
                # We navigated to the story page
                try:
                    current_raw = driver.current_url
                    current = canonicalize_url(current_raw)
                except Exception:
                    current_raw = current = None

                fb_post_id = extract_post_id(current_raw or "") if current_raw else None
                log(
                    f"[nav] URL after click: raw='{current_raw}', "
                    f"canonical='{current}', fb_post_id={fb_post_id}"
                )

                # Best-effort: go back to the feed
                try:
                    driver.back()
                    time.sleep(2)
                except Exception as e:
                    log(f"[nav] Failed to navigate back to feed after anchor click: {e}")

                return current, fb_post_id

    # --- 2) Fallback: 'Copy link' menu path ------------------------
    log("[nav] No usable story/permalink anchor inside card; trying Copy link fallback")
    return get_permalink_via_copy_link(driver, author, timeout=timeout)



# --------------------------------------------------------------------
# Save posts
# --------------------------------------------------------------------

def save_posts(conn, posts, db_keywords, group_name: str):
    """
    Save posts into SQLite, avoiding duplicates by signature, URL, and fb_post_id.
    Alerts are sent only after a successful insert for a new matched post.
    """
    if not posts:
        log("[db] No posts to save")
        return 0

    cur = conn.cursor()

    existing_url_group_pairs: set[tuple[str, str]] = set()
    cur.execute("SELECT url, group_url FROM posts WHERE url IS NOT NULL")
    for row_url, row_group in cur.fetchall():
        if row_url:
            canon = canonicalize_url(row_url) or row_url
            existing_url_group_pairs.add((canon, row_group or ""))

    cur.execute("SELECT fb_post_id FROM posts WHERE fb_post_id IS NOT NULL")
    existing_ids = {row[0] for row in cur.fetchall() if row[0]}

    existing_signatures: set[str] = set()
    cur.execute("SELECT signature FROM posts WHERE signature IS NOT NULL")
    for (row_sig,) in cur.fetchall():
        if row_sig:
            existing_signatures.update(expand_signature_aliases(row_sig))

    inserted = 0
    created_at = dt.datetime.now(dt.UTC).isoformat()

    seen_signatures_this_batch: set[str] = set()

    for post_tuple in posts:
        match_rationale = None
        alert_images_b64: list[str] = []
        if len(post_tuple) >= 12:
            (
                signature,
                fb_post_id,
                url,
                fb_post_time,
                author,
                body,
                image_urls,
                group_url,
                screenshot_b64,
                matched_keyword,
                match_rationale,
                alert_images_b64,
            ) = post_tuple[:12]
        elif len(post_tuple) == 10:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls, group_url, screenshot_b64, matched_keyword = post_tuple
        elif len(post_tuple) == 9:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls, group_url, screenshot_b64 = post_tuple
            matched_keyword = None
        elif len(post_tuple) == 8:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls, group_url = post_tuple
            screenshot_b64 = None
            matched_keyword = None
        else:
            signature, fb_post_id, url, fb_post_time, author, body, image_urls = post_tuple
            group_url = None
            screenshot_b64 = None
            matched_keyword = None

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

        image_json = json.dumps(image_urls or [])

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
                    screenshot
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    screenshot_b64,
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
                send_alert(
                    conn,
                    "keyword_match",
                    f"Keyword '{matched_keyword}' matched in post by {author} in group '{group_name}' — {canon_url}",
                    subject_prefix=group_name,
                    screenshot_base64=screenshot_b64,
                    post_url=canon_url,
                    author=author,
                    keyword=matched_keyword,
                    post_text=body,
                    match_rationale=match_rationale,
                    images_base64=alert_images_b64,
                )
                cur.execute(
                    "UPDATE posts SET alert_sent = 1 WHERE id = ?",
                    (cur.lastrowid,),
                )
                if signature and group_url:
                    record_seen_post(conn, signature, group_url, fb_post_id)

            log("[db]   INSERTED")
        except sqlite3.IntegrityError:
            log("[db]   SKIP: UNIQUE(url, group_url) constraint")
            continue
        except sqlite3.Error as e:
            log(f"[db]   SQLite error inserting row: {e}")

    conn.commit()
    log(f"[db] Commit done, {inserted} rows inserted this cycle")
    return inserted


# --------------------------------------------------------------------
# Debug helper: dump rendered DOM
# --------------------------------------------------------------------

def dump_dom_via_js(driver, path="/tmp/fb_dom_dump.html"):
    try:
        html = driver.execute_script("return document.documentElement.outerHTML;")
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        log(f"[debug] Wrote JS DOM dump to {path}")
        if path != "/tmp/fb_dom_dump.html":
            try:
                with open("/tmp/fb_dom_dump.html", "w", encoding="utf-8") as f:
                    f.write(html)
            except Exception:
                pass
    except Exception as e:
        log(f"[debug] Failed to dump DOM: {e}")


def dump_screenshot_for_debug(driver, path="/tmp/fb_last_page.png"):
    try:
        png = driver.get_screenshot_as_png()
        with open(path, "wb") as f:
            f.write(png)
        log(f"[debug] Wrote viewport screenshot to {path}")
        if path != "/tmp/fb_last_page.png":
            try:
                with open("/tmp/fb_last_page.png", "wb") as f:
                    f.write(png)
            except Exception:
                pass
    except Exception as e:
        log(f"[debug] Failed to dump screenshot: {e}")


def capture_login_debug(driver, step: str) -> tuple[str, str] | None:
    """Save timestamped screenshot + DOM under LOGIN_DEBUG_DIR for login troubleshooting."""
    try:
        os.makedirs(LOGIN_DEBUG_DIR, exist_ok=True)
        ts = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        png_path = os.path.join(LOGIN_DEBUG_DIR, f"{ts}_{step}.png")
        html_path = os.path.join(LOGIN_DEBUG_DIR, f"{ts}_{step}.html")
        dump_screenshot_for_debug(driver, png_path)
        dump_dom_via_js(driver, html_path)
        log(f"[login-debug] Saved artifacts for step '{step}': {png_path}, {html_path}")
        return png_path, html_path
    except Exception as e:
        log(f"[login-debug] Failed to capture step '{step}': {e}")
        return None


CHECKPOINT_PHRASES = [
    "verification code",
    "enter the code",
    "sent to your",
    "confirm your identity",
    "try another way",
    "security code",
    "two-factor",
    "2-factor",
    "approve this login",
]


def detect_risk_checkpoint(driver) -> str | None:
    """Return a human-readable checkpoint reason, or None if not detected."""
    try:
        url = driver.current_url.lower()
        if "checkpoint" in url:
            return f"SMS_CHECKPOINT: checkpoint URL ({driver.current_url})"
        page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        for phrase in CHECKPOINT_PHRASES:
            if phrase in page_text:
                return f"SMS_CHECKPOINT: '{phrase}' found on page"
    except Exception:
        pass
    return None


def inject_cookies_from_file(driver) -> int:
    """Load cookies from COOKIES_JSON_PATH into the current driver session."""
    if not os.path.exists(COOKIES_JSON_PATH):
        log(f"[driver] cookies.json not found at {COOKIES_JSON_PATH}")
        return 0

    log(f"[driver] Found cookies.json at {COOKIES_JSON_PATH}. Injecting cookies...")
    driver.get(FACEBOOK_MOBILE_URL)
    time.sleep(2)
    with open(COOKIES_JSON_PATH) as f:
        cookies_list = json.load(f)

    injected = 0
    for cookie in cookies_list:
        cleaned_cookie = {
            "name": cookie["name"],
            "value": cookie["value"],
            "domain": cookie.get("domain", ".facebook.com"),
            "path": cookie.get("path", "/"),
            "secure": cookie.get("secure", True),
        }
        if "expiry" in cookie:
            cleaned_cookie["expiry"] = int(cookie["expiry"])
        try:
            driver.add_cookie(cleaned_cookie)
            injected += 1
        except Exception as ce:
            log(f"[driver]   Failed to add cookie {cookie['name']}: {ce}")
    log(f"[driver] Successfully injected {injected} cookies.")
    return injected


def reinject_cookies_and_refresh(driver, target_url: str | None = None) -> bool:
    """Re-inject cookies from disk and reload the page before attempting password login."""
    if inject_cookies_from_file(driver) == 0:
        return False
    if target_url:
        driver.get(target_url)
    else:
        driver.refresh()
    time.sleep(random.uniform(3, 5))
    is_ok, reason = check_session_status(driver)
    if is_ok:
        log("[session] Session restored after cookie re-injection.")
        return True
    log(f"[session] Cookie re-injection did not restore session: {reason}")
    return False


def save_cookies_after_login(driver):
    """
    Extract current Facebook cookies from the driver and persist them to
    cookies.json so the next driver launch starts with fresh session cookies.
    """
    try:
        cookies = driver.get_cookies()
        fb_cookies = [c for c in cookies if "facebook.com" in c.get("domain", "")]
        with open(COOKIES_JSON_PATH, "w") as f:
            json.dump(fb_cookies, f, indent=2)
        log(f"[login] Saved {len(fb_cookies)} fresh cookies to {COOKIES_JSON_PATH}")
    except Exception as e:
        log(f"[login] Failed to save cookies after login: {e}")


def set_input_value_react_compat(driver, element, value):
    """
    Set the value of a text input element in a React-compatible way
    so that React's internal state tracker notices the change.
    """
    try:
        # We use the descriptor setter from HTMLInputElement prototype
        js_code = """
        var input = arguments[0];
        var val = arguments[1];
        var nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        nativeSetter.call(input, val);
        var ev1 = new Event('input', { bubbles: true });
        input.dispatchEvent(ev1);
        var ev2 = new Event('change', { bubbles: true });
        input.dispatchEvent(ev2);
        """
        driver.execute_script(js_code, element, value)
        log("[login] Programmatically set input value React-compatibly via JS")
    except Exception as e:
        log(f"[login] React-compatible JS input set failed: {e}. Falling back to standard JS set.")
        try:
            driver.execute_script("arguments[0].value = arguments[1];", element, value)
            driver.execute_script("arguments[0].dispatchEvent(new Event('input', { bubbles: true }));", element)
            driver.execute_script("arguments[0].dispatchEvent(new Event('change', { bubbles: true }));", element)
        except Exception as e2:
            log(f"[login] Standard JS input set fallback failed: {e2}")


def dismiss_continue_as_dialog(driver) -> bool:
    """
    Handle the 'Continue as [Name]' modal that Facebook shows when the
    session is partially valid but needs identity confirmation.

    This dialog appears as a role=dialog overlay on the group feed URL —
    the URL stays on the group page but a modal blocks all content.
    Clicking 'Continue' resumes the session without needing full re-login.

    Returns True if the dialog was found and Continue was clicked.
    """
    try:
        dialogs = driver.find_elements(By.CSS_SELECTOR, "[role='dialog']")
        for dialog in dialogs:
            dialog_text = (dialog.text or "").lower()
            if "continue as" not in dialog_text and "log into another account" not in dialog_text:
                continue

            log(f"[login] Found 'Continue as' dialog. Attempting to click Continue...")
            dump_screenshot_for_debug(driver, "/tmp/fb_continue_dialog.png")
            dump_dom_via_js(driver, "/tmp/fb_continue_dialog.html")

            # Try to click the primary Continue button inside the dialog
            # Check standard button elements, custom role=button wrappers, divs and links
            for sel in ["button", "[role='button']", "a", "div"]:
                try:
                    buttons = dialog.find_elements(By.CSS_SELECTOR, sel)
                    for btn in buttons:
                        btn_text = (btn.text or "").strip().lower()
                        aria_label = (btn.get_attribute("aria-label") or "").strip().lower()
                        if btn_text == "continue" or aria_label == "continue":
                            log(f"[login] Clicking dialog button: '{btn.text}' using CSS selector '{sel}' (aria-label: '{aria_label}')")
                            try:
                                btn.click()
                            except Exception as ce:
                                log(f"[login] Standard click failed on dialog button: {ce}")
                            # Always attempt JS click as well to be absolutely sure the handler is triggered
                            try:
                                driver.execute_script("arguments[0].click();", btn)
                            except Exception as je:
                                log(f"[login] JS click failed on dialog button: {je}")
                            
                            time.sleep(random.uniform(4, 6))
                            log(f"[login] Clicked Continue. Current URL: {driver.current_url}")
                            dump_screenshot_for_debug(driver, "/tmp/fb_after_continue.png")
                            dump_dom_via_js(driver, "/tmp/fb_after_continue.html")
                            return True
                except Exception as e:
                    log(f"[login] Failed clicking selector '{sel}': {e}")
                    continue

            # Fallback: XPATH search for any element whose text is exactly 'continue'
            try:
                continues = dialog.find_elements(
                    By.XPATH,
                    ".//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='continue']"
                )
                if continues:
                    log(f"[login] Clicking fallback continue element: '{continues[0].text}'")
                    try:
                        continues[0].click()
                    except Exception as ce:
                        log(f"[login] Standard click on fallback failed: {ce}")
                    try:
                        driver.execute_script("arguments[0].click();", continues[0])
                    except Exception as je:
                        log(f"[login] JS click on fallback failed: {je}")
                    
                    time.sleep(random.uniform(4, 6))
                    dump_screenshot_for_debug(driver, "/tmp/fb_after_continue.png")
                    dump_dom_via_js(driver, "/tmp/fb_after_continue.html")
                    return True
            except Exception as e:
                log(f"[login] Fallback continue XPATH failed: {e}")

    except Exception as e:
        log(f"[login] Error trying to dismiss Continue dialog: {e}")

    return False



def attempt_auto_login(driver, conn=None):
    """
    Attempt to automatically log in to Facebook when the session has expired.
    Uses FB_EMAIL and FB_PASSWORD environment variables.

    Returns True on success, False on failure.
    """
    if not FB_EMAIL or not FB_PASSWORD:
        log("[login] FB_EMAIL or FB_PASSWORD not configured. Cannot auto re-login.")
        return False

    log(f"[login] Attempting auto re-login with email: {FB_EMAIL[:3]}***")
    capture_login_debug(driver, "pre_login")
    dump_screenshot_for_debug(driver, "/tmp/fb_pre_login.png")
    dump_dom_via_js(driver, "/tmp/fb_pre_login.html")

    try:
        current_url = driver.current_url.lower()

        # Check if password field is already present on the page (e.g. from the 'Continue' dialog transition)
        pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")
        email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")

        # If there are no password inputs, navigate to the login page
        if not pass_inputs:
            log("[login] No password field on current page. Navigating to m.facebook.com/login/")
            driver.get("https://m.facebook.com/login/")
            time.sleep(random.uniform(4, 6))
            # Re-read inputs after navigation
            pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")
            email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")

        if not pass_inputs:
            log("[login] Could not find password input field even after navigation")
            dump_screenshot_for_debug(driver, "/tmp/fb_login_fail.png")
            dump_dom_via_js(driver, "/tmp/fb_login_fail.html")
            return False

        # Fill email field if it exists
        if email_inputs:
            email_field = email_inputs[0]
            try:
                email_field.click()
                time.sleep(random.uniform(0.1, 0.3))
            except Exception as ce:
                log(f"[login] Warning: could not click email field: {ce}")
            
            email_field.clear()
            time.sleep(random.uniform(0.3, 0.8))
            for char in FB_EMAIL:
                email_field.send_keys(char)
                time.sleep(random.uniform(0.05, 0.15))
            log("[login] Typed email address")

            # Programmatically inject value React-compatibly to ensure state is synchronized
            set_input_value_react_compat(driver, email_field, FB_EMAIL)

        # Fill password field
        pass_field = pass_inputs[0]
        try:
            pass_field.click()
            time.sleep(random.uniform(0.1, 0.3))
        except Exception as ce:
            log(f"[login] Warning: could not click password field: {ce}")

        pass_field.clear()
        time.sleep(random.uniform(0.3, 0.8))
        for char in FB_PASSWORD:
            pass_field.send_keys(char)
            time.sleep(random.uniform(0.05, 0.15))
        log("[login] Typed password")

        # Programmatically inject value React-compatibly to ensure state is synchronized
        set_input_value_react_compat(driver, pass_field, FB_PASSWORD)

        time.sleep(random.uniform(0.5, 1.5))
        capture_login_debug(driver, "after_credentials")

        # -----------------------------------------------------------
        # Submit the login form
        # -----------------------------------------------------------
        # Strategy: try multiple approaches in order of reliability.
        # The m.facebook.com Bloks UI does NOT use a <form> element,
        # so pressing Enter in the password field is the most reliable
        # way to submit.  Button clicks are kept as fallbacks.
        # -----------------------------------------------------------
        login_clicked = False

        # ── Primary: press Enter on the password field ──
        # This is the most reliable method for Bloks-based FB login.
        try:
            log("[login] Pressing Enter on password field to submit...")
            pass_field.send_keys(Keys.RETURN)
            login_clicked = True
            log("[login] Sent Enter key on password field")
        except Exception as enter_err:
            log(f"[login] Enter key on password field failed: {enter_err}")

        # ── Fallback A: also fire a JS Enter keypress event ──
        # Belt-and-suspenders: if the Selenium send_keys Enter didn't
        # trigger the Bloks handler, dispatch a keyboard event via JS.
        if not login_clicked:
            try:
                log("[login] Dispatching JS Enter keypress event on password field...")
                driver.execute_script(
                    "var e = new KeyboardEvent('keydown', "
                    "{key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true}); "
                    "arguments[0].dispatchEvent(e);",
                    pass_field,
                )
                login_clicked = True
                log("[login] Dispatched JS Enter keypress event")
            except Exception as js_enter_err:
                log(f"[login] JS Enter keypress dispatch failed: {js_enter_err}")

        # ── Fallback B: click the login button via CSS selectors ──
        if not login_clicked:
            button_selectors = [
                "div[role='button'][aria-label='Log in']",
                "[role='button'][aria-label='Log in']",
                "[aria-label='Log in']",
                "button[name='login']",
                "button[type='submit']",
                "input[type='submit']",
                "button[data-testid='royal_login_button']",
                "button[value='Log In']",
                "button",
                "[role='button']"
            ]
            for selector in button_selectors:
                try:
                    elements = driver.find_elements(By.CSS_SELECTOR, selector)
                    for btn in elements:
                        btn_text = (btn.text or "").strip().lower()
                        aria_label = (btn.get_attribute("aria-label") or "").strip().lower()
                        name = (btn.get_attribute("name") or "").strip().lower()
                        
                        if "log in" in btn_text or "log in" in aria_label or "login" in name or "submit" in name or "login" in btn_text:
                            log(f"[login] Clicking login button via CSS selector '{selector}' ('{btn.text}')")
                            try:
                                btn.click()
                            except Exception as ce:
                                log(f"[login] Standard click on login button failed: {ce}")
                            try:
                                driver.execute_script("arguments[0].click();", btn)
                            except Exception as je:
                                log(f"[login] JS click on login button failed: {je}")
                            login_clicked = True
                            break
                    if login_clicked:
                        break
                except Exception as click_err:
                    log(f"[login] Selector '{selector}' click failed: {click_err}")
                    continue

        # ── Fallback C: JS click on Bloks div button ──
        if not login_clicked:
            try:
                log("[login] Attempting JS button click fallback...")
                login_clicked = driver.execute_script(
                    "var btn = document.querySelector('[aria-label=\"Log in\"]') || "
                    "document.querySelector('[role=\"button\"][aria-label=\"Log in\"]') || "
                    "Array.from(document.querySelectorAll('[role=\"button\"], button, div')).find(el => { "
                    "  var txt = (el.textContent || '').toLowerCase();"
                    "  var lbl = (el.getAttribute('aria-label') || '').toLowerCase();"
                    "  return txt.includes('log in') || lbl.includes('log in');"
                    "});"
                    "if (btn) { btn.click(); return true; } return false;"
                )
                if login_clicked:
                    log("[login] Clicked button via JS fallback")
            except Exception as js_err:
                log(f"[login] JS button click fallback failed: {js_err}")

        # ── Fallback D: form.submit() (only works on non-Bloks pages) ──
        if not login_clicked:
            try:
                log("[login] Attempting JS form submit fallback...")
                submitted = driver.execute_script(
                    "var form = document.querySelector('form'); if (form) { form.submit(); return true; } return false;"
                )
                if submitted:
                    login_clicked = True
                    log("[login] Submitted form via JS fallback")
                else:
                    log("[login] No <form> element found on page (Bloks UI). Skipping form submit.")
            except Exception as e:
                log(f"[login] JS form submit fallback failed: {e}")

        if not login_clicked:
            log("[login] All submission methods failed.")
            dump_screenshot_for_debug(driver, "/tmp/fb_login_fail.png")
            dump_dom_via_js(driver, "/tmp/fb_login_fail.html")
            return False

        # Wait for navigation away from login page or checkpoint to appear
        log("[login] Waiting for login to complete (up to 45s)...")
        for i in range(45):
            time.sleep(1)
            try:
                checkpoint = detect_risk_checkpoint(driver)
                if checkpoint:
                    log(f"[login] Risk checkpoint detected during wait: {checkpoint}")
                    capture_login_debug(driver, "checkpoint_detected")
                    if conn is not None:
                        try:
                            send_alert(
                                conn,
                                "login_checkpoint",
                                f"{checkpoint}. Manual cookie sync may be required. "
                                f"Debug artifacts saved under {LOGIN_DEBUG_DIR}.",
                                subject_prefix="Login Checkpoint",
                            )
                        except Exception as e:
                            log(f"[login] Failed to send checkpoint alert: {e}")
                    return False
                new_url = driver.current_url.lower()
                if "login" not in new_url and "checkpoint" not in new_url and "recover" not in new_url:
                    is_ok_now, _ = check_session_status(driver)
                    if is_ok_now:
                        log(f"[login] Navigated away from login page to: {driver.current_url}")
                        break
            except Exception:
                pass
            if i == 44:
                log(f"[login] Login wait timed out at URL: {driver.current_url}")

        time.sleep(random.uniform(2, 4))
        capture_login_debug(driver, "post_submit")
        dump_screenshot_for_debug(driver, "/tmp/fb_post_login.png")
        dump_dom_via_js(driver, "/tmp/fb_post_login.html")

        checkpoint = detect_risk_checkpoint(driver)
        if checkpoint:
            log(f"[login] Auto re-login blocked by risk checkpoint: {checkpoint}")
            capture_login_debug(driver, "checkpoint_detected")
            if conn is not None:
                try:
                    send_alert(
                        conn,
                        "login_checkpoint",
                        f"{checkpoint}. Manual cookie sync may be required. "
                        f"Debug artifacts saved under {LOGIN_DEBUG_DIR}.",
                        subject_prefix="Login Checkpoint",
                    )
                except Exception as e:
                    log(f"[login] Failed to send checkpoint alert: {e}")
            return False

        is_ok, reason = check_session_status(driver)
        if is_ok:
            log("[login] Auto re-login SUCCEEDED!")
            # Persist the fresh cookies for future driver restarts
            save_cookies_after_login(driver)
            # Send informational alert
            if conn is not None:
                try:
                    now_str = dt.datetime.now(dt.UTC).isoformat()
                    send_alert(
                        conn,
                        "auto_relogin",
                        f"The scraper automatically re-logged in to Facebook at {now_str}. "
                        f"Scraping will resume normally.",
                        subject_prefix="Auto Re-Login"
                    )
                except Exception as e:
                    log(f"[login] Failed to send re-login notification email: {e}")
            return True
        else:
            log(f"[login] Auto re-login FAILED. Still not OK: {reason}")
            capture_login_debug(driver, "session_check_fail")
            dump_screenshot_for_debug(driver, "/tmp/fb_login_fail.png")
            dump_dom_via_js(driver, "/tmp/fb_login_fail.html")
            if conn is not None:
                try:
                    send_alert(
                        conn,
                        "login_failed",
                        f"Auto re-login failed. Reason: {reason}. "
                        f"Manual intervention may be required.",
                        subject_prefix="Login Failed"
                    )
                except Exception as e:
                    log(f"[login] Failed to send login failure email: {e}")
            return False

    except Exception as e:
        log(f"[login] Auto re-login exception: {e}")
        capture_login_debug(driver, "session_check_fail")
        dump_screenshot_for_debug(driver, "/tmp/fb_login_fail.png")
        dump_dom_via_js(driver, "/tmp/fb_login_fail.html")
        if honeybadger_key:
            from honeybadger import honeybadger
            honeybadger.notify(e)
        return False


# --------------------------------------------------------------------
# One scrape cycle
# --------------------------------------------------------------------

def ensure_on_group_feed(driver, group_url: str):
    """
    Make sure we are on the group feed (group_url).
    """
    try:
        current = driver.current_url
    except Exception:
        current = ""

    if not current or "facebook.com" not in current:
        log(f"[nav] Loading group feed fresh: {group_url}")
        driver.get(group_url)
        time.sleep(5)
    elif group_url and group_url not in current:
        log(f"[nav] Navigating from {current} to {group_url}")
        driver.get(group_url)
        time.sleep(5)
    else:
        log(f"[nav] Refreshing group page: {group_url}")
        driver.refresh()
        time.sleep(random.uniform(3, 6))

def check_session_status(driver) -> tuple[bool, str]:
    """
    Check if we are logged out or hit a Captcha.
    Returns (is_ok, reason).
    """
    try:
        checkpoint = detect_risk_checkpoint(driver)
        if checkpoint:
            return False, checkpoint

        url = driver.current_url.lower()
        if "login" in url or "checkpoint" in url or "/recover" in url:
            return False, f"Logged out or redirected to login/checkpoint URL: {driver.current_url}"

        # Check for login form elements on the page (the "Continue to login" wall)
        try:
            email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")
            pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass']")
            if email_inputs or pass_inputs:
                return False, f"Login form detected on page (email inputs: {len(email_inputs)}, password inputs: {len(pass_inputs)})"
        except Exception:
            pass

        # Check for the "Continue as [Name]" modal dialog (session identity confirmation)
        # This appears as a role=dialog overlay even when URL is still the group feed.
        try:
            dialogs = driver.find_elements(By.CSS_SELECTOR, "[role='dialog']")
            for dialog in dialogs:
                dialog_text = (dialog.text or "").lower()
                if "continue as" in dialog_text or "log into another account" in dialog_text:
                    return False, f"'Continue as' identity dialog detected on page."
        except Exception:
            pass

        # Check for standard captcha elements or headers
        page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        if "captcha" in page_text or "confirm your identity" in page_text or "prove you're not a robot" in page_text:
            return False, "CAPTCHA / Identity Verification detected on page."

        # Check for "log in" / "continue" interstitial text (shown behind dialogs too)
        login_phrases = [
            "log in to continue",
            "log into facebook",
            "enter your password",
            "continue to log in",
            "log in to see posts",
            "log in to join the conversation",
            "see more from",  # 'See more from [Group Name] Log in to see posts'
        ]
        for phrase in login_phrases:
            if phrase in page_text:
                return False, f"Login interstitial detected: '{phrase}' found on page."

        return True, "OK"
    except Exception as e:
        return True, f"OK (status check failed: {e})"

def scroll_feed(driver, count=15, delay=2.5):
    """
    Scroll down the feed incrementally to trigger FB's lazy-loading.
    Uses incremental pixel-based scrolling rather than scrolling to
    scrollHeight, because m.facebook.com's virtual DOM uses fixed-height
    containers that require passing through intermediate scroll positions
    to fire the lazy-load triggers.
    """
    log(f"[scrape] Scrolling down feed {count} times to load more posts...")
    try:
        viewport_height = driver.execute_script("return window.innerHeight || document.documentElement.clientHeight || 800;")
    except Exception:
        viewport_height = 800

    scroll_step = max(viewport_height, 600)  # at least 600px per scroll
    for i in range(count):
        try:
            current_y = driver.execute_script("return window.pageYOffset || document.documentElement.scrollTop || 0;")
            target_y = current_y + scroll_step
            # Smooth incremental scroll in two steps to better trigger lazy loaders
            driver.execute_script(f"window.scrollTo(0, {target_y // 2});")
            time.sleep(0.5)
            driver.execute_script(f"window.scrollTo(0, {target_y});")
            time.sleep(delay)
            new_y = driver.execute_script("return window.pageYOffset || document.documentElement.scrollTop || 0;")
            log(f"[scrape]   Scroll {i+1}/{count}: scrolled to y={new_y}")
        except Exception as e:
            log(f"[scrape] Error during scroll #{i+1}: {e}")
            break

def scrape_once(driver, conn, group_id: int, group_name: str, group_url: str, settings=None):
    """
    One full scrape cycle on the m.facebook.com UI for a specific group:

      1. Ensure we're on the group feed.
      2. Check session status (logout/captcha).
      3. Scroll down the feed to trigger lazy-loaded posts.
      4. Install clipboard hook (for 'Copy link' fallback).
      5. Load existing post signatures from DB for this group.
      6. Collect posts and match against keywords.
      7. Save all posts with group_url and match metadata.
    """
    if settings is None:
        settings = RuntimeSettings.load_from_db(conn)

    ensure_on_group_feed(driver, group_url)

    # Save debug assets for status endpoints
    dump_screenshot_for_debug(driver)
    dump_dom_via_js(driver)

    # Check session status
    is_ok, reason = check_session_status(driver)
    global SESSION_STATUS
    if not is_ok:
        log(f"[session] WARNING: {reason}")

        # Step 1: Try to dismiss the 'Continue as [Name]' soft-auth dialog first.
        # This is cheaper than a full re-login and handles the most common case
        # where Facebook just wants you to click Continue to re-confirm identity.
        dialog_dismissed = dismiss_continue_as_dialog(driver)
        if dialog_dismissed:
            log("[session] Continue dialog dismissed. Re-checking session status...")
            time.sleep(random.uniform(2, 4))
            is_ok, reason = check_session_status(driver)
            if is_ok:
                SESSION_STATUS = "OK"
                log("[session] Session restored after dismissing Continue dialog.")
            else:
                log(f"[session] Still not OK after dismissing dialog: {reason}. Will attempt full re-login.")

        # Step 2: Re-inject cookies from disk before attempting password login
        if not is_ok and os.path.exists(COOKIES_JSON_PATH):
            log("[session] Attempting cookie re-injection before password login...")
            if reinject_cookies_and_refresh(driver, group_url):
                is_ok, reason = True, "OK"
                SESSION_STATUS = "OK"
            else:
                is_ok, reason = check_session_status(driver)

        # Step 3: If still not OK, attempt credential re-login (skip if checkpoint detected)
        if not is_ok:
            checkpoint = detect_risk_checkpoint(driver)
            if checkpoint:
                SESSION_STATUS = checkpoint
                log(f"[session] Stopping scrape cycle — {checkpoint}")
                capture_login_debug(driver, "checkpoint_detected")
                send_alert(conn, "login_checkpoint", checkpoint, subject_prefix=group_name)
                return
            if FB_EMAIL and FB_PASSWORD:
                log("[session] Attempting full credential re-login...")
                success = attempt_auto_login(driver, conn)
                if success:
                    SESSION_STATUS = "OK"
                    # Re-navigate to the group feed after login
                    ensure_on_group_feed(driver, group_url)
                    is_ok2, reason2 = check_session_status(driver)
                    if not is_ok2:
                        SESSION_STATUS = reason2
                        log(f"[session] Still not OK after re-login: {reason2}")
                        return
                else:
                    SESSION_STATUS = reason
                    return
            else:
                SESSION_STATUS = reason
                log("[session] No FB_EMAIL/FB_PASSWORD configured. Cannot auto re-login.")
                send_alert(conn, "session_issue", reason, subject_prefix=group_name)
                return
    else:
        SESSION_STATUS = "OK"


    # Scroll down the feed to trigger lazy-loaded chronological posts
    scroll_feed(driver, count=15, delay=2.5)

    # Make sure our clipboard hook is installed (cheap no-op if already done)
    install_copy_link_hook(driver)

    existing_signatures = load_existing_signatures(conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours)
    existing_fb_post_ids = load_existing_fb_post_ids(conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours)
    expired_seen_signatures = load_expired_seen_signatures(conn, group_url, unmatched_recheck_hours=settings.unmatched_recheck_hours)
    seen_signatures_this_cycle: set[str] = set()
    seen_fb_post_ids_this_cycle: set[str] = set()
    posts_to_save = []
    cycle_metrics = {
        "skipped_seen": 0,
        "rechecked_after_ttl": 0,
        "text_matches": 0,
        "vision_runs": 0,
        "vision_matches": 0,
    }

    # Fetch active database keywords for this specific group
    db_keywords = load_db_keywords(conn, group_id)
    log(f"[scrape] Active matching keywords for '{group_name}': {db_keywords}")

    for _ in range(settings.max_new_posts_per_cycle):
        containers = collect_post_containers(driver)
        if not containers:
            log(f"[scrape] No post containers found for group {group_url}; stopping this cycle")
            break

        processed_this_round = False

        for idx, container in enumerate(containers):
            extracted = extract_post_from_container(container)
            if extracted is None:
                continue

            author, fb_post_time, body, body_el, image_urls, fb_post_id_from_card = extracted
            original_body = body

            log(
                f"[scrape] Candidate #{idx}: author='{author}', "
                f"time='{fb_post_time}', body='{body}'"
            )

            if fb_post_id_from_card and (
                fb_post_id_from_card in existing_fb_post_ids
                or fb_post_id_from_card in seen_fb_post_ids_this_cycle
            ):
                log("[scrape]   SKIP: fb_post_id from card already known")
                continue

            preliminary_sig = make_post_signature(
                author, fb_post_time, body, image_urls, fb_post_id_from_card
            )
            log(f"[scrape]   Preliminary signature: '{preliminary_sig}'")

            if preliminary_sig and preliminary_sig in existing_signatures:
                cycle_metrics["skipped_seen"] += 1
                log("[scrape]   SKIP: preliminary signature already in DB")
                continue

            if preliminary_sig and preliminary_sig in seen_signatures_this_cycle:
                log("[scrape]   SKIP: preliminary signature already seen in this cycle")
                continue

            if preliminary_sig and preliminary_sig in expired_seen_signatures:
                cycle_metrics["rechecked_after_ttl"] += 1
                log(
                    "[scrape]   RECHECK: signature past "
                    f"{settings.unmatched_recheck_hours}h TTL, re-evaluating for keyword match"
                )

            matched_keyword = find_matching_keyword(body, db_keywords)
            match_rationale = None
            alert_images_b64: list[str] = []
            screenshot_b64 = None
            log(f"[scrape]   Found {len(image_urls)} image(s)")

            def _mark_seen(sig: str, post_id: str | None) -> None:
                record_seen_post(conn, sig, group_url, post_id)
                seen_signatures_this_cycle.add(sig)
                existing_signatures.add(sig)
                if post_id:
                    seen_fb_post_ids_this_cycle.add(post_id)
                    existing_fb_post_ids.add(post_id)

            if matched_keyword:
                cycle_metrics["text_matches"] += 1
                match_rationale = f'Keyword match in post text: "{matched_keyword}"'
                log(f"[scrape] Keyword '{matched_keyword}' matched! Capturing post screenshot...")
                screenshot_b64 = capture_element_screenshot_base64(driver, container)
                if screenshot_b64:
                    log("[scrape]   Screenshot captured successfully")
                else:
                    log("[scrape]   Screenshot capture failed or empty")
                if image_urls:
                    alert_images_b64 = download_images_base64(image_urls)
                if not alert_images_b64 and screenshot_b64:
                    alert_images_b64 = [screenshot_b64]

                url, fb_post_id = click_into_post(driver, container, author)
                log(f"[scrape]   Navigation result: url='{url}', fb_post_id={fb_post_id}")
                if not url:
                    log("[scrape]   SKIP: text match but could not get permalink")
                    continue

                effective_fb_post_id = fb_post_id or fb_post_id_from_card
                signature = make_post_signature(
                    author, fb_post_time, original_body, image_urls, effective_fb_post_id
                )
                log(f"[scrape]   Final signature: '{signature}'")

                posts_to_save.append(
                    (
                        signature,
                        effective_fb_post_id,
                        url,
                        fb_post_time,
                        author,
                        original_body,
                        image_urls,
                        group_url,
                        screenshot_b64,
                        matched_keyword,
                        match_rationale,
                        alert_images_b64,
                    )
                )
                seen_signatures_this_cycle.add(signature)
                if effective_fb_post_id:
                    seen_fb_post_ids_this_cycle.add(effective_fb_post_id)
                processed_this_round = True
                break

            if image_urls and settings.vision_on_text_miss and all_images_cached_with_no_match(conn, image_urls):
                log("[scrape]   SKIP vision: all images cached with no prior keyword match")
                _mark_seen(preliminary_sig, fb_post_id_from_card)
                processed_this_round = True
                continue

            if image_urls and not settings.vision_on_text_miss:
                log("[scrape]   SKIP vision: VISION_ON_TEXT_MISS disabled")
                _mark_seen(preliminary_sig, fb_post_id_from_card)
                processed_this_round = True
                continue

            if image_urls and settings.vision_on_text_miss:
                cycle_metrics["vision_runs"] += 1
                log(f"[scrape] No text match. Running vision analysis on {len(image_urls)} images...")
                vision_keyword, alert_images_b64, match_rationale = analyze_post_images_with_vision(
                    conn, image_urls, db_keywords, settings=settings
                )
                if vision_keyword:
                    cycle_metrics["vision_matches"] += 1
                    log(f"[scrape] Vision API match found: keyword '{vision_keyword}'!")
                    matched_keyword = vision_keyword
                    screenshot_b64 = alert_images_b64[0] if alert_images_b64 else None

                    url, fb_post_id = click_into_post(driver, container, author)
                    log(f"[scrape]   Navigation result: url='{url}', fb_post_id={fb_post_id}")
                    if not url:
                        log("[scrape]   SKIP: vision match but could not get permalink")
                        continue

                    effective_fb_post_id = fb_post_id or fb_post_id_from_card
                    signature = make_post_signature(
                        author, fb_post_time, original_body, image_urls, effective_fb_post_id
                    )
                    log(f"[scrape]   Final signature: '{signature}'")

                    posts_to_save.append(
                        (
                            signature,
                            effective_fb_post_id,
                            url,
                            fb_post_time,
                            author,
                            original_body,
                            image_urls,
                            group_url,
                            screenshot_b64,
                            matched_keyword,
                            match_rationale,
                            alert_images_b64,
                        )
                    )
                    seen_signatures_this_cycle.add(signature)
                    if effective_fb_post_id:
                        seen_fb_post_ids_this_cycle.add(effective_fb_post_id)
                    processed_this_round = True
                    break

                log("[scrape] Vision API: No matching objects/labels found.")
                _mark_seen(preliminary_sig, fb_post_id_from_card)
                processed_this_round = True
                continue

            log("[scrape]   No text or image content to analyze; marking seen")
            _mark_seen(preliminary_sig, fb_post_id_from_card)
            processed_this_round = True
            continue

        if not processed_this_round:
            log(f"[scrape] No more new posts found on current feed view for group {group_url}")
            break

    log(f"[scrape] Prepared {len(posts_to_save)} posts from feed for group {group_url}")
    log(
        f"[scrape] Cycle metrics for '{group_name}': "
        f"skipped_seen={cycle_metrics['skipped_seen']}, "
        f"rechecked_after_ttl={cycle_metrics['rechecked_after_ttl']}, "
        f"text_matches={cycle_metrics['text_matches']}, "
        f"vision_runs={cycle_metrics['vision_runs']}, "
        f"vision_matches={cycle_metrics['vision_matches']}"
    )
    inserted = save_posts(conn, posts_to_save, db_keywords, group_name)
    log(f"[scrape] Inserted {inserted} new posts into DB for group {group_url}")

    # Optional: dump DOM for debugging
    dump_dom_via_js(driver)
    dump_screenshot_for_debug(driver)



def cleanup_temp_files():
    """
    Remove temporary Chrome profiles and files in /tmp to prevent disk space exhaustion.
    """
    import shutil
    import tempfile
    
    tmp_dir = tempfile.gettempdir()
    log(f"[cleanup] Starting temporary files cleanup in {tmp_dir}")
    try:
        now = time.time()
        count_files = 0
        count_dirs = 0
        for item in os.listdir(tmp_dir):
            item_path = os.path.join(tmp_dir, item)
            
            # Check if it looks like a selenium/chrome temp directory or file
            is_chrome_temp = (
                item.startswith("com.google.Chrome") or
                item.startswith(".org.chromium") or
                item.startswith("chromedriver_") or
                "fb_dom_dump" in item
            )
            
            if is_chrome_temp:
                try:
                    mtime = os.path.getmtime(item_path)
                    # Delete files/dirs older than 15 minutes
                    if now - mtime > 900:
                        if os.path.isdir(item_path):
                            shutil.rmtree(item_path)
                            count_dirs += 1
                        else:
                            os.remove(item_path)
                            count_files += 1
                except Exception:
                    pass
        log(f"[cleanup] Cleaned up {count_dirs} directories and {count_files} files in {tmp_dir}")
    except Exception as e:
        log(f"[cleanup] Error during temporary files cleanup: {e}")


def prune_old_posts(conn):
    """
    Prune unmatched posts older than 3 days from the database to keep it compact.
    """
    cur = conn.cursor()
    try:
        three_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=3)).isoformat()
        cur.execute(
            "DELETE FROM posts WHERE created_at < ? AND matched_keyword IS NULL",
            (three_days_ago,),
        )
        deleted = cur.rowcount
        conn.commit()

        if deleted > 0:
            log(f"[db] Pruned {deleted} unmatched posts older than 3 days")
            # VACUUM cannot run inside a transaction — use autocommit mode
            prev_isolation = conn.isolation_level
            conn.isolation_level = None
            try:
                conn.execute("VACUUM")
            finally:
                conn.isolation_level = prev_isolation
    except Exception as e:
        log(f"[db] Error pruning old posts: {e}")
        if honeybadger_key:
            from honeybadger import honeybadger
            honeybadger.notify(e)



def check_post_link_validity(driver, url: str) -> bool:
    try:
        driver.get(url)
        time.sleep(3.0) # wait for page to load
        
        # Get page source/text
        body_text = ""
        try:
            body_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:
            pass
        
        # Check for typical Facebook deletion/unavailable messages
        unavailable_phrases = [
            "content isn't available",
            "link you followed may have expired",
            "page isn't available",
            "attachment unavailable",
            "content not found",
            "link may be broken",
            "page not found"
        ]
        
        for phrase in unavailable_phrases:
            if phrase in body_text:
                return False
                
        return True
    except Exception as e:
        log(f"[validity] Error checking validity for {url}: {e}")
        return True # Default to True on errors to avoid false negatives


def verify_matched_links_validity(driver, conn):
    log("[validity] Checking validity of recently matched post links...")
    cur = conn.cursor()
    # Fetch up to 5 recently matched posts (from last 48 hours) that are still marked as valid or untested
    forty_eight_hours_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=48)).isoformat()
    try:
        cur.execute(
            """
            SELECT id, url, author FROM posts 
            WHERE matched_keyword IS NOT NULL 
              AND (link_valid IS NULL OR link_valid = 1)
              AND created_at > ?
            ORDER BY created_at DESC
            LIMIT 5
            """,
            (forty_eight_hours_ago,)
        )
        posts_to_check = cur.fetchall()
        if not posts_to_check:
            log("[validity] No recent matched posts to verify.")
            return
            
        for row in posts_to_check:
            post_id, url, author = row
            if not url:
                continue
            log(f"[validity] Checking link for post #{post_id} by {author}...")
            is_valid = check_post_link_validity(driver, url)
            
            if not is_valid:
                log(f"[validity]   Post #{post_id} link is INVALID (deleted or unavailable)")
                cur.execute("UPDATE posts SET link_valid = 0 WHERE id = ?", (post_id,))
            else:
                log(f"[validity]   Post #{post_id} link is still valid")
                cur.execute("UPDATE posts SET link_valid = 1 WHERE id = ?", (post_id,))
            conn.commit()
    except sqlite3.Error as e:
        log(f"[validity] Database error during link validity check: {e}")


# --------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------

def main_loop():
    conn = init_db()
    driver = None

    log("[main] Starting FB watcher")
    log(f"       DB_PATH={os.path.abspath(DB_PATH)}")
    log(f"       CHROME_PROFILE_PATH={os.path.abspath(CHROME_PROFILE_PATH) if CHROME_PROFILE_PATH else ''}")
    log(f"       COOKIES_JSON_PATH={os.path.abspath(COOKIES_JSON_PATH)}")
    log(f"       LOGIN_DEBUG_DIR={os.path.abspath(LOGIN_DEBUG_DIR)}")
    log(f"       HEADLESS={HEADLESS}")
    log(f"       MOBILE_USER_AGENT={MOBILE_USER_AGENT}")

    while True:
        settings = RuntimeSettings.load_from_db(conn)
        
        cycle_start = dt.datetime.now(dt.UTC).isoformat()
        global LAST_RUN
        LAST_RUN = cycle_start
        log(f"[main] === New cycle at {cycle_start} UTC ===")
        log(f"       Interval={settings.min_interval_seconds}-{settings.max_interval_seconds} seconds")
        if settings.google_vision_enabled:
            log("[vision] Google Vision fallback enabled")
        else:
            log("[vision] Google Vision disabled (google_vision_enabled=0)")
        log(f"       vision_max_images_per_post={settings.vision_max_images_per_post}")
        log(f"       unmatched_recheck_hours={settings.unmatched_recheck_hours}")
        if settings.vision_on_text_miss:
            log("[vision] Vision on text miss enabled")
        else:
            log("[vision] Vision on text miss disabled (vision_on_text_miss=0)")
        log("")

        # Clean up temp directories in /tmp to prevent disk space leaks
        cleanup_temp_files()

        try:
            # Query watched groups from database
            cur = conn.cursor()
            cur.execute("SELECT id, name, url FROM groups ORDER BY id")
            db_groups = cur.fetchall()

            if not db_groups:
                log("[main] No groups configured in database. Skipping this cycle.")
            else:
                # If we have global keywords, we scrape all configured groups; otherwise, we skip the cycle.
                global_keywords = load_db_keywords(conn)
                if not global_keywords:
                    log("[main] No active keywords configured. Skipping this cycle.")
                    active_groups_to_scrape = []
                else:
                    active_groups_to_scrape = db_groups

                if not active_groups_to_scrape:
                    pass
                else:
                    log(f"[main] Processing {len(active_groups_to_scrape)} watched group(s) with {len(global_keywords)} global keyword(s)")
                    # Re-initialize driver from scratch every cycle to prevent memory leaks in free hosting tiers
                    driver = ensure_driver(None)
                    
                    # Scrape each group in sequence
                    for group_row in active_groups_to_scrape:
                        group_id, group_name, group_url = group_row
                        log(f"[main] Processing group: '{group_name}' ({group_url})")
                        try:
                            scrape_once(driver, conn, group_id, group_name, group_url, settings=settings)
                        except Exception as e:
                            log(f"[main] Error scraping group '{group_name}': {e}")
                            if honeybadger_key:
                                from honeybadger import honeybadger
                                honeybadger.notify(e)
                            # Continue with next group even if one fails
                            continue
                        
                        # Small delay between groups
                        time.sleep(random.uniform(3, 7))
                
                # Verify matched links validity in the background using the same driver
                if driver is not None:
                    try:
                        verify_matched_links_validity(driver, conn)
                    except Exception as e:
                        log(f"[main] Error checking link validity: {e}")
                        if honeybadger_key:
                            from honeybadger import honeybadger
                            honeybadger.notify(e)
            
            # Prune old posts from DB to prevent SQLite database growth
            prune_old_posts(conn)
                    
        except Exception as e:
            log(f"[main] Error during cycle: {e}")
            if honeybadger_key:
                from honeybadger import honeybadger
                honeybadger.notify(e)

        finally:
            # Guarantee the browser is closed after every cycle
            if driver is not None:
                try:
                    driver.quit()
                    log("[driver] Closed Chrome instance to release memory")
                except Exception as e:
                    log(f"[driver] Error closing Chrome instance: {e}")
                driver = None

        wait_s = random.uniform(settings.min_interval_seconds, settings.max_interval_seconds)
        log(f"[main] Sleeping for {int(wait_s)} seconds...")
        time.sleep(wait_s)


if __name__ == "__main__":
    main_loop()
