# app/routers/debug.py
"""Debug DOM/screenshot dumps and login-debug artifact/bundle inspection endpoints."""
import json
import os
import sqlite3
from datetime import datetime, UTC

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import PlainTextResponse

from app.auth import verify_api_auth, verify_csrf
from app.db import get_db
from scraper.config import get_settings
from scraper.blob_store import delete_login_bundle_zip_file, load_login_bundle_zip_bytes

router = APIRouter(dependencies=[Depends(verify_api_auth), Depends(verify_csrf)])


@router.get("/api/debug/dom")
def get_debug_dom():
    path = "/tmp/fb_dom_dump.html"
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="DOM dump not found")
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    return PlainTextResponse(content=html)


@router.get("/api/debug/screenshot")
def get_debug_screenshot():
    path = "/tmp/fb_last_page.png"
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Debug screenshot not found")
    with open(path, "rb") as f:
        img_bytes = f.read()
    return Response(content=img_bytes, media_type="image/png")


def _safe_login_debug_path(filename: str) -> str:
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    debug_dir = os.path.abspath(get_settings().LOGIN_DEBUG_DIR)
    full_path = os.path.abspath(os.path.join(debug_dir, filename))
    if not full_path.startswith(debug_dir + os.sep):
        raise HTTPException(status_code=400, detail="Invalid filename")
    return full_path


@router.get("/api/debug/login")
def list_login_debug_artifacts():
    debug_dir = get_settings().LOGIN_DEBUG_DIR
    if not os.path.isdir(debug_dir):
        return []
    artifacts = []
    for name in sorted(os.listdir(debug_dir), reverse=True):
        if not (name.endswith(".png") or name.endswith(".html")):
            continue
        full_path = os.path.join(debug_dir, name)
        mtime = os.path.getmtime(full_path)
        step = name.rsplit(".", 1)[0]
        if "_" in step:
            step = step.split("_", 1)[1]
        artifacts.append(
            {
                "filename": name,
                "step": step,
                "modified_at": datetime.fromtimestamp(mtime, UTC).isoformat(),
                "size_bytes": os.path.getsize(full_path),
            }
        )
    return artifacts[:100]


@router.get("/api/debug/login/bundles")
def list_login_debug_bundles(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT id, attempt_id, created_at, updated_at, status, trigger,
               failure_stage, login_classification, session_status_reason,
               target_group_url, current_url, zip_size_bytes, zip_sha256, expires_at
        FROM login_debug_bundles
        ORDER BY created_at DESC
        """
    )
    rows = cursor.fetchall()
    columns = [col[0] for col in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


@router.get("/api/debug/login/bundles/{attempt_id}")
def get_login_debug_bundle(attempt_id: str, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT id, attempt_id, created_at, updated_at, status, trigger,
               failure_stage, login_classification, session_status_reason,
               target_group_url, current_url, manifest_json, zip_size_bytes, zip_sha256, expires_at
        FROM login_debug_bundles
        WHERE attempt_id = ?
        """,
        (attempt_id,)
    )
    row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Bundle not found")

    columns = [col[0] for col in cursor.description]
    row_dict = dict(zip(columns, row))
    manifest = None
    if row_dict.get("manifest_json"):
        try:
            manifest = json.loads(row_dict["manifest_json"])
        except Exception:
            pass
    row_dict["manifest"] = manifest
    if "manifest_json" in row_dict:
        del row_dict["manifest_json"]
    return row_dict


@router.get("/api/debug/login/bundles/{attempt_id}/manifest")
def get_login_debug_bundle_manifest(attempt_id: str, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("SELECT manifest_json FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    row = cursor.fetchone()
    if not row or not row[0]:
        raise HTTPException(status_code=404, detail="Manifest not found")
    try:
        return json.loads(row[0])
    except Exception:
        raise HTTPException(status_code=500, detail="Invalid manifest JSON in database")


@router.get("/api/debug/login/bundles/{attempt_id}/download")
def download_login_debug_bundle(attempt_id: str, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute(
        "SELECT zip_blob, zip_path FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,)
    )
    row = cursor.fetchone()
    if not row or (not row[0] and not row[1]):
        raise HTTPException(status_code=404, detail="Zip blob not found")

    legacy_zip_blob, zip_path = row[0], row[1]
    zip_bytes = load_login_bundle_zip_bytes(zip_path) if zip_path else None
    if zip_bytes is None:
        zip_bytes = legacy_zip_blob
    if not zip_bytes:
        raise HTTPException(status_code=404, detail="Zip blob not found")

    headers = {
        "Content-Disposition": f'attachment; filename="login_bundle_{attempt_id}.zip"'
    }
    return Response(content=zip_bytes, media_type="application/zip", headers=headers)


@router.delete("/api/debug/login/bundles/{attempt_id}")
def delete_login_debug_bundle(attempt_id: str, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("SELECT zip_path FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    row = cursor.fetchone()

    cursor.execute("DELETE FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    db.commit()
    if row and row[0]:
        delete_login_bundle_zip_file(row[0])
    return {"status": "success", "message": f"Bundle {attempt_id} deleted successfully."}


@router.get("/api/debug/login/{filename}")
def get_login_debug_artifact(filename: str):
    path = _safe_login_debug_path(filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Login debug artifact not found")
    if filename.endswith(".png"):
        with open(path, "rb") as f:
            return Response(content=f.read(), media_type="image/png")
    with open(path, "r", encoding="utf-8") as f:
        return PlainTextResponse(content=f.read())
