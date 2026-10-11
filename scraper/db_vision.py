# scraper/db_vision.py
"""Vision image caching, API usage tracking, and image event logging for SQLite."""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
from urllib.parse import urlparse

from scraper.db_settings import get_setting, set_setting
from scraper.logging import log

IMAGES_PROCESSED_TOTAL_KEY = "images_processed_total"

VISION_USAGE_KEYS = {
    "azure": ("azure_vision_usage_month", "azure_vision_usage_count"),
    "google": ("google_vision_usage_month", "google_vision_usage_count"),
}


def hash_image_url(url: str) -> str:
    """Generate a stable MD5 hash from an image URL ignoring dynamic query parameters."""
    if not url:
        return ""
    try:
        stable = urlparse(url).path.rstrip("/")
    except Exception:
        stable = url.split("?", 1)[0]
    return hashlib.md5(stable.encode("utf-8", errors="ignore")).hexdigest()


def _current_vision_month() -> str:
    """Return the current year-month string in UTC (YYYY-MM)."""
    return dt.datetime.now(dt.UTC).strftime("%Y-%m")


def get_vision_usage(conn: sqlite3.Connection, provider: str) -> int:
    """Return the total vision API calls consumed for the current month."""
    month_key, count_key = VISION_USAGE_KEYS[provider]
    current_month = _current_vision_month()
    stored_month = get_setting(conn, month_key, "")
    if stored_month != current_month:
        return 0
    try:
        return int(get_setting(conn, count_key, "0") or "0")
    except ValueError:
        return 0


def increment_vision_usage(
    conn: sqlite3.Connection,
    provider: str,
    count: int = 1,
    commit: bool = True,
) -> None:
    """Increment the monthly vision call counter for the specified provider."""
    if count <= 0:
        return
    month_key, count_key = VISION_USAGE_KEYS[provider]
    current_month = _current_vision_month()
    stored_month = get_setting(conn, month_key, "")
    if stored_month != current_month:
        set_setting(conn, month_key, current_month, commit=False)
        set_setting(conn, count_key, "0", commit=False)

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
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error incrementing vision usage {count_key}: {e}")
        raise


def get_vision_usage_stats(conn: sqlite3.Connection) -> dict:
    """Return current month usage and effective runtime monthly limits for all vision providers."""
    from scraper.settings import RuntimeSettings

    runtime_settings = RuntimeSettings.load_from_db(conn)
    current_month = _current_vision_month()
    return {
        "azure": {
            "count": get_vision_usage(conn, "azure"),
            "limit": runtime_settings.azure_vision_monthly_limit,
            "month": current_month,
        },
        "google": {
            "count": get_vision_usage(conn, "google"),
            "limit": runtime_settings.google_vision_monthly_limit,
            "month": current_month,
        },
    }


def increment_images_processed_total(
    conn: sqlite3.Connection,
    count: int = 1,
    commit: bool = True,
) -> None:
    """Increment lifetime images processed count."""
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
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error incrementing {IMAGES_PROCESSED_TOTAL_KEY}: {e}")
        raise


def record_vision_image_event(
    conn: sqlite3.Connection,
    image_url_hash: str,
    image_url: str,
    cache_hit: bool = False,
    commit: bool = True,
) -> None:
    """Log an image OCR processing event and increment processed total."""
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
        increment_images_processed_total(conn, count=1, commit=False)
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error recording vision image event: {e}")
        raise


def get_image_stats(conn: sqlite3.Connection) -> dict:
    """Return lifetime and recent hourly window statistics for processed images."""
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


def get_vision_image_cache(
    conn: sqlite3.Connection,
    image_url_hash: str,
    rules_fingerprint: str | None = None,
) -> dict | None:
    """Lookup cached vision OCR/match result by image URL hash."""
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT matched_keyword, match_rationale, image_b64, rules_fingerprint
            FROM vision_image_cache
            WHERE image_url_hash = ?
            """,
            (image_url_hash,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cached_rules_fingerprint = row[3] if len(row) > 3 else None
        if rules_fingerprint is not None and cached_rules_fingerprint != rules_fingerprint:
            log(
                "[vision] Cache entry rules fingerprint mismatch "
                f"(cached={cached_rules_fingerprint}, current={rules_fingerprint}); reprocessing"
            )
            return None
        return {
            "matched_keyword": row[0],
            "match_rationale": row[1],
            "image_b64": row[2],
            "rules_fingerprint": cached_rules_fingerprint,
        }
    except sqlite3.Error as e:
        log(f"[db] Error reading vision image cache: {e}")
        return None


def upsert_vision_image_cache(
    conn: sqlite3.Connection,
    image_url_hash: str,
    image_url: str,
    matched_keyword: str | None,
    match_rationale: str | None,
    image_b64: str | None,
    rules_fingerprint: str | None = None,
    commit: bool = True,
) -> None:
    """Store or update an image OCR/match result in vision_image_cache."""
    now = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT OR REPLACE INTO vision_image_cache
            (image_url_hash, image_url, matched_keyword, match_rationale, image_b64, processed_at, rules_fingerprint)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (image_url_hash, image_url, matched_keyword, match_rationale, image_b64, now, rules_fingerprint),
        )
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error upserting vision image cache: {e}")
        raise


def all_images_cached_with_no_match(
    conn: sqlite3.Connection,
    image_urls: list[str],
    rules_fingerprint: str | None = None,
) -> bool:
    """Check if all images in the list are already cached and none matched."""
    if not image_urls:
        return False
    from scraper.config import get_settings

    max_images = min(len(image_urls), get_settings().VISION_MAX_IMAGES_PER_POST)
    for img_url in image_urls[:max_images]:
        cached = get_vision_image_cache(conn, hash_image_url(img_url), rules_fingerprint=rules_fingerprint)
        if not cached or cached.get("matched_keyword"):
            return False
    return True
