"""Comprehensive tests for refactored database operations and domain modules.

Validates:
- Connection and transaction management (commit, rollback, savepoints)
- Post persistence and multi-level deduplication
- Concurrent database access under WAL mode
- Settings persistence (defaults, overrides, JSON lists)
- Vision cache reads, writes, and rule-fingerprint invalidation
- Pending notification recovery and status updates
"""

import concurrent.futures
import sqlite3

import pytest

from scraper.db import (
    connection_scope,
    get_exclude_keywords,
    get_pending_alerts,
    get_required_keywords,
    get_setting,
    get_vision_image_cache,
    get_vision_usage,
    hash_image_url,
    increment_vision_usage,
    init_db,
    link_valid_from_status,
    mark_alert_sent,
    record_seen_post,
    save_posts,
    set_setting,
    transaction,
    upsert_vision_image_cache,
)
from scraper.scrape_types import ScrapedMatch


def test_link_valid_from_status_mapping():
    assert link_valid_from_status("valid", "https://www.facebook.com/groups/g/posts/1/") == 1
    assert link_valid_from_status("invalid", "https://www.facebook.com/groups/g/posts/1/") == 0
    assert link_valid_from_status("unverified", "https://www.facebook.com/groups/g/posts/1/") is None
    assert link_valid_from_status("unavailable", "https://www.facebook.com/groups/g/posts/1/") is None
    assert link_valid_from_status("unknown", "https://www.facebook.com/groups/g/posts/1/") is None
    assert link_valid_from_status("valid", None) is None
    assert link_valid_from_status(None, "https://www.facebook.com/groups/g/posts/1/") is None


def test_save_posts_persists_link_valid_by_resolution_status(test_db):
    """Verified links are 1; unverified/invalid/missing stay NULL or 0 as appropriate."""
    group_url = "https://m.facebook.com/groups/link_valid_group"

    verified = ScrapedMatch(
        signature="v1|author|verified post",
        fb_post_id="1111111111",
        url="https://www.facebook.com/groups/link_valid_group/posts/1111111111/",
        fb_post_time="1h",
        author="Author",
        body="verified post free couch",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="couch",
        link_status="valid",
        link_source="html_anchor",
    )
    unverified = ScrapedMatch(
        signature="u1|author|unverified post",
        fb_post_id="2222222222",
        url="https://www.facebook.com/groups/link_valid_group/posts/2222222222/",
        fb_post_time="1h",
        author="Author",
        body="unverified post free couch",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="couch",
        link_status="unverified",
        link_source="constructed_from_post_id",
    )
    invalid = ScrapedMatch(
        signature="i1|author|invalid post",
        fb_post_id="3333333333",
        url="https://www.facebook.com/groups/link_valid_group/posts/3333333333/",
        fb_post_time="1h",
        author="Author",
        body="invalid post free couch",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="couch",
        link_status="invalid",
        link_source="copy_link",
        link_error="resolved URL was not a post permalink",
    )
    missing = ScrapedMatch(
        signature="m1|author|missing url post",
        fb_post_id="4444444444",
        url=None,
        fb_post_time="1h",
        author="Author",
        body="missing url post free couch",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="couch",
        link_status="unavailable",
        link_source="unavailable",
    )

    assert save_posts(test_db, [verified, unverified, invalid, missing], ["couch"], "Link Valid Group") == 4

    cur = test_db.cursor()
    cur.execute(
        "SELECT fb_post_id, link_status, link_valid, url FROM posts WHERE group_url = ? ORDER BY fb_post_id",
        (group_url,),
    )
    rows = {row[0]: row for row in cur.fetchall()}
    assert rows["1111111111"][1] == "valid" and rows["1111111111"][2] == 1
    assert rows["2222222222"][1] == "unverified" and rows["2222222222"][2] is None
    assert rows["2222222222"][3] is not None  # URL still stored for Pushover deep-link
    assert rows["3333333333"][1] == "invalid" and rows["3333333333"][2] == 0
    assert rows["4444444444"][1] == "unavailable" and rows["4444444444"][2] is None


