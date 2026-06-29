# app/db.py
import os
import sqlite3
import scraper.scraper as scr

def get_db():
    import scraper.config as config
    db_path = getattr(config, "DB_PATH", "data/posts.db")
    conn = sqlite3.connect(db_path, check_same_thread=False)
    scr.configure_sqlite_connection(conn)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
