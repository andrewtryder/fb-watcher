# app/routers/keywords.py
"""Global keyword CRUD endpoints."""

import sqlite3
from datetime import datetime, UTC

from fastapi import APIRouter, Depends, Form, HTTPException

from app.auth import verify_api_auth, verify_csrf
from app.db import get_db

router = APIRouter(dependencies=[Depends(verify_api_auth), Depends(verify_csrf)])


@router.get("/api/keywords")
def list_keywords(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("""
        SELECT k.id, k.word, k.created_at, COUNT(p.id) as hits_count
        FROM keywords k
        LEFT JOIN posts p ON p.matched_keyword = k.word
        GROUP BY k.id, k.word, k.created_at
        ORDER BY k.word
    """)
    rows = cursor.fetchall()

    cursor.execute("""
        SELECT matched_keyword, author, url, fb_post_time
        FROM posts
        WHERE matched_keyword IS NOT NULL
        ORDER BY created_at DESC
    """)
    hits_by_keyword = {}
    for hit_row in cursor.fetchall():
        kw = hit_row["matched_keyword"]
        hits_by_keyword.setdefault(kw, []).append(
            {
                "author": hit_row["author"],
                "url": hit_row["url"],
                "fb_post_time": hit_row["fb_post_time"],
            }
        )

    keywords = []
    for row in rows:
        kw_dict = dict(row)
        kw_dict["group_id"] = None
        kw_dict["group_name"] = "Global"
        kw_dict["hits"] = hits_by_keyword.get(kw_dict["word"], [])
        keywords.append(kw_dict)

    return keywords


@router.post("/api/keywords")
def add_keyword(word: str = Form(...), group_id: int = Form(None), db: sqlite3.Connection = Depends(get_db)):
    clean_word = word.strip().lower()
    if not clean_word:
        raise HTTPException(status_code=400, detail="Keyword cannot be empty")

    cursor = db.cursor()
    try:
        cursor.execute(
            "INSERT INTO keywords (word, created_at) VALUES (?, ?)", (clean_word, datetime.now(UTC).isoformat())
        )
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Keyword already exists globally")

    cursor.execute("SELECT id FROM keywords WHERE word = ?", (clean_word,))
    row = cursor.fetchone()
    kw_id = row[0] if row else None

    return {"status": "success", "id": kw_id, "word": clean_word, "group_id": group_id}


@router.delete("/api/keywords/{keyword_id}")
def delete_keyword(keyword_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
    db.commit()
    return {"status": "success"}
