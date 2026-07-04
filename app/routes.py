# app/routes.py
import os
import sqlite3
import hashlib
import json
import urllib.parse
from datetime import datetime, UTC
from fastapi import APIRouter, Request, Response, Form, Depends, HTTPException, status, Query
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from app.auth import is_authenticated, verify_api_auth, PASSWORD_HASH
from app.db import get_db
from app.models import BulkDeleteRequest
import scraper.scraper as scr
from scraper.settings import RuntimeSettings

router = APIRouter()
templates = Jinja2Templates(directory="templates")

# --- Auth Routes ---

@router.get("/login", response_class=HTMLResponse)
def login_get(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": None})

@router.post("/login")
def login_post(request: Request, password: str = Form(...)):
    submitted_hash = hashlib.sha256(password.encode()).hexdigest()
    if submitted_hash == PASSWORD_HASH:
        response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(
            key="session_token",
            value=PASSWORD_HASH,
            max_age=30 * 24 * 60 * 60,
            httponly=True,
            samesite="lax"
        )
        return response
    return templates.TemplateResponse(request=request, name="login.html", context={"error": "Invalid Password"})

@router.get("/logout")
def logout():
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie("session_token")
    return response


# --- UI Pages ---

@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    if not is_authenticated(request):
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request=request, name="index.html")


# --- API Routes ---

def get_system_metrics():
    metrics = {}
    if "FLY_APP_NAME" in os.environ:
        try:
            with open("/proc/meminfo", "r") as f:
                meminfo = f.read()

            mem_total = 0
            mem_free = 0
            mem_available = 0

            for line in meminfo.splitlines():
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1]) * 1024
                elif line.startswith("MemFree:"):
                    mem_free = int(line.split()[1]) * 1024
                elif line.startswith("MemAvailable:"):
                    mem_available = int(line.split()[1]) * 1024

            if mem_total > 0:
                used = mem_total - (mem_available if mem_available > 0 else mem_free)
                metrics["ram_usage_bytes"] = used
                metrics["ram_total_bytes"] = mem_total
                metrics["ram_percent"] = round((used / mem_total) * 100, 1)

            with open("/proc/loadavg", "r") as f:
                loadavg = f.read().split()
                metrics["cpu_load_1m"] = float(loadavg[0])

        except Exception as e:
            metrics["error"] = str(e)
    return metrics


def canonicalize_group_url(url: str) -> str:
    url = url.strip()
    if not url.startswith("http://") and not url.startswith("https://"):
        url = "https://" + url
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        raise ValueError("Invalid URL format")
        
    netloc = parsed.netloc.lower()
    if "facebook.com" not in netloc:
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

@router.get("/api/status", dependencies=[Depends(verify_api_auth)])
def get_status(db: sqlite3.Connection = Depends(get_db)):
    active_keywords = []
    active_groups = []
    try:
        cur = db.cursor()
        cur.execute("SELECT word FROM keywords ORDER BY word")
        active_keywords = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT id, name, url FROM groups ORDER BY name")
        active_groups = [dict(row) for row in cur.fetchall()]
    except Exception:
        pass

    sys_metrics = get_system_metrics()
    parse_stats = scr.get_parse_stats(db)
    image_stats = scr.get_image_stats(db)
    vision_usage = scr.get_vision_usage_stats(db)

    return {
        "status": "active",
        "headless": scr.HEADLESS,
        "targets": [g["url"] for g in active_groups] if active_groups else scr.TARGET_URLS,
        "groups": active_groups,
        "keywords_count": len(active_keywords),
        "keywords": active_keywords,
        "log_buffer": scr.get_log_buffer(),
        "last_run": scr.runtime_state.get_last_run(),
        "session_status": scr.runtime_state.get_session_status(),
        "system_metrics": sys_metrics,
        "parse_stats": parse_stats,
        "image_stats": image_stats,
        "vision_usage": vision_usage,
    }

@router.get("/api/groups", dependencies=[Depends(verify_api_auth)])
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

