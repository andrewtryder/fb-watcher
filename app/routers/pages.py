# app/routers/pages.py
"""Auth routes and top-level HTML pages."""

from fastapi import APIRouter, Request, Form, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth import (
    IS_TESTING,
    PASSWORD_HASH,
    clear_session_cookies,
    get_client_key,
    is_authenticated,
    issue_csrf_cookie,
    login_rate_limiter,
    set_session_cookie,
)
import hashlib

router = APIRouter()
templates = Jinja2Templates(directory="templates")


@router.get("/login", response_class=HTMLResponse)
def login_get(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": None})


@router.post("/login")
def login_post(request: Request, password: str = Form(...)):
    client_key = get_client_key(request)
    # The test suite's HTTP client always presents the same synthetic client
    # address and exercises many sequential logins (including intentional
    # wrong-password cases) against the same process-wide limiter, so
    # enforcement is disabled under FB_WATCHER_TESTING. LoginRateLimiter's
    # own logic is covered directly by unit tests instead.
    if not IS_TESTING and login_rate_limiter.is_locked(client_key):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Too many failed attempts. Please try again in a minute."},
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    submitted_hash = hashlib.sha256(password.encode()).hexdigest()
    if submitted_hash == PASSWORD_HASH:
        login_rate_limiter.record_success(client_key)
        response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
        set_session_cookie(response)
        issue_csrf_cookie(response)
        return response

    login_rate_limiter.record_failure(client_key)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": "Invalid Password"})


@router.get("/logout")
def logout():
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    clear_session_cookies(response)
    return response


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    if not is_authenticated(request):
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request=request, name="index.html")
