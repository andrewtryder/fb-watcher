# scraper/db_migrations.py
"""A transactional, concurrency-safe SQL migration runner for SQLite.

Migrations live as plain .sql files under scraper/migrations/, named
`NNNN_description.sql` (four-digit, monotonically increasing version prefix).
Applied versions are tracked in a `schema_migrations` table so each file runs
at most once per database, ever.

Reliability guarantees:
1. Transactional atomicity:
   Each migration's SQL statements and its corresponding record in
   `schema_migrations` are executed within an explicit BEGIN IMMEDIATE ...
   COMMIT transaction. If any statement or interruption fails, the entire
   migration is rolled back cleanly. Partial migrations are impossible.
2. Concurrency safety:
   The web (app/main.py) and scraper worker (worker.py) processes both call
   init_db() -> run_migrations() at startup. By using SQLite's BEGIN IMMEDIATE
   transaction lock, only one process applies a given migration at a time.
   Concurrent processes wait on SQLite's lock manager; upon acquiring the lock,
   they verify whether the migration was already applied by the concurrent
   process, skipping safely without racing or crashing.
3. Idempotent DDL / Legacy schema protection:
   SQLite does not support `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`.
   The runner checks PRAGMA table_info before applying ALTER TABLE ADD COLUMN
   statements, skipping them cleanly if the column already exists (e.g. from
   pre-migration legacy databases or interrupted legacy runs).
4. Visible failures:
   Any failure during a migration raises a descriptive MigrationError detailing
   the version, file name, failed statement, and underlying SQLite error,
   ensuring failures are actionable and never silently swallowed.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import random
import re
import sqlite3
import threading
import time

from scraper.logging import log

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_FILENAME_RE = re.compile(r"^(\d+)_(.+)\.sql$")
_ALTER_ADD_COLUMN_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+([\"`\[]?\w+[\"`\]]?)\s+ADD(?:\s+COLUMN)?\s+([\"`\[]?\w+[\"`\]]?)",
    re.IGNORECASE,
)


class MigrationError(RuntimeError, sqlite3.Error):
    """Raised when a database migration fails."""

    def __init__(self, version: int, name: str, statement: str, original_error: Exception):
        self.version = version
        self.name = name
        self.statement = statement
        self.original_error = original_error
        super().__init__(
            f"Migration {version:04d}_{name} failed while executing statement:\n"
            f"  {statement.strip()}\n"
            f"Error: {original_error}"
        )


def _discover_migrations() -> list[tuple[int, str, str]]:
    """Return (version, name, sql) tuples sorted by version."""
    migrations = []
    if not MIGRATIONS_DIR.is_dir():
        return migrations
    for path in MIGRATIONS_DIR.glob("*.sql"):
        match = _MIGRATION_FILENAME_RE.match(path.name)
        if not match:
            continue
        version = int(match.group(1))
        name = match.group(2)
        migrations.append((version, name, path.read_text()))
    migrations.sort(key=lambda m: m[0])
    return migrations


def _split_sql_statements(script: str) -> list[str]:
    """Split a SQL script into individual executable statements.

    Uses sqlite3.complete_statement to correctly recognize statement boundaries
    while respecting quotes, strings, and comments.
    """
    statements: list[str] = []
    current: list[str] = []
    for line in script.splitlines(keepends=True):
        current.append(line)
        candidate = "".join(current).strip()
        if candidate and sqlite3.complete_statement(candidate):
            statements.append(candidate)
            current = []

    remainder = "".join(current).strip()
    if remainder:
        stripped = re.sub(r"--.*$", "", remainder, flags=re.MULTILINE)
        stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.DOTALL)
        if stripped.strip():
            raise ValueError(f"Incomplete trailing SQL statement: {remainder}")
    return statements


def _table_has_column(conn: sqlite3.Connection, table_name: str, column_name: str) -> bool:
    """Return True if column_name exists on table_name."""
    clean_table = table_name.strip('"`[]')
    clean_col = column_name.strip('"`[]').lower()
    try:
        cur = conn.execute(f"PRAGMA table_info({clean_table})")
        columns = [row[1].lower() for row in cur.fetchall()]
        return clean_col in columns
    except sqlite3.Error:
        return False


def _execute_migration_statement(conn: sqlite3.Connection, stmt: str) -> None:
    """Execute a single migration statement with idempotent column checks."""
    match = _ALTER_ADD_COLUMN_RE.match(stmt)
    if match:
        table_name, col_name = match.group(1), match.group(2)
        if _table_has_column(conn, table_name, col_name):
            log(f"[db] Column '{col_name}' already exists on table '{table_name}'; skipping redundant ALTER TABLE.")
            return

    try:
        conn.execute(stmt)
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e).lower() and match:
            table_name, col_name = match.group(1), match.group(2)
            if _table_has_column(conn, table_name, col_name):
                log(f"[db] Column '{col_name}' already exists on table '{table_name}'; skipping redundant ALTER TABLE.")
                return
        raise


_process_migration_lock = threading.Lock()


def _begin_immediate(conn: sqlite3.Connection, timeout_seconds: float = 30.0) -> None:
    """Acquire a RESERVED write lock via BEGIN IMMEDIATE, retrying if locked or busy."""
    deadline = time.monotonic() + timeout_seconds
    attempt = 0
    while True:
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as e:
            err_msg = str(e).lower()
            if ("locked" in err_msg or "busy" in err_msg) and time.monotonic() < deadline:
                attempt += 1
                sleep_time = min(0.01 * (2 ** min(attempt, 6)), 0.2) + random.uniform(0, 0.05)
                time.sleep(sleep_time)
                continue
            raise


def _fetch_applied_versions_with_retry(conn: sqlite3.Connection, timeout_seconds: float = 30.0) -> set[int]:
    """Read applied versions from schema_migrations with retry against transient DDL locks."""
    deadline = time.monotonic() + timeout_seconds
    attempt = 0
    while True:
        try:
            return {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        except sqlite3.OperationalError as e:
            err_msg = str(e).lower()
            if ("locked" in err_msg or "busy" in err_msg) and time.monotonic() < deadline:
                attempt += 1
                time.sleep(min(0.01 * (2 ** min(attempt, 6)), 0.2) + random.uniform(0, 0.05))
                continue
            raise


def _ensure_schema_migrations_table(conn: sqlite3.Connection) -> None:
    """Ensure the schema_migrations table exists, guarded by an immediate transaction."""
    _begin_immediate(conn)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _apply_migration(conn: sqlite3.Connection, version: int, name: str, sql: str) -> None:
    """Apply a single migration atomically inside a BEGIN IMMEDIATE transaction."""
    _begin_immediate(conn)
    failing_stmt = ""
    try:
        # Check while holding the exclusive write lock if another process already applied it
        cur = conn.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (version,))
        if cur.fetchone() is not None:
            conn.execute("COMMIT")
            log(f"[db] Migration {version:04d}_{name} was already applied by another process; skipping.")
            return

        log(f"[db] Applying migration {version:04d}_{name}...")
        statements = _split_sql_statements(sql)
        for stmt in statements:
            failing_stmt = stmt
            _execute_migration_statement(conn, stmt)

        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, dt.datetime.now(dt.UTC).isoformat()),
        )
        conn.execute("COMMIT")
        log(f"[db] Successfully applied migration {version:04d}_{name}")
    except Exception as e:
        conn.execute("ROLLBACK")
        log(f"[db] FAILED applying migration {version:04d}_{name}: {e}")
        if isinstance(e, sqlite3.Error):
            raise MigrationError(version, name, failing_stmt, e) from e
        raise


def run_migrations(conn: sqlite3.Connection) -> None:
    """Bring the database schema up to date with scraper/migrations/*.sql.

    Guarantees:
    - Atomicity: each migration DDL and schema_migrations record commit together.
    - Concurrency: uses BEGIN IMMEDIATE write locks to prevent web and worker races.
    - Idempotency: re-running against an up-to-date database is a fast no-op.
    - Safety: legacy columns or partially upgraded schemas are safely handled without
      duplicate column errors.
    - Visibility: failures roll back and raise descriptive errors.
    """
    migrations = _discover_migrations()
    if not migrations:
        return

    # Ensure busy timeout is at least 30s during migrations
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
    except sqlite3.Error:
        pass

    with _process_migration_lock:
        # Save original isolation level and switch to autocommit mode (None)
        # so that Python's sqlite3 driver does not automatically inject implicit transactions,
        # allowing explicit control of BEGIN IMMEDIATE, COMMIT, and ROLLBACK.
        if conn.in_transaction:
            conn.commit()
        orig_isolation = conn.isolation_level
        conn.isolation_level = None

        try:
            _ensure_schema_migrations_table(conn)

            # Fast read-only check: if all migrations are already applied, exit early
            applied = _fetch_applied_versions_with_retry(conn)
            unapplied = [m for m in migrations if m[0] not in applied]
            if not unapplied:
                return

            for version, name, sql in unapplied:
                _apply_migration(conn, version, name, sql)
        finally:
            conn.isolation_level = orig_isolation
