# scraper/db_connection.py
"""Connection management, transaction scoping, and database initialization for SQLite."""

from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Generator

from scraper.db_migrations import run_migrations
from scraper.logging import log


def get_db_path() -> str:
    """Return the absolute or configured path to the SQLite database file."""
    from scraper.config import get_settings

    return get_settings().DB_PATH


def get_target_urls() -> list[str]:
    """Return the configured target Facebook group URLs."""
    from scraper.config import get_settings

    return get_settings().TARGET_URLS


def get_keywords() -> list[str]:
    """Return the configured bootstrap keywords."""
    from scraper.config import get_settings

    return get_settings().KEYWORDS


def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    """Configure connection pragmas for WAL mode, foreign keys, and busy timeout."""
    # Set busy_timeout first so SQLite waits internally instead of raising
    # "database is locked" immediately when multiple processes contend.
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass


def get_connection(
    db_path: str | None = None,
    row_factory: type | None = None,
) -> sqlite3.Connection:
    """Open and configure a new SQLite connection."""
    target_path = db_path or get_db_path()
    Path(target_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target_path, check_same_thread=False)
    configure_sqlite_connection(conn)
    if row_factory is not None:
        conn.row_factory = row_factory
    return conn


@contextmanager
def connection_scope(
    db_path: str | None = None,
    row_factory: type | None = None,
) -> Generator[sqlite3.Connection, None, None]:
    """Context manager for opening and deterministically closing a database connection."""
    conn = get_connection(db_path=db_path, row_factory=row_factory)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(
    conn: sqlite3.Connection,
    immediate: bool = True,
) -> Generator[sqlite3.Connection, None, None]:
    """Context manager for explicit SQLite transactions with automatic commit/rollback.

    If a transaction is already active on the connection, a nested SAVEPOINT is used
    to ensure child rollback does not corrupt parent transaction state.
    """
    if conn.in_transaction:
        savepoint_name = f"sp_{os.urandom(4).hex()}"
        conn.execute(f"SAVEPOINT {savepoint_name}")
        try:
            yield conn
            conn.execute(f"RELEASE SAVEPOINT {savepoint_name}")
        except Exception:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name}")
            raise
    else:
        begin_stmt = "BEGIN IMMEDIATE" if immediate else "BEGIN DEFERRED"
        conn.execute(begin_stmt)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def _migrate_legacy_keywords_table(conn: sqlite3.Connection, timeout_seconds: float = 30.0) -> None:
    """Safely migrate legacy keywords table schema (dropping group_id) using an atomic transaction.

    Safety:
    - Atomicity: Uses a shadow table keywords_new + DROP + RENAME inside BEGIN IMMEDIATE.
    - Concurrency: Retries on transient busy locks so multiple processes don't crash.
    - Recoverability: Detects interrupted migrations where keywords_new exists and recovers.
    - Idempotency: Exits cleanly if group_id is already absent.
    """
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            with transaction(conn, immediate=True):
                cur = conn.cursor()
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('keywords', 'keywords_new')"
                )
                tables = {row[0] for row in cur.fetchall()}

                # Recovery case: interrupted after DROP keywords, before RENAME keywords_new
                if "keywords" not in tables and "keywords_new" in tables:
                    log("[db] Recovering interrupted keywords migration: renaming keywords_new to keywords...")
                    cur.execute("ALTER TABLE keywords_new RENAME TO keywords")
                    return

                if "keywords" not in tables:
                    return

                # Recovery case: interrupted while keywords_new still exists alongside keywords
                if "keywords_new" in tables:
                    log("[db] Recovering interrupted keywords migration: merging keywords_new into keywords...")
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO keywords (word, created_at)
                        SELECT lower(trim(word)), MIN(created_at)
                        FROM keywords_new
                        WHERE word IS NOT NULL AND trim(word) != ''
                        GROUP BY lower(trim(word))
                        """
                    )
                    cur.execute("DROP TABLE keywords_new")

                cur.execute("PRAGMA table_info(keywords)")
                columns = [row[1] for row in cur.fetchall()]
                if "group_id" not in columns:
                    return

                log("[db] Migrating keywords table structure to drop group_id (global keywords)...")
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS keywords_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        word TEXT UNIQUE NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    INSERT OR IGNORE INTO keywords_new (word, created_at)
                    SELECT lower(trim(word)), MIN(created_at)
                    FROM keywords
                    WHERE word IS NOT NULL AND trim(word) != ''
                    GROUP BY lower(trim(word))
                    """
                )
                cur.execute("DROP TABLE keywords")
                cur.execute("ALTER TABLE keywords_new RENAME TO keywords")
                log("[db] Successfully migrated keywords table to global schema")
            return
        except sqlite3.OperationalError as e:
            err_msg = str(e).lower()
            if ("locked" in err_msg or "busy" in err_msg) and time.monotonic() < deadline:
                time.sleep(0.05)
                continue
            log(f"[db] Failed during keywords table migration: {e}")
            raise


