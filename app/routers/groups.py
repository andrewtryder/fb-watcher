# app/routers/groups.py
"""Facebook group CRUD endpoints."""

import sqlite3
import urllib.parse
from datetime import datetime, UTC

from fastapi import APIRouter, Depends, Form, HTTPException

from app.auth import verify_api_auth, verify_csrf
from app.db import get_db

router = APIRouter(dependencies=[Depends(verify_api_auth), Depends(verify_csrf)])


def canonicalize_group_url(url: str) -> str:
    url = url.strip()
    if not url.startswith("http://") and not url.startswith("https://"):
        url = "https://" + url
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        raise ValueError("Invalid URL format")

    hostname = (parsed.hostname or "").lower()
    if hostname != "facebook.com" and not hostname.endswith(".facebook.com"):
        raise ValueError("Must be a facebook.com URL")

    path = parsed.path
    if not path.startswith("/groups/"):
        raise ValueError("URL must target a Facebook group (must start with /groups/)")

    query_params = urllib.parse.parse_qsl(parsed.query)
    query_dict = dict(query_params)
    query_dict["sorting_setting"] = "CHRONOLOGICAL"
    new_query = urllib.parse.urlencode(query_dict)
    new_parsed = parsed._replace(netloc="m.facebook.com", scheme="https", query=new_query)
    return urllib.parse.urlunparse(new_parsed)


@router.get("/api/groups")
def list_groups(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("""
        SELECT g.id, g.name, g.url, g.created_at, COUNT(p.id) as hits_count
        FROM groups g
        LEFT JOIN posts p ON p.group_url = g.url AND p.matched_keyword IS NOT NULL
        GROUP BY g.id, g.name, g.url, g.created_at
        ORDER BY g.name
    """)
    rows = cursor.fetchall()
    groups = [dict(row) for row in rows]
    for g in groups:
        g["keywords"] = []
    return groups


@router.post("/api/groups")
def add_group(name: str = Form(...), url: str = Form(...), db: sqlite3.Connection = Depends(get_db)):
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Group name cannot be empty")

    try:
        canonical_url = canonicalize_group_url(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    cursor = db.cursor()
    try:
        cursor.execute(
            "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
            (clean_name, canonical_url, datetime.now(UTC).isoformat()),
        )
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="A group with this URL already exists")

    return {"status": "success", "name": clean_name, "url": canonical_url}


@router.delete("/api/groups/{group_id}")
def delete_group(group_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM groups WHERE id = ?", (group_id,))
    db.commit()
    return {"status": "success"}


@router.post("/api/groups/{group_id}")
def update_group(group_id: int, name: str = Form(...), db: sqlite3.Connection = Depends(get_db)):
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Group name cannot be empty")

    cursor = db.cursor()
    cursor.execute("SELECT id FROM groups WHERE id = ?", (group_id,))
    if not cursor.fetchone():
        raise HTTPException(status_code=404, detail="Group not found")

    cursor.execute("UPDATE groups SET name = ? WHERE id = ?", (clean_name, group_id))
    db.commit()
    return {"status": "success", "name": clean_name}