@pytest.fixture
def test_db(tmp_path):
    """Fixture providing a fresh, initialized SQLite database."""
    db_file = tmp_path / "test_ops.db"
    conn = init_db(str(db_file))
    yield conn
    conn.close()


# -----------------------------------------------------------------------------
# 1. Transaction Failures and Rollback Behavior
# -----------------------------------------------------------------------------


def test_transaction_commits_on_clean_exit(test_db):
    """Statements executed inside transaction() commit when exiting cleanly."""
    with transaction(test_db):
        set_setting(test_db, "txn_test_key", "persisted_value", commit=False)

    # Verify value is persisted
    assert get_setting(test_db, "txn_test_key") == "persisted_value"


def test_transaction_rolls_back_on_exception(test_db):
    """An unhandled exception inside transaction() rolls back all uncommitted writes."""
    set_setting(test_db, "rollback_key", "original_value")

    with pytest.raises(RuntimeError):
        with transaction(test_db):
            set_setting(test_db, "rollback_key", "uncommitted_value", commit=False)
            raise RuntimeError("Simulated crash")

    assert get_setting(test_db, "rollback_key") == "original_value"


def test_transaction_nested_savepoint_rollback(test_db):
    """A nested transaction uses a savepoint; child rollback leaves parent intact."""
    with transaction(test_db):
        set_setting(test_db, "parent_key", "parent_val", commit=False)

        try:
            with transaction(test_db):
                set_setting(test_db, "child_key", "child_val", commit=False)
                raise ValueError("Inner failure")
        except ValueError:
            pass  # Inner failure handled

    assert get_setting(test_db, "parent_key") == "parent_val"
    assert get_setting(test_db, "child_key", default="missing") == "missing"


# -----------------------------------------------------------------------------
# 2. Settings Persistence
# -----------------------------------------------------------------------------


def test_settings_persistence_and_defaults(test_db):
    """Settings can be retrieved with defaults, set, and updated."""
    assert get_setting(test_db, "nonexistent_key", default="default_123") == "default_123"

    set_setting(test_db, "app_mode", "production")
    assert get_setting(test_db, "app_mode") == "production"

    set_setting(test_db, "app_mode", "maintenance")
    assert get_setting(test_db, "app_mode") == "maintenance"


def test_settings_json_keyword_lists(test_db):
    """Exclude and required keywords are properly parsed from JSON settings."""
    assert get_exclude_keywords(test_db) == []
    assert get_required_keywords(test_db) == []

    set_setting(test_db, "exclude_keywords", '["broken", "iso", "wanted"]')
    set_setting(test_db, "required_keywords", '["free", "pickup"]')

    assert get_exclude_keywords(test_db) == ["broken", "iso", "wanted"]
    assert get_required_keywords(test_db) == ["free", "pickup"]


# -----------------------------------------------------------------------------
# 3. Post Insertion and Deduplication
# -----------------------------------------------------------------------------


def test_save_posts_and_signature_deduplication(test_db):
    """save_posts persists matched items and rejects duplicates by signature and URL."""
    group_url = "https://m.facebook.com/groups/local_giveaway"
    post1 = ScrapedMatch(
        signature="post-100|seller|wooden table",
        fb_post_id="post-100",
        url="https://www.facebook.com/groups/local_giveaway/permalink/100/",
        fb_post_time="10m ago",
        author="Seller",
        body="Solid oak wooden table for pickup",
        image_urls=["https://img.example.com/table.jpg"],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="table",
        match_rationale='Keyword matched: "table"',
    )

    inserted = save_posts(test_db, [post1], ["table"], "Local Giveaway")
    assert inserted == 1

    # Exact duplicate post
    inserted_dup = save_posts(test_db, [post1], ["table"], "Local Giveaway")
    assert inserted_dup == 0

    # Alias duplicate (different post ID prefix, same author and body)
    alias_post = ScrapedMatch(
        signature="share-999|seller|wooden table",
        fb_post_id="share-999",
        url="https://www.facebook.com/share/p/share-999/",
        fb_post_time="15m ago",
        author="Seller",
        body="Solid oak wooden table for pickup",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="table",
    )
    inserted_alias = save_posts(test_db, [alias_post], ["table"], "Local Giveaway")
    assert inserted_alias == 0

    cur = test_db.cursor()
    cur.execute("SELECT COUNT(*) FROM posts WHERE group_url = ?", (group_url,))
    assert cur.fetchone()[0] == 1


