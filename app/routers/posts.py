# app/routers/posts.py
"""Matched-post CRUD, screenshots, post-processing decision logs, and activity stats."""
import base64
import json
import sqlite3
import urllib.parse

from fastapi import APIRouter, Depends, HTTPException, Query, Response

import scraper.scraper as scr
from app.auth import verify_api_auth, verify_csrf
from app.db import get_db
from app.models import BulkDeleteRequest
from scraper.blob_store import delete_post_screenshot_file, load_post_screenshot_bytes
from scraper.facebook_parser import filter_display_media_urls

router = APIRouter(dependencies=[Depends(verify_api_auth), Depends(verify_csrf)])


def _derive_group_post_url(group_url: str | None, fb_post_id: str | None) -> str | None:
    if not group_url or not fb_post_id:
        return None

    try:
        parsed = urllib.parse.urlparse(group_url)
    except ValueError:
        return None

    host = parsed.netloc.lower()
    if host not in {"facebook.com", "www.facebook.com", "m.facebook.com"}:
        return None

    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) < 2 or path_parts[0] != "groups":
        return None

    group_slug = urllib.parse.quote(urllib.parse.unquote(path_parts[1]), safe="")
    post_id = urllib.parse.quote(str(fb_post_id), safe="")
    return f"https://www.facebook.com/groups/{group_slug}/posts/{post_id}/"


def _post_row_to_dict(row: sqlite3.Row) -> dict:
    post = dict(row)
    media_urls = filter_display_media_urls(post.get("image_urls"), author=post.get("author"))
    has_screenshot = bool(post.pop("has_screenshot", False))
    post["media_image_urls"] = media_urls
    post["media_count"] = len(media_urls)
    post["image_urls"] = json.dumps(media_urls)
    post["screenshot_available"] = has_screenshot
    post["screenshot_url"] = f"/api/posts/{post['id']}/screenshot" if has_screenshot else None
    post["link_status"] = post.get("link_status") or ("valid" if post.get("url") else "unavailable")
    post["link_source"] = post.get("link_source") or ("html_anchor" if post.get("url") else "unavailable")
    post["link_error"] = post.get("link_error")
    post["link_valid"] = post.get("link_valid")
    post["open_url"] = post.get("url")
    post["group_fallback_url"] = post.get("group_url") if not post.get("url") else None
    return post


@router.get("/api/stats/timeseries")
def get_stats_timeseries(
    db: sqlite3.Connection = Depends(get_db),
    days: int = Query(default=7, ge=1, le=30),
):
    groups = scr.get_activity_timeseries(db, days=days)
    return {"days": days, "groups": groups}


@router.get("/api/post-processing-logs")
def list_post_processing_logs(
    db: sqlite3.Connection = Depends(get_db),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    matched: int | None = Query(default=None, description="0 = unmatched/skipped, 1 = matched"),
    group_url: str | None = Query(default=None),
    search: str | None = Query(default=None)
):
    cursor = db.cursor()
    query = """
        SELECT id, run_id, scraped_at, group_url, author, post_time, body, image_urls,
               fb_post_id, signature, matched, matched_keyword, skip_reason, process_log,
               vision_run, vision_results, rules_fingerprint, keywords, structured_fields
        FROM post_processing_logs
    """
    conditions = []
    params = []

    if matched is not None:
        conditions.append("matched = ?")
        params.append(matched)

    if group_url:
        conditions.append("group_url = ?")
        params.append(group_url)

    if search:
        conditions.append(
            "(body LIKE ? OR author LIKE ? OR fb_post_id LIKE ? OR signature LIKE ? "
            "OR matched_keyword LIKE ? OR skip_reason LIKE ? OR process_log LIKE ? "
            "OR rules_fingerprint LIKE ? OR keywords LIKE ? OR structured_fields LIKE ?)"
        )
        search_val = f"%{search}%"
        params.extend([search_val] * 10)

    if conditions:
        query += " WHERE " + " AND ".join(conditions)

    query += " ORDER BY scraped_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    try:
        cursor.execute(query, params)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    except sqlite3.OperationalError:
        return []