def init_db(db_path: str | None = None) -> sqlite3.Connection:
    """Initialize the SQLite database, applying migrations and defensive legacy fixups."""
    import scraper.db as db_mod
    from scraper.db_settings import seed_default_settings

    target_path = db_path or db_mod.get_db_path()
    Path(target_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target_path, check_same_thread=False)
    configure_sqlite_connection(conn)
    cur = conn.cursor()

    # 1. Apply versioned schema migrations
    run_migrations(conn)

    # 2. Safety net for pre-migration legacy databases missing posts columns
    try:
        cur.execute("PRAGMA table_info(posts)")
        existing_posts_cols = {row[1].lower() for row in cur.fetchall()}
    except sqlite3.Error:
        existing_posts_cols = set()

    for col_name, col_type in [
        ("group_url", "TEXT"),
        ("matched_keyword", "TEXT"),
        ("alert_sent", "INTEGER DEFAULT 0"),
        ("screenshot", "TEXT"),
        ("link_valid", "INTEGER"),
        ("link_status", "TEXT"),
        ("link_source", "TEXT"),
        ("link_error", "TEXT"),
    ]:
        if col_name.lower() not in existing_posts_cols:
            try:
                cur.execute(f"ALTER TABLE posts ADD COLUMN {col_name} {col_type}")
                conn.commit()
                existing_posts_cols.add(col_name.lower())
                log(f"[db] Added {col_name} column to existing database")
            except sqlite3.OperationalError:
                pass

    # 3. Data fixup: migrate legacy keywords table structure if needed
    _migrate_legacy_keywords_table(conn)

    # 4. Data fixup: remove plaintext smtp_password if stored previously
    try:
        cur.execute("DELETE FROM settings WHERE key = 'smtp_password'")
        conn.commit()
    except sqlite3.Error as migration_err:
        log(f"[db] Failed during settings table migration (smtp_password deletion): {migration_err}")

    # 5. Seed initial groups from TARGET_URLS environment variable if empty
    target_urls = db_mod.get_target_urls()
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
                        (name, clean_url, now_str),
                    )
                    log(f"[db] Seeded initial group: '{name}' ({clean_url})")
                except sqlite3.Error as seed_err:
                    log(f"[db] Error seeding group '{clean_url}': {seed_err}")
            conn.commit()
    except sqlite3.Error as migration_err:
        log(f"[db] Failed during group table seeding: {migration_err}")

    # 6. Data fixup: migrate post signatures to time-agnostic format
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

    # 7. Seed initial keywords from KEYWORDS environment variable if empty
    keywords = db_mod.get_keywords()
    try:
        cur.execute("SELECT COUNT(*) FROM keywords")
        if cur.fetchone()[0] == 0 and keywords:
            log("[db] Seeding initial keywords from KEYWORDS environment variable (legacy bootstrap)...")
            now_str = dt.datetime.now(dt.UTC).isoformat()
            for word in keywords:
                cur.execute(
                    "INSERT OR IGNORE INTO keywords (word, created_at) VALUES (?, ?)",
                    (word.strip().lower(), now_str),
                )
            conn.commit()
    except sqlite3.Error as err:
        log(f"[db] Failed during keywords table seeding: {err}")

    seed_default_settings(conn)
    return conn