@router.post("/api/groups", dependencies=[Depends(verify_api_auth)])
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
            (clean_name, canonical_url, datetime.now(UTC).isoformat())
        )
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="A group with this URL already exists")
        
    return {"status": "success", "name": clean_name, "url": canonical_url}

@router.delete("/api/groups/{group_id}", dependencies=[Depends(verify_api_auth)])
def delete_group(group_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM groups WHERE id = ?", (group_id,))
    db.commit()
    return {"status": "success"}

@router.post("/api/groups/{group_id}", dependencies=[Depends(verify_api_auth)])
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

@router.get("/api/settings", dependencies=[Depends(verify_api_auth)])
def get_settings(db: sqlite3.Connection = Depends(get_db)):
    settings = RuntimeSettings.load_from_db(db)
    return {
        "smtp_server": settings.smtp_server,
        "smtp_port": settings.smtp_port,
        "smtp_user": settings.smtp_user,
        "alert_recipient": settings.alert_recipient,
        "has_password": bool(os.getenv("SMTP_PASSWORD", "").strip("'\"")),
        
        "min_interval_seconds": settings.min_interval_seconds,
        "max_interval_seconds": settings.max_interval_seconds,
        "max_new_posts_per_cycle": settings.max_new_posts_per_cycle,
        "unmatched_recheck_hours": settings.unmatched_recheck_hours,
        
        "vision_max_images_per_post": settings.vision_max_images_per_post,
        "vision_on_text_miss": settings.vision_on_text_miss,
        "google_vision_enabled": settings.google_vision_enabled,
        "azure_vision_enabled": settings.azure_vision_enabled,
        "azure_vision_endpoint": settings.azure_vision_endpoint,
        "azure_vision_api_version": settings.azure_vision_api_version,
        "azure_vision_monthly_limit": settings.azure_vision_monthly_limit,
        "google_vision_monthly_limit": settings.google_vision_monthly_limit,

        "notification_provider": settings.notification_provider,
        "pushover_user_key": settings.pushover_user_key,
        "pushover_app_key": settings.pushover_app_key,
    }


@router.post("/api/settings", dependencies=[Depends(verify_api_auth)])
def save_settings(
    smtp_user: str = Form(""),
    alert_recipient: str = Form(""),
    smtp_server: str = Form("smtp.gmail.com"),
    smtp_port: int = Form(587),
    smtp_password: str = Form(None),
    min_interval_seconds: int = Form(240),
    max_interval_seconds: int = Form(600),
    max_new_posts_per_cycle: int = Form(5),
    unmatched_recheck_hours: int = Form(48),
    vision_max_images_per_post: int = Form(2),
    vision_on_text_miss: bool = Form(True),
    google_vision_enabled: bool = Form(True),
    azure_vision_enabled: bool = Form(True),
    azure_vision_endpoint: str = Form(""),
    azure_vision_api_version: str = Form("2023-10-01"),
    azure_vision_monthly_limit: int = Form(5000),
    google_vision_monthly_limit: int = Form(1000),
    notification_provider: str = Form("none"),
    pushover_user_key: str = Form(""),
    pushover_app_key: str = Form(""),
    db: sqlite3.Connection = Depends(get_db)
):
    if min_interval_seconds < 10:
        raise HTTPException(status_code=400, detail="Minimum interval must be at least 10 seconds")
    if max_interval_seconds < min_interval_seconds:
        raise HTTPException(status_code=400, detail="Maximum interval must be greater than or equal to minimum interval")
    if smtp_port <= 0:
        raise HTTPException(status_code=400, detail="Invalid SMTP port")
    if max_new_posts_per_cycle <= 0:
        raise HTTPException(status_code=400, detail="Max new posts per cycle must be greater than 0")
    if vision_max_images_per_post < 0:
        raise HTTPException(status_code=400, detail="Vision max images per post cannot be negative")
    if unmatched_recheck_hours < 0:
        raise HTTPException(status_code=400, detail="Unmatched recheck hours cannot be negative")
    if azure_vision_monthly_limit < 0 or google_vision_monthly_limit < 0:
        raise HTTPException(status_code=400, detail="Vision monthly limits cannot be negative")

    provider_clean = notification_provider.strip().lower()
    if provider_clean not in ("none", "pushover", "email"):
        raise HTTPException(status_code=400, detail="Invalid notification provider")

    if provider_clean == "email":
        if not smtp_user.strip() or not alert_recipient.strip():
            raise HTTPException(status_code=400, detail="SMTP User and Alert Recipient are required when Email notifications are enabled")

    cursor = db.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    
    settings_to_save = {
        "smtp_server": smtp_server.strip(),
        "smtp_port": str(smtp_port),
        "smtp_user": smtp_user.strip(),
        "alert_recipient": alert_recipient.strip(),
        "min_interval_seconds": str(min_interval_seconds),
        "max_interval_seconds": str(max_interval_seconds),
        "max_new_posts_per_cycle": str(max_new_posts_per_cycle),
        "unmatched_recheck_hours": str(unmatched_recheck_hours),
        "vision_max_images_per_post": str(vision_max_images_per_post),
        "vision_on_text_miss": "1" if vision_on_text_miss else "0",
        "google_vision_enabled": "1" if google_vision_enabled else "0",
        "azure_vision_enabled": "1" if azure_vision_enabled else "0",
        "azure_vision_endpoint": azure_vision_endpoint.strip(),
        "azure_vision_api_version": azure_vision_api_version.strip(),
        "azure_vision_monthly_limit": str(azure_vision_monthly_limit),
        "google_vision_monthly_limit": str(google_vision_monthly_limit),
        "notification_provider": provider_clean,
        "pushover_user_key": pushover_user_key.strip(),
        "pushover_app_key": pushover_app_key.strip(),
    }
    
    for key, val in settings_to_save.items():
        cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, val))
        
    db.commit()
    return {"status": "success", "message": "Settings updated successfully"}


