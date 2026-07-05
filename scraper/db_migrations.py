# scraper/db_migrations.py
"""A minimal, dependency-free SQL migration runner.

Migrations live as plain .sql files under scraper/migrations/, named
`NNNN_description.sql` (four-digit, monotonically increasing version
prefix). Applied versions are tracked in a `schema_migrations` table so each
file runs at most once per database, ever.

Adding a new migration is just: drop a new `000N_description.sql` file in
scraper/migrations/ with the SQL for that change, and it will be picked up
and applied (in version order) the next time run_migrations() is called
(i.e. on the next process startup, since init_db() calls it).

Every migration currently defined uses `CREATE TABLE/INDEX IF NOT EXISTS`,
which makes it safe to run unconditionally against *any* database state --
a brand new database, a fully up-to-date one, or a database created by the
old hand-rolled init_db() before this migration system existed (those
statements simply no-op against tables/indexes that already exist). So
there's no separate "bootstrap" step: the very first call to
run_migrations() on such a database just applies 0001..000N once, safely,
and records them. Future migrations that aren't naturally idempotent (e.g.
a real ALTER TABLE ADD COLUMN, a data backfill) still only run once thanks
to the schema_migrations bookkeeping -- just write them normally, there's
no need to add IF NOT EXISTS-style guards defensively.
"""
import datetime as dt
import re
import sqlite3
from pathlib import Path

from scraper.logging import log

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_FILENAME_RE = re.compile(r"^(\d+)_(.+)\.sql$")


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


def _ensure_schema_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def run_migrations(conn: sqlite3.Connection) -> None:
    """Bring the database schema up to date with scraper/migrations/*.sql.

    Safe to call on every process startup: already-applied migrations are
    skipped, and it's equally safe to call for the first time against a
    database that was already fully set up by the pre-migration-system
    init_db() code (see module docstring for why).

    Also safe to call concurrently from two separate OS processes (the web
    and worker processes both call init_db() -> run_migrations() at
    container startup when split per README's "Process split" section).
    The SELECT-then-INSERT below isn't wrapped in a single cross-process
    lock, so two processes can both decide an unapplied migration needs
    running; the `schema_migrations.version` primary key turns the loser's
    INSERT into an IntegrityError instead of a duplicate row, which is
    treated as "someone else just applied this" rather than a real
    failure -- safe because every migration's DDL is `IF NOT EXISTS`-based
    and therefore idempotent to re-run.
    """
    migrations = _discover_migrations()
    _ensure_schema_migrations_table(conn)

    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}

    for version, name, sql in migrations:
        if version in applied:
            continue
        log(f"[db] Applying migration {version:04d}_{name}...")
        try:
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, dt.datetime.now(dt.UTC).isoformat()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            log(f"[db] Migration {version:04d}_{name} was already applied by another "
                "process; skipping.")
            continue
        except sqlite3.Error as e:
            conn.rollback()
            log(f"[db] FAILED applying migration {version:04d}_{name}: {e}")
            raise
