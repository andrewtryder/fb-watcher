# app/main.py
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.staticfiles import StaticFiles
from scraper.db import init_db
from scraper.logging import log
from app.routers import router as routes_router
from app.health import router as health_router
from scraper.config import get_settings
from scraper.error_reporting import configure_error_reporting, notify_exception
from scraper.runner import ScraperRunner

scraper_runner = ScraperRunner()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    settings = get_settings()
    log(
        f"[web] Paths: DB={os.path.abspath(settings.DB_PATH)} "
        f"profile={os.path.abspath(settings.CHROME_PROFILE_PATH) if settings.CHROME_PROFILE_PATH else ''} "
        f"cookies={os.path.abspath(settings.COOKIES_JSON_PATH)} "
        f"login_debug={os.path.abspath(settings.LOGIN_DEBUG_DIR)}"
    )

    if settings.RUN_WORKER_IN_WEB_PROCESS:
        scraper_runner.start()
        log("[web] Background scraper thread started successfully")
    else:
        log(
            "[web] RUN_WORKER_IN_WEB_PROCESS=false; expecting the scraper loop to run "
            "as its own supervised process (worker.py)"
        )
    yield
    if settings.RUN_WORKER_IN_WEB_PROCESS:
        scraper_runner.stop()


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
