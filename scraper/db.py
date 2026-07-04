# scraper/db.py
import os
import sqlite3
import datetime as dt
import re
import hashlib
import json
from scraper.logging import log
from scraper.error_reporting import notify_exception

PARSED_POSTS_TOTAL_KEY = "parsed_posts_total"
IMAGES_PROCESSED_TOTAL_KEY = "images_processed_total"

VISION_USAGE_KEYS = {
    "azure": ("azure_vision_usage_month", "azure_vision_usage_count"),
    "google": ("google_vision_usage_month", "google_vision_usage_count"),
}

def get_db_path() -> str:
    import scraper.config as config
    return getattr(config, "DB_PATH", "data/posts.db")

def get_target_urls() -> list:
    import scraper.config as config
    return getattr(config, "TARGET_URLS", [])

def get_keywords() -> list:
    import scraper.config as config
    return getattr(config, "KEYWORDS", [])

def get_vision_max_images_per_post() -> int:
    import scraper.config as config
    return getattr(config, "VISION_MAX_IMAGES_PER_POST", 2)

def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")

def init_db():
    db_path = get_db_path()
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    configure_sqlite_connection(conn)
    cur = conn.cursor()

    # Base schema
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

    # Keywords schema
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

    # Migration check: keywords table
    try:
        cur.execute("PRAGMA table_info(keywords)")
        columns = [row[1] for row in cur.fetchall()]
        if "group_id" in columns:
            log("[db] Migrating keywords table structure to drop group_id (global keywords)...")
            cur.execute("SELECT DISTINCT word, MIN(created_at) FROM keywords GROUP BY word")
            existing_keywords = cur.fetchall()
            cur.execute("DROP TABLE keywords")
            cur.execute(
                """
                CREATE TABLE keywords (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    word TEXT UNIQUE NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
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

    # Migration step: Delete any stored smtp_password to prevent plaintext SQLite storage
    try:
        cur.execute("DELETE FROM settings WHERE key = 'smtp_password'")
        conn.commit()
    except sqlite3.Error as migration_err:
        log(f"[db] Failed during settings table migration (smtp_password deletion): {migration_err}")

    # Seed default groups
    target_urls = get_target_urls()
    try:
        cur.execute("SELECT COUNT(*) FROM groups")
        if cur.fetchone()[0] == 0 and target_urls:
            log("[db] Seeding initial groups from TARGET_URLS environment variable...")
            now_str = dt.datetime.now(dt.UTC).isoformat()
            for url in target_urls:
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

    # Migrations for posts table
    for col_def in [
        ("group_url", "TEXT"),
        ("matched_keyword", "TEXT"),
        ("alert_sent", "INTEGER DEFAULT 0"),
        ("screenshot", "TEXT"),
        ("link_valid", "INTEGER")
    ]:
        col_name, col_type = col_def
        try:
            cur.execute(f"ALTER TABLE posts ADD COLUMN {col_name} {col_type}")
            conn.commit()
            log(f"[db] Added {col_name} column to existing database")
        except sqlite3.OperationalError:
            pass

    # Unique index composite
    try:
        cur.execute("DROP INDEX IF EXISTS idx_posts_url")
        conn.commit()
    except sqlite3.Error:
        pass

    try:
        cur.execute("CREATE UNIQUE INDEX idx_posts_url_group ON posts(url, group_url)")
        conn.commit()
    except sqlite3.Error:
        pass

    cur.execute("CREATE INDEX IF NOT EXISTS idx_posts_matched_keyword ON posts(matched_keyword)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_posts_matched_created ON posts(matched_keyword, created_at DESC)")
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_posts_matched_only_created
        ON posts(created_at DESC) WHERE matched_keyword IS NOT NULL
        """
    )
    conn.commit()

    # Migrate signatures
    try:
        cur.execute("SELECT id, signature FROM posts WHERE signature IS NOT NULL")
        rows = cur.fetchall()
        updates = []
        for pid, sig in rows:
            parts = sig.split("|", 2)
            if len(parts) == 3:
                new_sig = f"{parts[0]}|{parts[2]}"
                updates.append((new_sig, pid))
        if updates:
            cur.executemany("UPDATE posts SET signature = ? WHERE id = ?", updates)
            conn.commit()
            log(f"[db] Migrated {len(updates)} post signatures to new time-agnostic format")
    except sqlite3.Error as e:
        log(f"[db] Failed to migrate post signatures: {e}")

    # Vision cache & seen_posts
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
    cur.execute("CREATE INDEX IF NOT EXISTS idx_vision_events_processed_at ON vision_image_events(processed_at)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_vision_events_url_hash ON vision_image_events(image_url_hash)")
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
    cur.execute("CREATE INDEX IF NOT EXISTS idx_seen_posts_fb_post_id ON seen_posts(fb_post_id, group_url)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_seen_posts_group_seen ON seen_posts(group_url, seen_at)")
    conn.commit()

    # Post processing decisions log schema
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS post_processing_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            scraped_at TEXT NOT NULL,
            group_url TEXT NOT NULL,
            author TEXT,
            post_time TEXT,
            body TEXT,
            image_urls TEXT,
            fb_post_id TEXT,
            signature TEXT,
            matched INTEGER NOT NULL,
            matched_keyword TEXT,
            skip_reason TEXT,
            process_log TEXT,
            vision_run INTEGER NOT NULL DEFAULT 0,
            vision_results TEXT
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_post_proc_logs_run ON post_processing_logs(run_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_post_proc_logs_scraped ON post_processing_logs(scraped_at DESC)")
    conn.commit()

    # Login debug bundles schema
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS login_debug_bundles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_progress',
            trigger TEXT,
            failure_stage TEXT,
            login_classification TEXT,
            session_status_reason TEXT,
            target_group_url TEXT,
            current_url TEXT,
            manifest_json TEXT,
            zip_blob BLOB,
            zip_size_bytes INTEGER,
            zip_sha256 TEXT,
            expires_at TEXT
        )
        """
    )
    conn.commit()


    # Seed default keywords
    keywords = get_keywords()
    try:
        cur.execute("SELECT COUNT(*) FROM keywords")
        if cur.fetchone()[0] == 0 and keywords:
            log("[db] Seeding initial keywords from KEYWORDS environment variable (legacy bootstrap)...")
            now_str = dt.datetime.now(dt.UTC).isoformat()
            for word in keywords:
                cur.execute(
                    "INSERT OR IGNORE INTO keywords (word, created_at) VALUES (?, ?)",
                    (word.strip().lower(), now_str)
                )
            conn.commit()
    except sqlite3.Error as err:
        log(f"[db] Failed during keywords table seeding: {err}")

    seed_default_settings(conn)
    return conn

def seed_default_settings(conn):
    cur = conn.cursor()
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
        "azure_vision_enabled": os.getenv("AZURE_VISION_ENABLED", "1"),
        "azure_vision_endpoint": os.getenv("AZURE_VISION_ENDPOINT", ""),
        "azure_vision_api_version": os.getenv("AZURE_VISION_API_VERSION", "2023-10-01"),
        "azure_vision_monthly_limit": os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"),
        "google_vision_monthly_limit": os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000"),
        "notification_provider": os.getenv("NOTIFICATION_PROVIDER", "none"),
        "pushover_user_key": os.getenv("PUSHOVER_USER_KEY", ""),
        "pushover_app_key": os.getenv("PUSHOVER_APP_KEY", "")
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
        if row is not None:
            return row[0]
    except sqlite3.Error:
        pass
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


def _parse_iso_timestamp(ts: str) -> dt.datetime | None:
    if not ts:
        return None
    try:
        normalized = ts.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC)
    except (ValueError, TypeError):
        return None


def _hour_bucket_key(ts: dt.datetime) -> str:
    floored = ts.astimezone(dt.UTC).replace(minute=0, second=0, microsecond=0)
    return floored.isoformat()


def get_activity_timeseries(conn, days: int = 7) -> list[dict]:
    """Return hourly new-post and hit counts per group for the last `days` days (UTC)."""
    if days <= 0:
        days = 7

    now = dt.datetime.now(dt.UTC).replace(minute=0, second=0, microsecond=0)
    num_buckets = days * 24
    bucket_starts = [
        now - dt.timedelta(hours=(num_buckets - 1 - i))
        for i in range(num_buckets)
    ]
    bucket_keys = [b.isoformat() for b in bucket_starts]
    bucket_index = {key: idx for idx, key in enumerate(bucket_keys)}
    window_start = bucket_starts[0].isoformat()

    cur = conn.cursor()
    try:
        cur.execute("SELECT name, url FROM groups ORDER BY name")
        group_rows = cur.fetchall()
    except sqlite3.Error as e:
        log(f"[db] Error loading groups for activity timeseries: {e}")
        return []

    results: list[dict] = []
    for name, group_url in group_rows:
        new_counts = [0] * num_buckets
        hit_counts = [0] * num_buckets

        try:
            cur.execute(
                """
                SELECT created_at, matched_keyword
                FROM posts
                WHERE group_url = ? AND created_at >= ?
                """,
                (group_url, window_start),
            )
            for created_at, matched_keyword in cur.fetchall():
                parsed = _parse_iso_timestamp(created_at)
                if not parsed:
                    continue
                idx = bucket_index.get(_hour_bucket_key(parsed))
                if idx is None:
                    continue
                new_counts[idx] += 1
                if matched_keyword:
                    hit_counts[idx] += 1

            cur.execute(
                """
                SELECT seen_at
                FROM seen_posts
                WHERE group_url = ? AND seen_at >= ?
                """,
                (group_url, window_start),
            )
            for (seen_at,) in cur.fetchall():
                parsed = _parse_iso_timestamp(seen_at)
                if not parsed:
                    continue
                idx = bucket_index.get(_hour_bucket_key(parsed))
                if idx is None:
                    continue
                new_counts[idx] += 1
        except sqlite3.Error as e:
            log(f"[db] Error building activity timeseries for {group_url}: {e}")

        results.append(
            {
                "group_name": name,
                "group_url": group_url,
                "buckets": bucket_keys,
                "new_counts": new_counts,
                "hit_counts": hit_counts,
            }
        )

    return results


def _unmatched_seen_cutoff_iso(unmatched_recheck_hours: int = 48) -> str | None:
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
    import scraper.config as config
    current_month = _current_vision_month()
    return {
        "azure": {
            "count": get_vision_usage(conn, "azure"),
            "limit": getattr(config, "AZURE_VISION_MONTHLY_LIMIT", 5000),
            "month": current_month,
        },
        "google": {
            "count": get_vision_usage(conn, "google"),
            "limit": getattr(config, "GOOGLE_VISION_MONTHLY_LIMIT", 1000),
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
    if not image_urls:
        return False
    max_images = min(len(image_urls), get_vision_max_images_per_post())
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

def load_existing_fb_post_ids(conn, group_url: str, unmatched_recheck_hours: int = 48) -> set[str]:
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
            
    # Import signature expansion helper dynamically to avoid circular import
    from scraper.facebook_parser import expand_signature_aliases
    expanded = set()
    for sig in sigs:
        expanded.update(expand_signature_aliases(sig))
    sigs = expanded
    log(f"[scrape] Loaded {len(sigs)} existing signatures from DB for group {group_url}")
    return sigs

def load_expired_seen_signatures(conn, group_url: str, unmatched_recheck_hours: int = 48) -> set[str]:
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
        # Import signature expansion helper dynamically to avoid circular import
        from scraper.facebook_parser import expand_signature_aliases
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
        # Import signature expansion helper dynamically to avoid circular import
        from scraper.facebook_parser import expand_signature_aliases
        aliases = expand_signature_aliases(sig)
        if aliases & matched_identities:
            continue
        eligible.add(sig)
    return eligible

def prune_old_posts(conn):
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

        # Prune decision logs older than 7 days
        seven_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=7)).isoformat()
        cur.execute(
            "DELETE FROM post_processing_logs WHERE scraped_at < ?",
            (seven_days_ago,),
        )
        deleted_logs = cur.rowcount
        conn.commit()
        if deleted_logs > 0:
            log(f"[db] Pruned {deleted_logs} post processing logs older than 7 days")

        if deleted > 0 or deleted_logs > 0:
            prev_isolation = conn.isolation_level
            conn.isolation_level = None
            try:
                conn.execute("VACUUM")
            finally:
                conn.isolation_level = prev_isolation
    except Exception as e:
        log(f"[db] Error pruning old posts/logs: {e}")
        notify_exception(e, context={"db_op": "prune_old_posts"})

def load_db_keywords(conn, group_id: int = None) -> list[str]:
    cur = conn.cursor()
    # group_id is for future scoping (only global keyword matching currently supported)
    cur.execute("SELECT word FROM keywords ORDER BY word")
    return [row[0] for row in cur.fetchall()]


def get_exclude_keywords(conn) -> list[str]:
    """Load global exclude keywords from the settings table (stored as JSON array)."""
    try:
        raw = get_setting(conn, "exclude_keywords")
        if raw:
            return json.loads(raw)
    except Exception as e:
        log(f"[db] Error loading exclude_keywords: {e}")
    return []


def get_required_keywords(conn) -> list[str]:
    """Load global required keywords from the settings table (stored as JSON array)."""
    try:
        raw = get_setting(conn, "required_keywords")
        if raw:
            return json.loads(raw)
    except Exception as e:
        log(f"[db] Error loading required_keywords: {e}")
    return []


def insert_post_processing_log(
    conn,
    run_id: str,
    group_url: str,
    author: str | None,
    post_time: str | None,
    body: str | None,
    image_urls: list[str] | None,
    fb_post_id: str | None,
    signature: str | None,
    matched: bool,
    matched_keyword: str | None,
    skip_reason: str | None,
    process_log: str,
    vision_run: bool = False,
    vision_results: str | None = None
) -> None:
    cur = conn.cursor()
    scraped_at = dt.datetime.now(dt.UTC).isoformat()
    image_urls_str = json.dumps(image_urls) if image_urls else "[]"
    try:
        cur.execute(
            """
            INSERT INTO post_processing_logs (
                run_id, scraped_at, group_url, author, post_time, body, image_urls,
                fb_post_id, signature, matched, matched_keyword, skip_reason, process_log,
                vision_run, vision_results
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                scraped_at,
                group_url,
                author,
                post_time,
                body,
                image_urls_str,
                fb_post_id,
                signature,
                1 if matched else 0,
                matched_keyword,
                skip_reason,
                process_log,
                1 if vision_run else 0,
                vision_results
            )
        )
        conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error inserting post processing log: {e}")

