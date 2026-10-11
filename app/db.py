# app/db.py
"""FastAPI database dependency provider utilizing standardized connection_scope."""

from __future__ import annotations

import sqlite3
from typing import Generator

from scraper.db_connection import connection_scope


def get_db() -> Generator[sqlite3.Connection, None, None]:
    """FastAPI dependency yielding a configured SQLite connection with sqlite3.Row."""
    with connection_scope(row_factory=sqlite3.Row) as conn:
        yield conn