@router.post("/api/test-notification", dependencies=[Depends(verify_api_auth)])
def test_notification(
    notification_provider: str = Form(...),
    smtp_server: str = Form(""),
    smtp_port: int = Form(587),
    smtp_user: str = Form(""),
    alert_recipient: str = Form(""),
    pushover_user_key: str = Form(""),
    pushover_app_key: str = Form(""),
    db: sqlite3.Connection = Depends(get_db)
):
    from scraper.notifications import get_smtp_password_from_env
    smtp_password = get_smtp_password_from_env()

    test_msg = "This is a test notification from your Facebook Watcher Control Center! If you are reading this, your notification pipeline is configured correctly."
    test_subject = "Test Notification Alert"

    provider_clean = notification_provider.strip().lower()
    if provider_clean == "none":
        return {"status": "success", "message": "Notification provider is set to None. No alert sent."}

    elif provider_clean == "pushover":
        from scraper.pushover import send_pushover_message
        if not pushover_user_key.strip() or not pushover_app_key.strip():
            raise HTTPException(status_code=400, detail="Pushover User Key and Application Key are required")
        
        success, err_msg = send_pushover_message(
            user_key=pushover_user_key.strip(),
            app_key=pushover_app_key.strip(),
            message=test_msg,
            title=test_subject,
        )
        if not success:
            raise HTTPException(status_code=400, detail=f"Pushover failed: {err_msg}")
        return {"status": "success", "message": "Pushover test alert sent successfully!"}

    elif provider_clean == "email":
        if not smtp_server.strip() or not smtp_user.strip() or not alert_recipient.strip():
            raise HTTPException(status_code=400, detail="SMTP Server, User, and Recipient are required")
        if not smtp_password:
            raise HTTPException(status_code=400, detail="SMTP Password is not configured in the environment (.env)")

        import smtplib
        from email.mime.text import MIMEText
        from email.mime.multipart import MIMEMultipart

        try:
            msg = MIMEMultipart("alternative")
            msg['Subject'] = f"🔔 [FB Watcher] {test_subject}"
            msg['From'] = smtp_user.strip()
            msg['To'] = alert_recipient.strip()

            html_body = f"""
            <html>
            <body style="font-family: sans-serif; padding: 20px; background-color: #f4f4f4;">
              <div style="max-width: 600px; margin: auto; background: white; padding: 20px; border-radius: 8px;">
                <h2>Test Notification</h2>
                <p>{test_msg}</p>
              </div>
            </body>
            </html>
            """
            msg.attach(MIMEText(test_msg, "plain"))
            msg.attach(MIMEText(html_body, "html"))

            with smtplib.SMTP(smtp_server.strip(), smtp_port) as server:
                server.starttls()
                server.login(smtp_user.strip(), smtp_password)
                server.sendmail(smtp_user.strip(), [alert_recipient.strip()], msg.as_string())

            return {"status": "success", "message": "SMTP Email test alert sent successfully!"}
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"SMTP Email failed: {str(e)}")

    else:
        raise HTTPException(status_code=400, detail=f"Invalid notification provider: {notification_provider}")

