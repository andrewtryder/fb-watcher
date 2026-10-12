# scraper/db_posts.py
"""Post persistence, batch insertion, alert status tracking, and retention pruning for SQLite."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3

from scraper.db_connection import transaction
from scraper.db_dedup import record_seen_post
from scraper.db_settings import set_setting
from scraper.db_stats import increment_parsed_posts_total
from scraper.error_reporting import notify_exception
from scraper.logging import log
from scraper.scrape_types import ScrapedMatch
from scraper.state import health_state


def link_valid_from_status(link_status: str | None, url: str | None) -> int | None:
    """Map permalink resolution status to the persisted ``link_valid`` column.

    - verified valid -> ``1``
    - confirmed invalid -> ``0``
    - unverified / unknown / unavailable / missing URL -> ``NULL``
    """
    if not url:
        return None
    status = (link_status or "").strip().lower()
    if status == "valid":
        return 1
    if status == "invalid":
        return 0
    return None


def save_posts(
    conn: sqlite3.Connection,
    posts: list[ScrapedMatch],
    db_keywords: list[str],
    group_name: str,
) -> int:
    """Save scraped posts in a single atomic transaction and dispatch pending alerts."""
    if not posts:
        log("[db] No posts to save")
        return 0

    from scraper.blob_store import delete_post_screenshot_file, save_post_screenshot
    from scraper.facebook_parser import (
        canonicalize_url,
        expand_signature_aliases,
        filter_display_media_urls,
        find_matching_keyword,
    )

    cur = conn.cursor()

    # Load existing post identities scoped to candidate groups to avoid full-table scans
    candidate_groups = {p.group_url for p in posts if p.group_url}
    candidate_ids = {p.fb_post_id for p in posts if p.fb_post_id}

    existing_url_group_pairs: set[tuple[str, str]] = set()
    existing_ids: set[str] = set()
    existing_signatures: set[str] = set()

    if candidate_groups:
        placeholders = ",".join("?" for _ in candidate_groups)
        cur.execute(
            f"SELECT url, group_url, fb_post_id, signature FROM posts WHERE group_url IN ({placeholders})",
            tuple(candidate_groups),
        )
        for row_url, row_group, row_id, row_sig in cur.fetchall():
            if row_url:
                canon = canonicalize_url(row_url) or row_url
                existing_url_group_pairs.add((canon, row_group or ""))
            if row_id:
                existing_ids.add(row_id)
            if row_sig:
                existing_signatures.update(expand_signature_aliases(row_sig))

    # Also query across all groups for candidate post IDs if present
    if candidate_ids:
        missing_ids = candidate_ids - existing_ids
        if missing_ids:
            id_placeholders = ",".join("?" for _ in missing_ids)
            cur.execute(
                f"SELECT fb_post_id FROM posts WHERE fb_post_id IN ({id_placeholders})",
                tuple(missing_ids),
            )
            existing_ids.update(r[0] for r in cur.fetchall() if r[0])

    # If any post has no group_url, do a general check for fallback safety
    if any(not p.group_url for p in posts):
        cur.execute("SELECT url, group_url, fb_post_id, signature FROM posts")
        for row_url, row_group, row_id, row_sig in cur.fetchall():
            if row_url:
                canon = canonicalize_url(row_url) or row_url
                existing_url_group_pairs.add((canon, row_group or ""))
            if row_id:
                existing_ids.add(row_id)
            if row_sig:
                existing_signatures.update(expand_signature_aliases(row_sig))

    inserted = 0
    created_at = dt.datetime.now(dt.UTC).isoformat()
    seen_signatures_this_batch: set[str] = set()
    matched_seen_records: list[tuple[str, str, str | None]] = []
    now_iso = dt.datetime.now(dt.UTC).isoformat()
    last_match_recorded = False
    new_screenshot_paths: list[str] = []

    try:
        with transaction(conn, immediate=True):
            for match in posts:
                signature = match.signature
                fb_post_id = match.fb_post_id
                url = match.url
                fb_post_time = match.fb_post_time
                author = match.author
                body = match.body
                image_urls = match.image_urls
                group_url = match.group_url
                screenshot_b64 = match.screenshot_b64
                matched_keyword = match.matched_keyword
                match_rationale = match.match_rationale
                link_status = match.link_status
                link_source = match.link_source
                link_error = match.link_error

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

                image_urls = filter_display_media_urls(image_urls or [], author=author)
                image_json = json.dumps(image_urls)
                screenshot_path = save_post_screenshot(screenshot_b64)
                if screenshot_path:
                    new_screenshot_paths.append(screenshot_path)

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
                            screenshot_path,
                            link_status,
                            link_source,
                            link_error,
                            link_valid
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                            screenshot_path,
                            link_status,
                            link_source,
                            link_error,
                            link_valid_from_status(link_status, canon_url),
                        ),
                    )
                    inserted += 1

                    if signature:
                        existing_signatures.update(sig_aliases)
                    if canon_url:
                        existing_url_group_pairs.add(url_group_key)
                    if fb_post_id:
                        existing_ids.add(fb_post_id)

                    if matched_keyword:
                        if not match_rationale:
                            match_rationale = f'Keyword match in post text: "{matched_keyword}"'

                        last_match_recorded = True
                        if signature and group_url:
                            matched_seen_records.append((signature, group_url, fb_post_id))

                    log("[db]   INSERTED")
                except sqlite3.IntegrityError as integrity_err:
                    err_msg = str(integrity_err).lower()
                    if "unique" in err_msg or "primary key" in err_msg:
                        log(f"[db]   SKIP: duplicate post constraint ({integrity_err})")
                        if screenshot_path:
                            delete_post_screenshot_file(screenshot_path)
                            if screenshot_path in new_screenshot_paths:
                                new_screenshot_paths.remove(screenshot_path)
                        continue
                    log(f"[db]   IntegrityError inserting post: {integrity_err}")
                    raise

            # Batch increment metrics and update timestamps within the single transaction
            if inserted > 0:
                increment_parsed_posts_total(conn, count=inserted, commit=False)

            if last_match_recorded:
                set_setting(conn, "last_match_saved_at", now_iso, commit=False)
                set_setting(conn, "last_successful_scrape_at", now_iso, commit=False)

            for signature, group_url, fb_post_id in matched_seen_records:
                record_seen_post(conn, signature, group_url, fb_post_id, commit=False)

    except Exception as e:
        # Transaction was rolled back by transaction(). Clean up any orphaned screenshot files.
        for path in new_screenshot_paths:
            delete_post_screenshot_file(path)
        log(f"[db] Transaction rolled back due to error in save_posts: {e}")
        raise

    # Transaction committed successfully: now safe to report health state and dispatch alerts
    if last_match_recorded:
        health_state.update(
            last_match_saved_at=now_iso,
            last_successful_scrape_at=now_iso,
        )

    log(f"[db] Commit done, {inserted} rows inserted this cycle")

    if inserted:
        import scraper.jobs as jobs

        jobs.dispatch_pending_alerts(conn)

    return inserted


def get_pending_alerts(conn: sqlite3.Connection) -> list[tuple]:
    """Retrieve posts with pending alerts (matched_keyword present and alert_sent = 0)."""
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, created_at, author, body, url, image_urls, group_url, matched_keyword, screenshot_path
        FROM posts
        WHERE alert_sent = 0 AND matched_keyword IS NOT NULL
        ORDER BY id ASC
        """
    )
    return cur.fetchall()


