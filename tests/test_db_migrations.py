"""Unit tests for the scraper/db_migrations.py migration runner.

Tests cover:
- Fresh database initialization
- Upgrading a database with existing data
- Re-running migrations (idempotency)
- Concurrent initialization across multiple workers/threads
- Interrupted migrations (transactional atomicity / rollback)
- Migrations with SQL errors (visible and actionable exceptions)
- Legacy / partially upgraded databases containing existing columns
"""

import sqlite3
import threading

import pytest

from scraper.config import override_settings
import scraper.db_migrations as db_migrations
from scraper.db_migrations import (
    MigrationError,
    _discover_migrations,
    run_migrations,
)


def test_discover_migrations_returns_sorted_versions():
    migrations = _discover_migrations()
    assert len(migrations) >= 4
    versions = [m[0] for m in migrations]
    assert versions == sorted(versions)
    assert len(versions) == len(set(versions)), "migration versions must be unique"


def test_run_migrations_on_fresh_database_creates_all_tables_and_records_them(tmp_path):
    db_file = tmp_path / "fresh.db"
    conn = sqlite3.connect(str(db_file))
    run_migrations(conn)

    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in cur.fetchall()}
    for expected in (
        "posts",
        "groups",
        "keywords",
        "settings",
        "vision_image_events",
        "vision_image_cache",
        "seen_posts",
        "post_processing_logs",
        "login_debug_bundles",
        "schema_migrations",
    ):
        assert expected in tables, f"expected table {expected!r} to exist after run_migrations()"

    applied_versions = {row[0] for row in cur.execute("SELECT version FROM schema_migrations")}
    discovered_versions = {m[0] for m in _discover_migrations()}
    assert applied_versions == discovered_versions
    conn.close()


def test_run_migrations_is_idempotent(tmp_path):
    db_file = tmp_path / "idempotent.db"
    conn = sqlite3.connect(str(db_file))
    run_migrations(conn)
    run_migrations(conn)  # must not raise
    run_migrations(conn)  # a third time, fast no-op

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM schema_migrations")
    count_after_thrice = cur.fetchone()[0]
    discovered_count = len(_discover_migrations())
    assert count_after_thrice == discovered_count
    conn.close()