@router.get("/api/stats/timeseries", dependencies=[Depends(verify_api_auth)])
def get_stats_timeseries(
    db: sqlite3.Connection = Depends(get_db),
    days: int = Query(default=7, ge=1, le=30),
):
    groups = scr.get_activity_timeseries(db, days=days)
    return {"days": days, "groups": groups}


@router.get("/api/keywords", dependencies=[Depends(verify_api_auth)])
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
        hits_by_keyword.setdefault(kw, []).append({
            "author": hit_row["author"],
            "url": hit_row["url"],
            "fb_post_time": hit_row["fb_post_time"],
        })

    keywords = []
    for row in rows:
        kw_dict = dict(row)
        kw_dict["group_id"] = None
        kw_dict["group_name"] = "Global"
        kw_dict["hits"] = hits_by_keyword.get(kw_dict["word"], [])
        keywords.append(kw_dict)

    return keywords

@router.post("/api/keywords", dependencies=[Depends(verify_api_auth)])
def add_keyword(word: str = Form(...), group_id: int = Form(None), db: sqlite3.Connection = Depends(get_db)):
    clean_word = word.strip().lower()
    if not clean_word:
        raise HTTPException(status_code=400, detail="Keyword cannot be empty")
    
    cursor = db.cursor()
    try:
        cursor.execute(
            "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
            (clean_word, datetime.now(UTC).isoformat())
        )
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Keyword already exists globally")
    
    cursor.execute("SELECT id FROM keywords WHERE word = ?", (clean_word,))
    row = cursor.fetchone()
    kw_id = row[0] if row else None
    
    return {"status": "success", "id": kw_id, "word": clean_word, "group_id": group_id}