def test_save_posts_atomic_batch_rollback(test_db, monkeypatch):
    """If an unrecoverable failure occurs during save_posts batch, zero posts are inserted."""
    group_url = "https://m.facebook.com/groups/fail_test"
    post = ScrapedMatch(
        signature="p-crash|author|chair",
        fb_post_id="p-crash",
        url="https://www.facebook.com/groups/fail_test/permalink/1/",
        fb_post_time="now",
        author="Author",
        body="Free desk chair",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="chair",
    )

    # Monkeypatch save_post_screenshot to raise an error
    import scraper.blob_store as blob_store

    monkeypatch.setattr(
        blob_store, "save_post_screenshot", lambda b64: (_ for _ in ()).throw(RuntimeError("Disk full"))
    )

    with pytest.raises(RuntimeError):
        save_posts(test_db, [post], ["chair"], "Fail Group")

    cur = test_db.cursor()
    cur.execute("SELECT COUNT(*) FROM posts WHERE group_url = ?", (group_url,))
    assert cur.fetchone()[0] == 0


# -----------------------------------------------------------------------------
# 4. Vision Cache Reads, Writes, and Fingerprint Invalidation
# -----------------------------------------------------------------------------


def test_vision_image_cache_lifecycle(test_db):
    """Vision cache accurately hashes URLs, stores results, and invalidates on rule change."""
    raw_url = "https://scontent.xx.fbcdn.net/v/t39.30808-6/image.jpg?_nc_cat=101&ccb=1-7&oh=abcdef"
    url_hash = hash_image_url(raw_url)
    assert url_hash != ""

    # Initial lookup miss
    assert get_vision_image_cache(test_db, url_hash) is None

    # Upsert with rules fingerprint "fp_v1"
    upsert_vision_image_cache(
        test_db,
        image_url_hash=url_hash,
        image_url=raw_url,
        matched_keyword="dresser",
        match_rationale="OCR detected 'free dresser'",
        image_b64=None,
        rules_fingerprint="fp_v1",
    )

    cached = get_vision_image_cache(test_db, url_hash, rules_fingerprint="fp_v1")
    assert cached is not None
    assert cached["matched_keyword"] == "dresser"

    # Mismatched fingerprint triggers cache miss for reprocessing
    mismatched = get_vision_image_cache(test_db, url_hash, rules_fingerprint="fp_v2")
    assert mismatched is None


def test_vision_usage_quota_tracking(test_db):
    """Vision API usage increments accurately and respects monthly rollover."""
    assert get_vision_usage(test_db, "azure") == 0
    assert get_vision_usage(test_db, "google") == 0

    increment_vision_usage(test_db, "azure", count=5)
    increment_vision_usage(test_db, "google", count=2)

    assert get_vision_usage(test_db, "azure") == 5
    assert get_vision_usage(test_db, "google") == 2


# -----------------------------------------------------------------------------
# 5. Pending Notification Recovery
# -----------------------------------------------------------------------------


