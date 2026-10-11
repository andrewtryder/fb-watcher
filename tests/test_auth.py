"""Unit tests for app/auth.py hardening: session token signing and the
login rate limiter. These test the primitives directly rather than through
HTTP, since the rate limiter is disabled at the HTTP layer during tests (see
app/routers/pages.py) to avoid cross-test interference from a shared
in-memory limiter and TestClient's constant synthetic client address.
"""

import hashlib
import hmac
import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import LoginRateLimiter


def test_session_token_is_hmac_not_raw_password_hash():
    import app.auth as auth

    raw_password_hash = hashlib.sha256(auth.WEB_PASSWORD.encode()).hexdigest()
    assert raw_password_hash == auth.PASSWORD_HASH

    # The cookie value must not simply be the password hash: it should be an
    # HMAC of that hash keyed by a separate secret.
    assert auth.SESSION_TOKEN != auth.PASSWORD_HASH
    expected = hmac.new(auth.SESSION_SECRET.encode(), auth.PASSWORD_HASH.encode(), hashlib.sha256).hexdigest()
    assert auth.SESSION_TOKEN == expected


def test_rate_limiter_locks_after_max_attempts():
    limiter = LoginRateLimiter(max_attempts=3, window_seconds=60, lockout_seconds=30)
    key = "1.2.3.4"

    assert limiter.is_locked(key) is False
    limiter.record_failure(key)
    limiter.record_failure(key)
    assert limiter.is_locked(key) is False

    limiter.record_failure(key)
    assert limiter.is_locked(key) is True


def test_rate_limiter_success_clears_failures():
    limiter = LoginRateLimiter(max_attempts=3, window_seconds=60, lockout_seconds=30)
    key = "1.2.3.4"

    limiter.record_failure(key)
    limiter.record_failure(key)
    limiter.record_success(key)

    # After a success, prior failures should not count toward the lockout.
    limiter.record_failure(key)
    assert limiter.is_locked(key) is False


def test_rate_limiter_lockout_expires():
    limiter = LoginRateLimiter(max_attempts=2, window_seconds=60, lockout_seconds=0.05)
    key = "1.2.3.4"

    limiter.record_failure(key)
    limiter.record_failure(key)
    assert limiter.is_locked(key) is True

    time.sleep(0.1)
    assert limiter.is_locked(key) is False


def test_rate_limiter_keys_are_independent():
    limiter = LoginRateLimiter(max_attempts=2, window_seconds=60, lockout_seconds=30)

    limiter.record_failure("1.1.1.1")
    limiter.record_failure("1.1.1.1")
    assert limiter.is_locked("1.1.1.1") is True
    assert limiter.is_locked("2.2.2.2") is False


@pytest.fixture
def csrf_app(monkeypatch):
    """A tiny standalone app exercising the real verify_csrf dependency with
    enforcement forced on (it's a no-op under FB_WATCHER_TESTING, which is
    set for the whole test suite -- see app/auth.py's docstring on
    verify_csrf for why).
    """
    import app.auth as auth

    monkeypatch.setattr(auth, "IS_TESTING", False)

    app_ = FastAPI()

    @app_.get("/read", dependencies=[Depends(auth.verify_csrf)])
    def read():
        return {"ok": True}

    @app_.post("/mutate", dependencies=[Depends(auth.verify_csrf)])
    def mutate():
        return {"ok": True}

    return TestClient(app_)


def test_csrf_safe_methods_are_never_checked(csrf_app):
    resp = csrf_app.get("/read")
    assert resp.status_code == 200


def test_csrf_rejects_mutation_with_no_cookie_or_header(csrf_app):
    resp = csrf_app.post("/mutate")
    assert resp.status_code == 403


def test_csrf_rejects_mutation_with_cookie_but_no_header(csrf_app):
    resp = csrf_app.post("/mutate", cookies={"csrf_token": "abc123"})
    assert resp.status_code == 403


def test_csrf_rejects_mismatched_cookie_and_header(csrf_app):
    resp = csrf_app.post(
        "/mutate",
        cookies={"csrf_token": "abc123"},
        headers={"X-CSRF-Token": "different"},
    )
    assert resp.status_code == 403


def test_csrf_accepts_matching_cookie_and_header(csrf_app):
    resp = csrf_app.post(
        "/mutate",
        cookies={"csrf_token": "abc123"},
        headers={"X-CSRF-Token": "abc123"},
    )
    assert resp.status_code == 200


def test_issue_csrf_cookie_sets_non_httponly_cookie():
    from starlette.responses import Response

    import app.auth as auth

    response = Response()
    auth.issue_csrf_cookie(response)
    set_cookie_header = response.headers.get("set-cookie")
    assert set_cookie_header is not None
    assert auth.CSRF_COOKIE_NAME in set_cookie_header
    assert "HttpOnly" not in set_cookie_header


def test_login_issues_matching_session_and_csrf_cookies(monkeypatch):
    monkeypatch.setenv("WEB_PASSWORD", "testpassword")
    from app.main import app as main_app

    client = TestClient(main_app)
    resp = client.post("/login", data={"password": "testpassword"}, follow_redirects=False)
    assert resp.status_code == 303
    assert "session_token" in resp.cookies
    assert "csrf_token" in resp.cookies
