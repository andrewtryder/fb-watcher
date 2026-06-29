# app/db.py
import os
import sqlite3
import scraper.scraper as scr

DB_PATH = os.getenv("DB_PATH", "data/posts.db").strip("'\"")

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    scr.configure_sqlite_connection(conn)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