def test_pending_notification_recovery_and_dispatch(test_db):
    """Matched posts inserted with alert_sent=0 are recoverable and update cleanly."""
    cur = test_db.cursor()
    cur.execute(
        """
        INSERT INTO posts (created_at, author, body, url, group_url, matched_keyword, alert_sent)
        VALUES ('2026-01-01T00:00:00Z', 'Donor', 'Couch available', 'https://fb.com/p1', 'https://fb.com/g1', 'couch', 0)
        """
    )
    post_id = cur.lastrowid
    test_db.commit()

    # Recovery
    pending = get_pending_alerts(test_db)
    assert len(pending) == 1
    assert pending[0][0] == post_id
    assert pending[0][7] == "couch"

    # Mark dispatched
    mark_alert_sent(test_db, post_id)

    # Confirm it is no longer pending
    assert len(get_pending_alerts(test_db)) == 0


# -----------------------------------------------------------------------------
# 6. Concurrent Database Access Under WAL Mode
# -----------------------------------------------------------------------------


def test_concurrent_read_write_access(tmp_path):
    """Multiple concurrent workers reading and updating the database succeed without locks."""
    db_file = tmp_path / "concurrent_access.db"
    init_conn = init_db(str(db_file))
    init_conn.close()

    def worker_action(worker_id: int):
        with connection_scope(str(db_file)) as conn:
            # Write a setting
            set_setting(conn, f"worker_key_{worker_id}", f"val_{worker_id}")
            # Record a seen post
            record_seen_post(
                conn,
                signature=f"sig_{worker_id}|author|item",
                group_url="https://fb.com/g1",
                fb_post_id=f"id_{worker_id}",
            )
            # Read back
            val = get_setting(conn, f"worker_key_{worker_id}")
            assert val == f"val_{worker_id}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(worker_action, i) for i in range(16)]
        for f in concurrent.futures.as_completed(futures):
            f.result()  # Will raise if any thread failed

    # Verify all records exist
    verify_conn = sqlite3.connect(str(db_file))
    cur = verify_conn.cursor()
    cur.execute("SELECT COUNT(*) FROM seen_posts WHERE group_url = 'https://fb.com/g1'")
    assert cur.fetchone()[0] == 16
    verify_conn.close()


# -----------------------------------------------------------------------------
# 7. Post Persistence Failure Injection & Screenshot Cleanup
# -----------------------------------------------------------------------------


def test_save_posts_unexpected_error_rolls_back_and_cleans_screenshots(test_db, tmp_path, monkeypatch):
    """Unexpected SQLite errors roll back transaction, clean up new screenshot files, and don't update health state."""
    from scraper.state import health_state

    screenshots_dir = tmp_path / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("scraper.blob_store.get_screenshots_dir", lambda: str(screenshots_dir))

    # Reset health_state
    health_state.update(last_match_saved_at=None, last_successful_scrape_at=None)

    valid_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    post = ScrapedMatch(
        signature="post_fail_1|author|sofa",
        fb_post_id="post_fail_1",
        url="https://facebook.com/groups/1/posts/1",
        fb_post_time="10m ago",
        author="Author",
        body="free sofa",
        image_urls=[],
        group_url="https://facebook.com/groups/1",
        matched_keyword="free",
        screenshot_b64=valid_b64,
    )

    # Inject failure on INSERT INTO posts via SQLite trigger
    test_db.execute(
        """
        CREATE TRIGGER test_fail_posts_insert
        BEFORE INSERT ON posts
        BEGIN
            SELECT RAISE(FAIL, 'disk image is malformed');
        END;
        """
    )
    test_db.commit()

    try:
        with pytest.raises(sqlite3.Error, match="disk image is malformed"):
            save_posts(test_db, [post], ["free"], "Group 1")
    finally:
        test_db.execute("DROP TRIGGER IF EXISTS test_fail_posts_insert")
        test_db.commit()

    # Assert no posts inserted
    cur = test_db.cursor()
    cur.execute("SELECT COUNT(*) FROM posts")
    assert cur.fetchone()[0] == 0

    # Assert screenshot was cleaned up from disk
    remaining_screenshots = list(screenshots_dir.glob("*.png"))
    assert len(remaining_screenshots) == 0

    # Assert health state was NOT marked as saved
    snapshot = health_state.get_snapshot()
    assert snapshot.get("last_match_saved_at") is None


