# app/auth.py
import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque

from fastapi import Request, HTTPException, status

from scraper.logging import log
from scraper.config import load_dotenv_if_present, parse_env_str

load_dotenv_if_present()

SESSION_COOKIE_NAME = "session_token"
SESSION_COOKIE_MAX_AGE = 30 * 24 * 60 * 60  # 30 days

CSRF_COOKIE_NAME = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# A Fly.io machine always has FLY_APP_NAME set; treat that (or an explicit
# ENVIRONMENT=production) as "this is a real deployment", which is when we
# refuse to fall back to an insecure default password and start requiring
# secure cookies.
IS_PRODUCTION = (
    bool(os.environ.get("FLY_APP_NAME")) or os.environ.get("ENVIRONMENT", "").strip().lower() == "production"
)
IS_TESTING = os.environ.get("FB_WATCHER_TESTING") == "1"


def _resolve_web_password() -> str:
    raw = parse_env_str("WEB_PASSWORD", "")
    if raw:
        return raw
    if IS_PRODUCTION:
        raise RuntimeError(
            "WEB_PASSWORD environment variable must be set in production. "
            "Refusing to start with an insecure default dashboard password."
        )
    log(
        "[auth] WARNING: WEB_PASSWORD is not set. Falling back to the default "
        "development password 'watcher123'. Set WEB_PASSWORD before deploying."
    )
    return "watcher123"


def _resolve_session_secret() -> str:
    raw = parse_env_str("SESSION_SECRET", "")
    if raw:
        return raw
    if IS_PRODUCTION:
        raise RuntimeError(
            "SESSION_SECRET environment variable must be set in production so that "
            "session cookies remain valid across restarts and are not guessable."
        )
    log(
        "[auth] WARNING: SESSION_SECRET is not set. Generated an ephemeral secret for "
        "this process; existing sessions will be invalidated on every restart. "
        "Set SESSION_SECRET for persistent sessions."
    )
    return secrets.token_hex(32)


WEB_PASSWORD = _resolve_web_password()
PASSWORD_HASH = hashlib.sha256(WEB_PASSWORD.encode()).hexdigest()
SESSION_SECRET = _resolve_session_secret()

# The cookie value is an HMAC of the password hash keyed by a *separate*
# secret, rather than the raw password hash itself. This means the cookie no
# longer directly discloses the password hash and cannot be forged without
# knowing SESSION_SECRET, which is never sent to the client.
SESSION_TOKEN = hmac.new(SESSION_SECRET.encode(), PASSWORD_HASH.encode(), hashlib.sha256).hexdigest()


def is_authenticated(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return False
    return hmac.compare_digest(token, SESSION_TOKEN)


def verify_api_auth(request: Request):
    if not is_authenticated(request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")


def set_session_cookie(response) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=SESSION_TOKEN,
        max_age=SESSION_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=IS_PRODUCTION,
    )


def issue_csrf_cookie(response) -> None:
    """Set a fresh double-submit CSRF cookie alongside the session cookie.

    Unlike the session cookie, this one is deliberately *not* httponly: the
    frontend JS reads it and echoes it back as the X-CSRF-Token header on
    mutating requests. A cross-site attacker can trigger a form/fetch
    submission with the browser's cookies attached, but cannot read the
    cookie's value from another origin (blocked by the same-origin policy),
    so they cannot produce a matching header.
    """
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=secrets.token_urlsafe(32),
        max_age=SESSION_COOKIE_MAX_AGE,
        httponly=False,
        samesite="lax",
        secure=IS_PRODUCTION,
    )


def clear_session_cookies(response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME)
    response.delete_cookie(CSRF_COOKIE_NAME)


def verify_csrf(request: Request) -> None:
    """Double-submit CSRF check for mutating requests.

    Safe methods (GET/HEAD/OPTIONS) are never checked. Disabled under
    FB_WATCHER_TESTING for the same reason the login rate limiter is: the
    test suite injects the session cookie directly (bypassing /login) across
    many call sites, so it never has a matching csrf_token cookie to send.
    The check itself is exercised directly in tests/test_auth.py instead.
    """
    if IS_TESTING:
        return
    if request.method.upper() in SAFE_METHODS:
        return

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if not cookie_token or not header_token or not hmac.compare_digest(cookie_token, header_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid CSRF token",
        )


class LoginRateLimiter:
    """Simple in-memory sliding-window limiter for the /login endpoint.

    Not a substitute for a real WAF/rate-limiter in front of the app, but it
    stops trivial unthrottled password-guessing against the single shared
    dashboard password.
    """

    def __init__(self, max_attempts: int = 5, window_seconds: float = 60.0, lockout_seconds: float = 60.0):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self._attempts: dict[str, deque] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> None:
        attempts = self._attempts[key]
        while attempts and now - attempts[0] > self.window_seconds:
            attempts.popleft()

    def is_locked(self, key: str) -> bool:
        with self._lock:
            locked_until = self._locked_until.get(key)
            if locked_until is None:
                return False
            if time.monotonic() >= locked_until:
                del self._locked_until[key]
                return False
            return True

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._prune(key, now)
            attempts = self._attempts[key]
            attempts.append(now)
            if len(attempts) >= self.max_attempts:
                self._locked_until[key] = now + self.lockout_seconds
                attempts.clear()

    def record_success(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)
            self._locked_until.pop(key, None)


login_rate_limiter = LoginRateLimiter()


def get_client_key(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"
