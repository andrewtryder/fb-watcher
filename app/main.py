# app/main.py
import os
import threading
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.staticfiles import StaticFiles

import scraper.scraper as scr
from app.routes import router as routes_router
from app.health import router as health_router
from scraper.error_reporting import configure_error_reporting, notify_exception

@asynccontextmanager
async def lifespan(app: FastAPI):
    scr.init_db()
    scr.log(
        f"[web] Paths: DB={os.path.abspath(scr.DB_PATH)} "
        f"profile={os.path.abspath(scr.CHROME_PROFILE_PATH) if scr.CHROME_PROFILE_PATH else ''} "
        f"cookies={os.path.abspath(scr.COOKIES_JSON_PATH)} "
        f"login_debug={os.path.abspath(scr.LOGIN_DEBUG_DIR)}"
    )
    
    scraper_thread = threading.Thread(target=scr.main_loop, daemon=True)
    scraper_thread.start()
    scr.log("[web] Background scraper thread started successfully")
    yield

app = FastAPI(title="Facebook Watcher Control Center", lifespan=lifespan)

# Configure error reporting (test-safe — no-op in test environments)
configure_error_reporting()

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    if not isinstance(exc, HTTPException):
        notify_exception(exc, context={"path": str(request.url), "method": request.method})
    
    from fastapi.responses import JSONResponse
    status_code = exc.status_code if isinstance(exc, HTTPException) else 500
    detail = exc.detail if isinstance(exc, HTTPException) else "Internal Server Error"
    return JSONResponse(status_code=status_code, content={"detail": detail})

app.mount("/static", StaticFiles(directory="static"), name="static")

# Include routes
app.include_router(health_router)
app.include_router(routes_router)