def test_run_migrations_upgrades_database_with_existing_data(tmp_path):
    """Upgrading an older schema containing real user data must preserve all rows."""
    db_file = tmp_path / "existing_data.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE posts (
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
    conn.execute(
        """
        CREATE TABLE groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    # Insert existing rows
    conn.execute(
        "INSERT INTO posts (created_at, author, body, url, group_url, matched_keyword) "
        "VALUES ('2026-01-01T00:00:00', 'Alice', 'Vintage Desk for sale', 'https://fb.com/p1', 'https://fb.com/g1', 'desk')"
    )
    conn.execute(
        "INSERT INTO groups (name, url, created_at) VALUES ('Free Stuff', 'https://fb.com/g1', '2026-01-01T00:00:00')"
    )
    conn.commit()

    run_migrations(conn)

    cur = conn.cursor()
    # Confirm existing rows are completely preserved
    cur.execute("SELECT author, body, matched_keyword FROM posts WHERE id = 1")
    post = cur.fetchone()
    assert post == ("Alice", "Vintage Desk for sale", "desk")

    cur.execute("SELECT name, url FROM groups WHERE id = 1")
    group = cur.fetchone()
    assert group == ("Free Stuff", "https://fb.com/g1")

    # Confirm newly migrated columns and tables exist
    cur.execute("PRAGMA table_info(posts)")
    columns = {row[1] for row in cur.fetchall()}
    assert "screenshot_path" in columns
    assert "link_status" in columns
    assert "link_source" in columns
    assert "link_error" in columns

    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in cur.fetchall()}
    for expected in ("seen_posts", "post_processing_logs", "login_debug_bundles", "vision_image_cache"):
        assert expected in tables

    conn.close()


def test_init_db_backfills_screenshot_and_link_valid_columns_on_legacy_posts_table(tmp_path):
    """CREATE TABLE IF NOT EXISTS (used by the 0001 migration) cannot add
    columns to a posts table that already exists but predates them, so
    init_db() keeps a defensive ALTER TABLE backfill for exactly this case.
    """
    import scraper.scraper as scr

    db_file = tmp_path / "legacy_posts.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE posts (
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
    conn.close()

    with override_settings(DB_PATH=str(db_file), TARGET_URLS=[], TARGET_URL=None):
        migrated_conn = scr.init_db()
        cur = migrated_conn.cursor()
        cur.execute("PRAGMA table_info(posts)")
        columns = {row[1] for row in cur.fetchall()}
        assert "screenshot" in columns
        assert "link_valid" in columns
        migrated_conn.close()


def test_run_migrations_applies_new_migration_added_after_bootstrap(tmp_path, monkeypatch):
    """Simulate the realistic lifecycle: bootstrap an already-migrated
    database, then introduce one new migration file and confirm only that
    new one gets applied on the next run.
    """
    db_file = tmp_path / "grows.db"
    conn = sqlite3.connect(str(db_file))
    run_migrations(conn)

    fake_migrations_dir = tmp_path / "fake_migrations"
    fake_migrations_dir.mkdir()
    existing = _discover_migrations()
    next_version = max(v for v, _, _ in existing) + 1
    (fake_migrations_dir / f"{next_version:04d}_add_marker_table.sql").write_text(
        "CREATE TABLE marker (id INTEGER PRIMARY KEY);"
    )

    monkeypatch.setattr(db_migrations, "MIGRATIONS_DIR", fake_migrations_dir)
    run_migrations(conn)

    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='marker'")
    assert cur.fetchone() is not None

    cur.execute("SELECT version FROM schema_migrations WHERE version = ?", (next_version,))
    assert cur.fetchone() is not None
    conn.close()


def test_run_migrations_concurrent_initialization(tmp_path, monkeypatch):
    """Simulate multiple processes (web + worker) starting concurrently and
    calling run_migrations() on the same database file at the exact same moment.

    Includes non-idempotent ALTER TABLE migrations to verify that processes do
    not race or crash with duplicate column errors.
    """
    db_file = tmp_path / "concurrent.db"

    # Define custom migrations including non-idempotent ALTER TABLE statements
    test_migrations = [
        (1001, "create_base", "CREATE TABLE IF NOT EXISTS test_items (id INTEGER PRIMARY KEY);"),
        (1002, "add_col_a", "ALTER TABLE test_items ADD COLUMN col_a TEXT;"),
        (1003, "add_col_b", "ALTER TABLE test_items ADD COLUMN col_b TEXT;"),
        (1004, "create_idx", "CREATE INDEX IF NOT EXISTS idx_test_items_col_a ON test_items(col_a);"),
    ]
    monkeypatch.setattr(db_migrations, "_discover_migrations", lambda: test_migrations)

    barrier = threading.Barrier(6)
    errors: list[Exception] = []

    def run_worker():
        barrier.wait()
        try:
            conn = sqlite3.connect(str(db_file), timeout=30.0, check_same_thread=False)
            conn.execute("PRAGMA busy_timeout = 30000")
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.OperationalError:
                pass
            run_migrations(conn)
            conn.close()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Concurrent workers encountered errors: {errors}"

    # Verify database final state
    verify_conn = sqlite3.connect(str(db_file))
    cur = verify_conn.cursor()

    cur.execute("SELECT COUNT(*) FROM schema_migrations")
    assert cur.fetchone()[0] == len(test_migrations)

    cur.execute("PRAGMA table_info(test_items)")
    cols = {row[1] for row in cur.fetchall()}
    assert cols == {"id", "col_a", "col_b"}

    verify_conn.close()


def test_run_migrations_interrupted_migration_rolls_back_atomically(tmp_path, monkeypatch):
    """A migration that fails midway must roll back completely:
    statements executed prior to the error in that migration must NOT be persisted,
    and schema_migrations must NOT record the version.
    """
    db_file = tmp_path / "interrupted.db"
    conn = sqlite3.connect(str(db_file))

    # Migration 2001 succeeds; Migration 2002 creates a canary table then fails on statement 2
    failing_migrations = [
        (2001, "m1_ok", "CREATE TABLE ok_table (id INTEGER PRIMARY KEY);"),
        (
            2002,
            "m2_failing",
            "CREATE TABLE canary_table (id INTEGER PRIMARY KEY);\nINVALID SQL SYNTAX HERE;",
        ),
    ]
    monkeypatch.setattr(db_migrations, "_discover_migrations", lambda: failing_migrations)

    with pytest.raises(MigrationError) as exc_info:
        run_migrations(conn)

    assert exc_info.value.version == 2002
    assert "INVALID SQL SYNTAX HERE" in str(exc_info.value)

    # Verify that ok_table exists and is recorded
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='ok_table'")
    assert cur.fetchone() is not None

    cur.execute("SELECT version FROM schema_migrations WHERE version = 2001")
    assert cur.fetchone() is not None

    # CRITICAL: Verify canary_table does NOT exist (was rolled back atomically!)
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='canary_table'")
    assert cur.fetchone() is None, "Partial DDL from failed migration must be rolled back"

    cur.execute("SELECT version FROM schema_migrations WHERE version = 2002")
    assert cur.fetchone() is None, "Failed migration must not be recorded as applied"

    # Now fix the migration and confirm it successfully applies
    fixed_migrations = [
        (2001, "m1_ok", "CREATE TABLE ok_table (id INTEGER PRIMARY KEY);"),
        (2002, "m2_fixed", "CREATE TABLE canary_table (id INTEGER PRIMARY KEY);"),
    ]
    monkeypatch.setattr(db_migrations, "_discover_migrations", lambda: fixed_migrations)

    run_migrations(conn)

    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='canary_table'")
    assert cur.fetchone() is not None
    cur.execute("SELECT version FROM schema_migrations WHERE version = 2002")
    assert cur.fetchone() is not None

    conn.close()


def test_run_migrations_sql_error_is_visible_and_actionable(tmp_path, monkeypatch):
    """SQL errors must raise MigrationError with the exact statement and version."""
    db_file = tmp_path / "sql_err.db"
    conn = sqlite3.connect(str(db_file))

    broken_migration = [
        (3001, "alter_nonexistent", "ALTER TABLE nonexistent_table ADD COLUMN foo TEXT;"),
    ]
    monkeypatch.setattr(db_migrations, "_discover_migrations", lambda: broken_migration)

    with pytest.raises(MigrationError) as exc_info:
        run_migrations(conn)

    err = exc_info.value
    assert err.version == 3001
    assert err.name == "alter_nonexistent"
    assert "ALTER TABLE nonexistent_table" in err.statement
    assert "no such table: nonexistent_table" in str(err.original_error)

    # Ensure schema_migrations has no record of 3001
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = 3001")
    assert cur.fetchone()[0] == 0
    conn.close()


def test_run_migrations_handles_legacy_columns_without_duplicate_error(tmp_path, monkeypatch):
    """If a database already has columns from manual ALTER TABLEs or an interrupted
    legacy run, running migrations with ALTER TABLE must safely skip the redundant
    column creation without failing on 'duplicate column name'.
    """
    db_file = tmp_path / "legacy_cols.db"
    conn = sqlite3.connect(str(db_file))

    # Pre-create table with existing column 'screenshot_path'
    conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, created_at TEXT, screenshot_path TEXT);")
    conn.commit()

    migrations_with_alter = [
        (4001, "add_screenshot_path", "ALTER TABLE posts ADD COLUMN screenshot_path TEXT;"),
        (4002, "add_new_col", "ALTER TABLE posts ADD COLUMN new_col TEXT;"),
    ]
    monkeypatch.setattr(db_migrations, "_discover_migrations", lambda: migrations_with_alter)

    # Must not raise sqlite3.OperationalError: duplicate column name
    run_migrations(conn)

    cur = conn.cursor()
    cur.execute("PRAGMA table_info(posts)")
    cols = {row[1] for row in cur.fetchall()}
    assert cols == {"id", "created_at", "screenshot_path", "new_col"}

    cur.execute("SELECT version FROM schema_migrations ORDER BY version")
    assert [row[0] for row in cur.fetchall()] == [4001, 4002]
    conn.close()


def test_run_migrations_multiprocess_concurrency(tmp_path):
    """Simulate separate OS processes (e.g. uvicorn web process and worker.py)
    starting simultaneously and racing to initialize the same SQLite database file.
    """
    import os
    import subprocess
    import sys

    db_file = tmp_path / "proc_race.db"

    worker_code = f"""
import sqlite3
from scraper.db_migrations import run_migrations
conn = sqlite3.connect("{db_file}")
conn.execute("PRAGMA busy_timeout = 30000")
try:
    conn.execute("PRAGMA journal_mode = WAL")
except sqlite3.OperationalError:
    pass
run_migrations(conn)
conn.close()
"""

    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code],
            env=dict(os.environ, PYTHONPATH="."),
        )
        for _ in range(4)
    ]
    exit_codes = [p.wait(timeout=30) for p in procs]
    assert all(code == 0 for code in exit_codes), f"Non-zero exit codes in concurrent processes: {exit_codes}"

    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM schema_migrations")
    assert cur.fetchone()[0] == len(_discover_migrations())
    conn.close()