def mark_alert_sent(conn: sqlite3.Connection, post_id: int, commit: bool = True) -> None:
    """Mark a post alert as successfully dispatched."""
    cur = conn.cursor()
    cur.execute("UPDATE posts SET alert_sent = 1 WHERE id = ?", (post_id,))
    if commit:
        conn.commit()


def prune_old_posts(conn: sqlite3.Connection) -> None:
    """Prune unmatched posts older than 3 days and audit logs older than 7 days."""
    from scraper.blob_store import delete_post_screenshot_file

    cur = conn.cursor()
    try:
        three_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=3)).isoformat()
        try:
            cur.execute(
                "SELECT screenshot_path FROM posts WHERE created_at < ? AND matched_keyword IS NULL",
                (three_days_ago,),
            )
            screenshot_paths = [row[0] for row in cur.fetchall() if row[0]]
        except sqlite3.OperationalError:
            screenshot_paths = []

        deleted = 0
        deleted_logs = 0
        with transaction(conn, immediate=True):
            cur.execute(
                "DELETE FROM posts WHERE created_at < ? AND matched_keyword IS NULL",
                (three_days_ago,),
            )
            deleted = cur.rowcount

            seven_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=7)).isoformat()
            try:
                cur.execute(
                    "DELETE FROM post_processing_logs WHERE scraped_at < ?",
                    (seven_days_ago,),
                )
                deleted_logs = cur.rowcount
            except sqlite3.OperationalError:
                deleted_logs = 0

        for path in screenshot_paths:
            delete_post_screenshot_file(path)

        if deleted > 0:
            log(f"[db] Pruned {deleted} unmatched posts older than 3 days")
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
