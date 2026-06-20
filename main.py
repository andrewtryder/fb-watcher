# main.py
import os
import sqlite3
import hashlib
import threading
from datetime import datetime
from fastapi import FastAPI, Request, Response, Form, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# Load .env file if it exists locally before importing scraper
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

import scraper.scraper as scr

app = FastAPI(title="Facebook Watcher Control Center")

# Configuration
DB_PATH = os.getenv("DB_PATH", "data/posts.db")
WEB_PASSWORD = os.getenv("WEB_PASSWORD", "watcher123")
PASSWORD_HASH = hashlib.sha256(WEB_PASSWORD.encode()).hexdigest()

# Set up templates
templates = Jinja2Templates(directory="templates")

# Helper to verify auth
def is_authenticated(request: Request) -> bool:
    token = request.cookies.get("session_token")
    return token == PASSWORD_HASH

# Dependency for API routes
def verify_api_auth(request: Request):
    if not is_authenticated(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated"
        )

# DB connection helper
def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()

# Start background scraper thread on startup
@app.on_event("startup")
def start_scraper():
    # Make sure DB is initialized before starting thread
    scr.init_db()
    
    # Start thread
    scraper_thread = threading.Thread(target=scr.main_loop, daemon=True)
    scraper_thread.start()
    scr.log("[web] Background scraper thread started successfully")


# --- Auth Routes ---

@app.get("/login", response_class=HTMLResponse)
def login_get(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": None})

@app.post("/login")
def login_post(request: Request, password: str = Form(...)):
    submitted_hash = hashlib.sha256(password.encode()).hexdigest()
    if submitted_hash == PASSWORD_HASH:
        response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
        # Set session cookie for 30 days
        response.set_cookie(
            key="session_token",
            value=PASSWORD_HASH,
            max_age=30 * 24 * 60 * 60,
            httponly=True,
            samesite="lax"
        )
        return response
    return templates.TemplateResponse(request=request, name="login.html", context={"error": "Invalid Password"})

@app.get("/logout")
def logout():
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie("session_token")
    return response


# --- UI Pages ---

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    if not is_authenticated(request):
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request=request, name="index.html")


# --- API Routes ---

@app.get("/api/status", dependencies=[Depends(verify_api_auth)])
def get_status():
    # Load status info
    active_keywords = []
    try:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        cur = conn.cursor()
        cur.execute("SELECT word FROM keywords ORDER BY word")
        active_keywords = [row[0] for row in cur.fetchall()]
        conn.close()
    except Exception:
        pass

    return {
        "status": "active",
        "headless": scr.HEADLESS,
        "targets": scr.TARGET_URLS,
        "keywords_count": len(active_keywords),
        "keywords": active_keywords,
        "log_buffer": scr.LOG_BUFFER,
        "last_run": scr.LAST_RUN
    }

@app.get("/api/settings", dependencies=[Depends(verify_api_auth)])
def get_settings(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    # Ensure settings table exists
    cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    cursor.execute("SELECT key, value FROM settings")
    settings_dict = {row[0]: row[1] for row in cursor.fetchall()}
    
    return {
        "smtp_user": settings_dict.get("smtp_user", os.getenv("SMTP_USER", "")),
        "alert_recipient": settings_dict.get("alert_recipient", os.getenv("ALERT_RECIPIENT", "")),
        "has_password": bool(settings_dict.get("smtp_password", os.getenv("SMTP_PASSWORD", ""))),
    }

@app.post("/api/settings", dependencies=[Depends(verify_api_auth)])
def save_settings(
    smtp_user: str = Form(...),
    alert_recipient: str = Form(...),
    smtp_password: str = Form(None),
    db: sqlite3.Connection = Depends(get_db)
):
    cursor = db.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    
    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_user", smtp_user.strip()))
    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("alert_recipient", alert_recipient.strip()))
    
    if smtp_password and smtp_password.strip():
        cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_password", smtp_password.strip()))
        
    db.commit()
    return {"status": "success", "message": "Settings updated successfully"}

@app.get("/api/keywords", dependencies=[Depends(verify_api_auth)])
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
    
    keywords = []
    for row in rows:
        kw_dict = dict(row)
        cursor.execute(
            "SELECT author, url, fb_post_time FROM posts WHERE matched_keyword = ? ORDER BY created_at DESC",
            (kw_dict["word"],)
        )
        post_rows = cursor.fetchall()
        kw_dict["hits"] = [dict(pr) for pr in post_rows]
        keywords.append(kw_dict)
        
    return keywords

@app.post("/api/keywords", dependencies=[Depends(verify_api_auth)])
def add_keyword(word: str = Form(...), db: sqlite3.Connection = Depends(get_db)):
    clean_word = word.strip().lower()
    if not clean_word:
        raise HTTPException(status_code=400, detail="Keyword cannot be empty")
    
    cursor = db.cursor()
    try:
        cursor.execute(
            "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
            (clean_word, datetime.utcnow().isoformat() + "+00:00")
        )
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Keyword already exists")
    
    return {"status": "success", "word": clean_word}

@app.delete("/api/keywords/{keyword_id}", dependencies=[Depends(verify_api_auth)])
def delete_keyword(keyword_id: int, db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    cursor.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
    db.commit()
    return {"status": "success"}

@app.get("/api/posts", dependencies=[Depends(verify_api_auth)])
def list_posts(db: sqlite3.Connection = Depends(get_db)):
    cursor = db.cursor()
    # Fetch last 150 posts, showing matched keywords first
    cursor.execute(
        """
        SELECT * FROM posts 
        ORDER BY 
            CASE WHEN matched_keyword IS NOT NULL THEN 0 ELSE 1 END,
            created_at DESC 
        LIMIT 150
        """
    )
    rows = cursor.fetchall()
    return [dict(row) for row in rows]


if __name__ == "__main__":
    import uvicorn
    # Bind to 0.0.0.0 for external docker/VPS routing compatibility
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
