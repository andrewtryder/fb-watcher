# app/db.py
import sqlite3
import scraper.scraper as scr

def get_db():
    from scraper.config import get_settings
    db_path = get_settings().DB_PATH
    conn = sqlite3.connect(db_path, check_same_thread=False)
    scr.configure_sqlite_connection(conn)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