@router.get("/api/posts")
def list_posts(
    db: sqlite3.Connection = Depends(get_db),
    matched_only: bool = Query(default=True, description="Return only keyword-matched posts"),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    matched_keyword: str | None = Query(default=None),
    search: str | None = Query(default=None),
):
    if limit not in {25, 50, 100}:
        limit = 25
    cursor = db.cursor()
    select_sql = """
        SELECT p.id, p.created_at, p.author, p.body, p.url, p.image_urls, p.fb_post_id,
               p.fb_post_time, p.signature, p.group_url, g.name AS group_name,
               p.matched_keyword, p.alert_sent, p.link_valid, p.link_status, p.link_source,
               p.link_error,
               CASE WHEN p.screenshot IS NOT NULL OR p.screenshot_path IS NOT NULL THEN 1 ELSE 0 END AS has_screenshot
        FROM posts p
        LEFT JOIN groups g ON g.url = p.group_url
    """
    conditions = []
    params: list[object] = []
    if matched_only:
        conditions.append("p.matched_keyword IS NOT NULL")
    if matched_keyword:
        conditions.append("p.matched_keyword = ?")
        params.append(matched_keyword)
    if search:
        search_val = f"%{search}%"
        conditions.append(
            "(p.author LIKE ? OR p.body LIKE ? OR p.matched_keyword LIKE ? OR p.fb_post_id LIKE ?)"
        )
        params.extend([search_val] * 4)

    where_sql = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    order_sql = """
        ORDER BY
            CASE WHEN p.matched_keyword IS NOT NULL THEN 0 ELSE 1 END,
            p.created_at DESC
    """

    cursor.execute(f"SELECT COUNT(*) FROM posts p{where_sql}", params)
    total = cursor.fetchone()[0]
    cursor.execute(f"{select_sql}{where_sql}{order_sql} LIMIT ? OFFSET ?", [*params, limit, offset])
    rows = cursor.fetchall()
    return {
        "items": [_post_row_to_dict(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/api/posts/{post_id}/screenshot")
def get_post_screenshot(post_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("SELECT screenshot, screenshot_path FROM posts WHERE id = ?", (post_id,))
    row = cursor.fetchone()
    if not row or (not row[0] and not row[1]):
        raise HTTPException(status_code=404, detail="Screenshot not found")

    legacy_b64, screenshot_path = row[0], row[1]
    if screenshot_path:
        img_bytes = load_post_screenshot_bytes(screenshot_path)
        if img_bytes is not None:
            return Response(content=img_bytes, media_type="image/png")
        # Fall through to the legacy column if the file is missing/unreadable.

    if not legacy_b64:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    try:
        img_bytes = base64.b64decode(legacy_b64)
        return Response(content=img_bytes, media_type="image/png")
    except Exception:
        raise HTTPException(status_code=500, detail="Invalid screenshot data")


@router.delete("/api/posts/{post_id}")
def delete_post(post_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute(
        "SELECT screenshot_path FROM posts WHERE id = ? AND matched_keyword IS NOT NULL",
        (post_id,),
    )
    row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Post not found")

    cursor.execute(
        "DELETE FROM posts WHERE id = ? AND matched_keyword IS NOT NULL",
        (post_id,),
    )
    db.commit()
    delete_post_screenshot_file(row[0])
    return {"status": "success", "deleted": 1}


@router.post("/api/posts/bulk-delete")
def bulk_delete_posts(body: BulkDeleteRequest, db: sqlite3.Connection = Depends(get_db)):
    if not body.ids:
        return {"status": "success", "deleted": 0}
    placeholders = ",".join("?" for _ in body.ids)
    cursor = db.cursor()
    cursor.execute(
        f"SELECT screenshot_path FROM posts WHERE id IN ({placeholders}) AND matched_keyword IS NOT NULL",
        body.ids,
    )
    screenshot_paths = [row[0] for row in cursor.fetchall()]

    cursor.execute(
        f"DELETE FROM posts WHERE id IN ({placeholders}) AND matched_keyword IS NOT NULL",
        body.ids,
    )
    deleted = cursor.rowcount
    db.commit()
    for path in screenshot_paths:
        delete_post_screenshot_file(path)
    return {"status": "success", "deleted": deleted}


@router.delete("/api/posts")
def delete_all_posts(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("SELECT screenshot_path FROM posts WHERE matched_keyword IS NOT NULL")
    screenshot_paths = [row[0] for row in cursor.fetchall()]

    cursor.execute("DELETE FROM posts WHERE matched_keyword IS NOT NULL")
    db.commit()
    for path in screenshot_paths:
        delete_post_screenshot_file(path)
    return {"status": "success", "message": "All matching posts cleared successfully."}