@router.delete("/api/keywords/{keyword_id}", dependencies=[Depends(verify_api_auth)])
def delete_keyword(keyword_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
    db.commit()
    return {"status": "success"}

@router.get("/api/post-processing-logs", dependencies=[Depends(verify_api_auth)])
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
               vision_run, vision_results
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
        conditions.append("(body LIKE ? OR author LIKE ? OR matched_keyword LIKE ? OR skip_reason LIKE ?)")
        search_val = f"%{search}%"
        params.extend([search_val, search_val, search_val, search_val])
        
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

@router.get("/api/posts", dependencies=[Depends(verify_api_auth)])
def list_posts(
    db: sqlite3.Connection = Depends(get_db),
    matched_only: bool = Query(default=True, description="Return only keyword-matched posts")
):
    cursor = db.cursor()
    if matched_only:
        cursor.execute(
            """
            SELECT id, created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
                   signature, group_url, matched_keyword, alert_sent, link_valid
            FROM posts
            WHERE matched_keyword IS NOT NULL
            ORDER BY created_at DESC
            LIMIT 200
            """
        )
    else:
        cursor.execute(
            """
            SELECT id, created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
                   signature, group_url, matched_keyword, alert_sent, link_valid
            FROM posts
            ORDER BY
                CASE WHEN matched_keyword IS NOT NULL THEN 0 ELSE 1 END,
                created_at DESC
            LIMIT 150
            """
        )
    rows = cursor.fetchall()
    return [dict(row) for row in rows]

@router.get("/api/posts/{post_id}/screenshot", dependencies=[Depends(verify_api_auth)])
def get_post_screenshot(post_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("SELECT screenshot FROM posts WHERE id = ?", (post_id,))
    row = cursor.fetchone()
    if not row or not row[0]:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    
    import base64
    try:
        img_bytes = base64.b64decode(row[0])
        return Response(content=img_bytes, media_type="image/png")
    except Exception:
        raise HTTPException(status_code=500, detail="Invalid screenshot data")


@router.delete("/api/posts/{post_id}", dependencies=[Depends(verify_api_auth)])
def delete_post(post_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute(
        "DELETE FROM posts WHERE id = ? AND matched_keyword IS NOT NULL",
        (post_id,),
    )
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Post not found")
    db.commit()
    return {"status": "success", "deleted": 1}


@router.post("/api/posts/bulk-delete", dependencies=[Depends(verify_api_auth)])
def bulk_delete_posts(body: BulkDeleteRequest, db: sqlite3.Connection = Depends(get_db)):
    if not body.ids:
        return {"status": "success", "deleted": 0}
    placeholders = ",".join("?" for _ in body.ids)
    cursor = db.cursor()
    cursor.execute(
        f"DELETE FROM posts WHERE id IN ({placeholders}) AND matched_keyword IS NOT NULL",
        body.ids,
    )
    deleted = cursor.rowcount
    db.commit()
    return {"status": "success", "deleted": deleted}


@router.delete("/api/posts", dependencies=[Depends(verify_api_auth)])
def delete_all_posts(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM posts WHERE matched_keyword IS NOT NULL")
    db.commit()
    return {"status": "success", "message": "All matching posts cleared successfully."}


@router.get("/api/debug/dom", dependencies=[Depends(verify_api_auth)])
def get_debug_dom():
    path = "/tmp/fb_dom_dump.html"
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="DOM dump not found")
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    return PlainTextResponse(content=html)


@router.get("/api/debug/screenshot", dependencies=[Depends(verify_api_auth)])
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
    debug_dir = os.path.abspath(scr.LOGIN_DEBUG_DIR)
    full_path = os.path.abspath(os.path.join(debug_dir, filename))
    if not full_path.startswith(debug_dir + os.sep):
        raise HTTPException(status_code=400, detail="Invalid filename")
    return full_path


@router.get("/api/debug/login", dependencies=[Depends(verify_api_auth)])
def list_login_debug_artifacts():
    debug_dir = scr.LOGIN_DEBUG_DIR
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


@router.get("/api/debug/login/bundles", dependencies=[Depends(verify_api_auth)])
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


@router.get("/api/debug/login/bundles/{attempt_id}", dependencies=[Depends(verify_api_auth)])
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



@router.get("/api/debug/login/bundles/{attempt_id}/manifest", dependencies=[Depends(verify_api_auth)])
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


@router.get("/api/debug/login/bundles/{attempt_id}/download", dependencies=[Depends(verify_api_auth)])
def download_login_debug_bundle(attempt_id: str, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("SELECT zip_blob, zip_size_bytes FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    row = cursor.fetchone()
    if not row or not row[0]:
        raise HTTPException(status_code=404, detail="Zip blob not found")
    
    zip_bytes = row[0]
    headers = {
        "Content-Disposition": f'attachment; filename="login_bundle_{attempt_id}.zip"'
    }
    return Response(content=zip_bytes, media_type="application/zip", headers=headers)


@router.delete("/api/debug/login/bundles/{attempt_id}", dependencies=[Depends(verify_api_auth)])
def delete_login_debug_bundle(attempt_id: str, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    db.commit()
    return {"status": "success", "message": f"Bundle {attempt_id} deleted successfully."}


@router.get("/api/debug/login/{filename}", dependencies=[Depends(verify_api_auth)])
def get_login_debug_artifact(filename: str):
    path = _safe_login_debug_path(filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Login debug artifact not found")
    if filename.endswith(".png"):
        with open(path, "rb") as f:
            return Response(content=f.read(), media_type="image/png")
    with open(path, "r", encoding="utf-8") as f:
        return PlainTextResponse(content=f.read())


