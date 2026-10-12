# scraper/backfill_post_urls.py
"""Optional, idempotent repair of matched posts that lack a post permalink.

Reconstructs ``posts.url`` only when:
- ``url`` is currently NULL
- ``fb_post_id`` is present and reliable
- ``group_url`` identifies a Facebook group
- a canonical ``/groups/.../posts/{id}/`` URL can be built without guessing

Never rewrites rows that already have a URL. Never touches ``alert_sent`` /
notification outbox state. Does not run automatically against production data.
"""

from __future__ import annotations

import argparse
import sqlite3

from scraper.logging import log
from scraper.post_identity import construct_group_post_url, is_post_permalink, is_reliable_post_id


def backfill_null_post_urls(conn: sqlite3.Connection, *, dry_run: bool = True) -> dict[str, int]:
    """Fill NULL ``posts.url`` values from trustworthy ``fb_post_id`` + ``group_url``.

    Returns counts: examined, updated, skipped_ambiguous, skipped_existing.
    """
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, fb_post_id, group_url, url, link_status, link_source
        FROM posts
        WHERE matched_keyword IS NOT NULL
        ORDER BY id
        """
    )
    rows = cur.fetchall()

    stats = {
        "examined": 0,
        "updated": 0,
        "skipped_ambiguous": 0,
        "skipped_existing": 0,
    }

    for post_id, fb_post_id, group_url, url, link_status, link_source in rows:
        stats["examined"] += 1

        if url:
            if is_post_permalink(url):
                stats["skipped_existing"] += 1
                continue
            # Existing non-permalink URL: do not rewrite automatically.
            stats["skipped_ambiguous"] += 1
            continue

        if not is_reliable_post_id(fb_post_id, group_url=group_url):
            stats["skipped_ambiguous"] += 1
            continue

        constructed = construct_group_post_url(group_url, fb_post_id)
        if not constructed:
            stats["skipped_ambiguous"] += 1
            continue

        log(
            f"[backfill] post id={post_id}: "
            f"{'would set' if dry_run else 'setting'} url={constructed} "
            f"(fb_post_id={fb_post_id}, prior_status={link_status}, prior_source={link_source})"
        )
        if not dry_run:
            cur.execute(
                """
                UPDATE posts
                SET url = ?,
                    link_status = COALESCE(NULLIF(link_status, 'unavailable'), 'unverified'),
                    link_source = COALESCE(NULLIF(link_source, 'unavailable'), 'constructed_from_post_id'),
                    link_error = NULL
                WHERE id = ?
                  AND url IS NULL
                """,
                (constructed, post_id),
            )
            if cur.rowcount:
                stats["updated"] += 1
        else:
            stats["updated"] += 1

    if not dry_run and stats["updated"]:
        conn.commit()

    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Optionally backfill NULL posts.url values from reliable fb_post_id values."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist updates. Default is dry-run (no writes).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite path override (defaults to configured DB_PATH).",
    )
    args = parser.parse_args(argv)

    from scraper.config import get_settings
    from scraper.db import init_db

    if args.db:
        get_settings().DB_PATH = args.db

    conn = init_db()
    try:
        stats = backfill_null_post_urls(conn, dry_run=not args.apply)
    finally:
        conn.close()

    mode = "apply" if args.apply else "dry-run"
    print(
        f"[backfill] mode={mode} examined={stats['examined']} "
        f"updated={stats['updated']} skipped_existing={stats['skipped_existing']} "
        f"skipped_ambiguous={stats['skipped_ambiguous']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