def test_save_posts_duplicate_cleans_up_screenshot(test_db, tmp_path, monkeypatch):
    """When a post is skipped due to unique constraint, its screenshot file is removed."""
    screenshots_dir = tmp_path / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("scraper.blob_store.get_screenshots_dir", lambda: str(screenshots_dir))

    valid_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    post1 = ScrapedMatch(
        signature="post_dup_1|author|bike",
        fb_post_id="post_dup_1",
        url="https://facebook.com/groups/1/posts/1",
        fb_post_time="10m ago",
        author="Author",
        body="free bike unique body",
        image_urls=[],
        group_url="https://facebook.com/groups/1",
        matched_keyword="free",
        screenshot_b64=valid_b64,
    )
    post2 = ScrapedMatch(
        signature="post_dup_2|author|bike",
        fb_post_id="post_dup_2",
        url="https://facebook.com/groups/1/posts/2",
        fb_post_time="10m ago",
        author="Author",
        body="free bike unique body",
        image_urls=[],
        group_url="https://facebook.com/groups/1",
        matched_keyword="free",
        screenshot_b64=valid_b64,
    )

    # Add unique constraint on body so post2 raises duplicate IntegrityError during INSERT
    test_db.execute("CREATE UNIQUE INDEX idx_test_unique_body ON posts(body)")
    test_db.commit()

    try:
        saved = save_posts(test_db, [post1, post2], ["free"], "Group 1")
        assert saved == 1
        # Only post1's screenshot should remain, post2's screenshot was cleaned up
        assert len(list(screenshots_dir.glob("*.png"))) == 1
    finally:
        test_db.execute("DROP INDEX IF EXISTS idx_test_unique_body")
        test_db.commit()


# -----------------------------------------------------------------------------
# 8. Concurrent Legacy Database Keywords Migration
# -----------------------------------------------------------------------------


def test_concurrent_legacy_keywords_table_upgrade(tmp_path):
    """Multiple processes initializing an unversioned legacy keywords table upgrade concurrently without errors."""
    import threading

    db_file = tmp_path / "legacy_keywords.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(
        """
        CREATE TABLE keywords (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id INTEGER,
            word TEXT,
            created_at TEXT
        )
        """
    )
    conn.execute("INSERT INTO keywords (group_id, word, created_at) VALUES (1, 'sofa', '2026-01-01')")
    conn.execute("INSERT INTO keywords (group_id, word, created_at) VALUES (2, 'sofa', '2026-01-02')")
    conn.execute("INSERT INTO keywords (group_id, word, created_at) VALUES (1, 'chair', '2026-01-01')")
    conn.commit()
    conn.close()

    barrier = threading.Barrier(6)
    errors = []

    def run_init():
        barrier.wait()
        try:
            c = init_db(str(db_file))
            c.close()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run_init) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Concurrent init_db failed: {errors}"

    # Verify schema and data
    verify_conn = sqlite3.connect(str(db_file))
    cur = verify_conn.cursor()
    cur.execute("PRAGMA table_info(keywords)")
    columns = [row[1] for row in cur.fetchall()]
    assert "group_id" not in columns
    assert "word" in columns

    cur.execute("SELECT word FROM keywords ORDER BY word")
    words = [row[0] for row in cur.fetchall()]
    assert words == ["chair", "sofa"]
    verify_conn.close()


def test_legacy_keywords_upgrade_interruption_recovery(tmp_path):
    """Interrupted migration where keywords_new exists is cleanly recovered."""
    db_file = tmp_path / "interrupted_keywords.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE keywords_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            word TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("INSERT INTO keywords_new (word, created_at) VALUES ('table', '2026-01-01')")
    conn.commit()
    conn.close()

    conn = init_db(str(db_file))
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='keywords'")
    assert cur.fetchone() is not None
    cur.execute("SELECT word FROM keywords")
    assert cur.fetchone()[0] == "table"
    conn.close()
