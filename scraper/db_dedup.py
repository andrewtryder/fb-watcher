# scraper/db_dedup.py
"""Deduplication and seen-posts tracking for Facebook scraper items."""

from __future__ import annotations

import datetime as dt
import sqlite3

from scraper.logging import log


def _unmatched_seen_cutoff_iso(unmatched_recheck_hours: int = 48) -> str | None:
    """Return ISO timestamp cutoff for expired unmatched posts, or None if disabled."""
    if unmatched_recheck_hours <= 0:
        return None
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(hours=unmatched_recheck_hours)
    return cutoff.isoformat()


def record_seen_post(
    conn: sqlite3.Connection,
    signature: str,
    group_url: str,
    fb_post_id: str | None = None,
    rules_fingerprint: str | None = None,
    commit: bool = True,
) -> None:
    """Record or update a seen post identity in the seen_posts table."""
    if not signature or not group_url:
        return
    now = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at, rules_fingerprint)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(signature, group_url) DO UPDATE SET
                seen_at = excluded.seen_at,
                fb_post_id = COALESCE(excluded.fb_post_id, seen_posts.fb_post_id),
                rules_fingerprint = excluded.rules_fingerprint
            """,
            (signature, fb_post_id, group_url, now, rules_fingerprint),
        )
        if commit:
            conn.commit()
    except sqlite3.Error as e:
        log(f"[db] Error recording seen post: {e}")
        raise


def load_existing_fb_post_ids(
    conn: sqlite3.Connection,
    group_url: str,
    unmatched_recheck_hours: int = 48,
    rules_fingerprint: str | None = None,
) -> set[str]:
    """Load known Facebook post IDs for a group from posts and active seen_posts records."""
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
            if rules_fingerprint is None:
                cur.execute(
                    """
                    SELECT fb_post_id FROM seen_posts
                    WHERE fb_post_id IS NOT NULL AND group_url = ? AND seen_at >= ?
                    """,
                    (group_url, cutoff),
                )
            else:
                cur.execute(
                    """
                    SELECT fb_post_id FROM seen_posts
                    WHERE fb_post_id IS NOT NULL AND group_url = ? AND seen_at >= ?
                      AND rules_fingerprint = ?
                    """,
                    (group_url, cutoff, rules_fingerprint),
                )
            ids.update(row[0] for row in cur.fetchall() if row[0])
        except sqlite3.OperationalError as e:
            log(f"[scrape] Could not load fb_post_ids from seen_posts: {e}")

    log(f"[scrape] Loaded {len(ids)} existing fb_post_ids from DB for group {group_url}")
    return ids


def load_existing_signatures(
    conn: sqlite3.Connection,
    group_url: str,
    unmatched_recheck_hours: int = 48,
    rules_fingerprint: str | None = None,
) -> set[str]:
    """Load known post signatures (and their expanded aliases) for a group."""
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
            if rules_fingerprint is None:
                cur.execute(
                    """
                    SELECT signature FROM seen_posts
                    WHERE signature IS NOT NULL AND group_url = ? AND seen_at >= ?
                    """,
                    (group_url, cutoff),
                )
            else:
                cur.execute(
                    """
                    SELECT signature FROM seen_posts
                    WHERE signature IS NOT NULL AND group_url = ? AND seen_at >= ?
                      AND rules_fingerprint = ?
                    """,
                    (group_url, cutoff, rules_fingerprint),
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


def load_expired_seen_signatures(
    conn: sqlite3.Connection,
    group_url: str,
    unmatched_recheck_hours: int = 48,
) -> set[str]:
    """Load signatures of seen posts that have expired and are eligible for rechecking."""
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
        from scraper.facebook_parser import expand_signature_aliases

        for sig, fb_post_id in cur.fetchall():
            if sig:
                matched_identities.update(expand_signature_aliases(sig))
            if fb_post_id:
                matched_identities.add(fb_post_id)
    except sqlite3.OperationalError as e:
        log(f"[scrape] Could not load matched post identities: {e}")

    eligible = set()
    from scraper.facebook_parser import expand_signature_aliases

    for sig in expired:
        if sig in matched_identities:
            continue
        aliases = expand_signature_aliases(sig)
        if aliases & matched_identities:
            continue
        eligible.add(sig)
    return eligible
