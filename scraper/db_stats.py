# scraper/db_stats.py
"""Statistics, activity timeseries aggregation, and processing diagnostics for SQLite."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3

from scraper.db_settings import get_setting, set_setting
from scraper.logging import log

PARSED_POSTS_TOTAL_KEY = "parsed_posts_total"


def increment_parsed_posts_total(
    conn: sqlite3.Connection,
    count: int = 1,
    commit: bool = True,
) -> None:
    """Increment the lifetime parsed posts counter."""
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
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error incrementing {PARSED_POSTS_TOTAL_KEY}: {e}")
        raise


def get_parse_stats(conn: sqlite3.Connection) -> dict:
    """Return lifetime and recent hourly window statistics for parsed posts."""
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
    """Parse an ISO 8601 timestamp string into a UTC datetime."""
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
    """Return the ISO key for the top of the hour bucket in UTC."""
    floored = ts.astimezone(dt.UTC).replace(minute=0, second=0, microsecond=0)
    return floored.isoformat()


def get_activity_timeseries(conn: sqlite3.Connection, days: int = 7) -> list[dict]:
    """Return hourly new-post and hit counts per group for the last `days` days (UTC)."""
    if days <= 0:
        days = 7

    now = dt.datetime.now(dt.UTC).replace(minute=0, second=0, microsecond=0)
    num_buckets = days * 24
    bucket_starts = [now - dt.timedelta(hours=(num_buckets - 1 - i)) for i in range(num_buckets)]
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


def insert_post_processing_log(
    conn: sqlite3.Connection,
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
    vision_results: str | None = None,
    rules_fingerprint: str | None = None,
    keywords: list[str] | None = None,
    structured_fields: dict | None = None,
    commit: bool = True,
) -> None:
    """Record an audit decision log row for diagnostic evaluation."""
    cur = conn.cursor()
    scraped_at = dt.datetime.now(dt.UTC).isoformat()
    image_urls_str = json.dumps(image_urls) if image_urls else "[]"
    keywords_str = json.dumps(keywords or [])
    structured_str = json.dumps(structured_fields or {}, sort_keys=True)
    try:
        cur.execute(
            """
            INSERT INTO post_processing_logs (
                run_id, scraped_at, group_url, author, post_time, body, image_urls,
                fb_post_id, signature, matched, matched_keyword, skip_reason, process_log,
                vision_run, vision_results, rules_fingerprint, keywords, structured_fields
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                vision_results,
                rules_fingerprint,
                keywords_str,
                structured_str,
            ),
        )
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error inserting post processing log: {e}")
        raise
