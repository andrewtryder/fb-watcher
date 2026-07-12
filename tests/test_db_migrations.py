"""Unit tests for the scraper/db_migrations.py migration runner, independent
of the rest of init_db()'s legacy data-fixup logic (those are covered by
tests/test_scraper.py::test_signature_db_migration and friends).
"""
import sqlite3

from scraper.config import override_settings
from scraper.db_migrations import (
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
        "posts", "groups", "keywords", "settings",
        "vision_image_events", "vision_image_cache", "seen_posts",
        "post_processing_logs", "login_debug_bundles", "schema_migrations",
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
    run_migrations(conn)  # must not raise (e.g. re-running "CREATE TABLE" or re-inserting a version row)

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM schema_migrations")
    count_after_twice = cur.fetchone()[0]
    discovered_count = len(_discover_migrations())
    assert count_after_twice == discovered_count
    conn.close()


def test_run_migrations_against_pre_existing_partial_database_fills_in_missing_tables(tmp_path):
    """A database that already has a `posts` table matching this project's
    real historical baseline (created by the old hand-rolled init_db(),
    before schema_migrations or the screenshot/link_valid columns existed)
    but not the other tables should end up with everything created, since
    every current migration is an idempotent CREATE ... IF NOT EXISTS.
    """
    db_file = tmp_path / "legacy.db"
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
    assert not any(
        row[0] == "schema_migrations"
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    )

    run_migrations(conn)

    cur = conn.cursor()
    # The pre-existing posts table is untouched by the no-op CREATE TABLE IF
    # NOT EXISTS (the screenshot/link_valid columns are not retroactively
    # added by it -- this matches the real production database, which
    # already has them from having run the old init_db() code for a long
    # time before this migration system existed). screenshot_path *is*
    # added because migration 0005 uses an explicit ALTER TABLE rather than
    # relying on CREATE TABLE IF NOT EXISTS.
    cur.execute("PRAGMA table_info(posts)")
    columns = {row[1] for row in cur.fetchall()}
    assert columns == {
        "id", "created_at", "author", "body", "url", "image_urls", "fb_post_id",
        "fb_post_time", "signature", "group_url", "matched_keyword", "alert_sent",
        "screenshot_path", "link_status", "link_source", "link_error",
    }

    # ...but every other table this baseline defines gets created since they
    # didn't exist yet.
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in cur.fetchall()}
    for expected in ("groups", "keywords", "settings", "seen_posts", "post_processing_logs"):
        assert expected in tables

    applied_versions = {row[0] for row in cur.execute("SELECT version FROM schema_migrations")}
    discovered_versions = {m[0] for m in _discover_migrations()}
    assert applied_versions == discovered_versions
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
    import scraper.db_migrations as db_migrations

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


def test_run_migrations_tolerates_concurrent_application_by_another_process(tmp_path, monkeypatch):
    """Simulate the two-process (web + worker) startup race: both call
    init_db() -> run_migrations() around the same time. If another
    process's connection applies a migration between this connection's
    SELECT and INSERT, the resulting IntegrityError must be treated as a
    benign "already applied concurrently" case rather than a hard failure
    (every migration's DDL is idempotent, so re-running the script body is
    harmless; only the bookkeeping INSERT can legitimately conflict).
    """
    import scraper.db_migrations as db_migrations

    db_file = tmp_path / "race.db"

    version, name, sql = 9999, "race_marker", "CREATE TABLE IF NOT EXISTS race_marker (id INTEGER PRIMARY KEY);"
    monkeypatch.setattr(db_migrations, "_discover_migrations", lambda: [(version, name, sql)])

    class RaceSimulatingConnection(sqlite3.Connection):
        """A Connection subclass whose executescript() simulates another
        process's connection winning the race and committing this
        migration's bookkeeping row first, just before our own script runs
        (sqlite3.Connection can't be monkeypatched directly -- it's a
        C-implemented type -- so subclassing via connect(factory=...) is
        the way to intercept a single call)."""

        def executescript(self, script):
            other_conn = sqlite3.connect(str(db_file))
            other_conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
            )
            other_conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, "2026-01-01T00:00:00Z"),
            )
            other_conn.commit()
            other_conn.close()
            return super().executescript(script)

    conn = sqlite3.connect(str(db_file), factory=RaceSimulatingConnection)

    run_migrations(conn)  # must not raise

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = ?", (version,))
    assert cur.fetchone()[0] == 1
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='race_marker'")
    assert cur.fetchone() is not None
    conn.close()
