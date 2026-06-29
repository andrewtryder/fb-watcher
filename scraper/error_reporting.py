# scraper/error_reporting.py
"""
Centralized error-reporting wrapper.

All Honeybadger configuration and notification calls must go through this module.
Direct calls to honeybadger.configure() or honeybadger.notify() outside this
module are forbidden — the test suite enforces this.

Test-safety contract:
  - If is_test_environment() returns True, Honeybadger is never configured
    or notified even if HONEYBADGER_API_KEY is set.
  - Set FB_WATCHER_ENABLE_HONEYBADGER_IN_TESTS=1 only in CI integration
    tests that explicitly want real Honeybadger traffic.
"""

import logging
import os
import sys

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Test detection
# ---------------------------------------------------------------------------

def is_test_environment() -> bool:
    """
    Return True if we are running inside a test environment.

    Detection order (any single condition is sufficient):
      1. FB_WATCHER_TESTING=1 env var
      2. PYTEST_CURRENT_TEST env var is present (set by pytest automatically)
      3. "pytest" is present in sys.modules
      4. ENV=test or APP_ENV=test
      5. CI=true AND FB_WATCHER_ENABLE_HONEYBADGER_IN_TESTS is not set to "1"

    An explicit opt-in via FB_WATCHER_ENABLE_HONEYBADGER_IN_TESTS=1 overrides
    conditions 1–5 only for CI (condition 5). It does NOT override conditions
    1–4.
    """
    # Explicit testing flag (highest priority — always wins)
    if os.environ.get("FB_WATCHER_TESTING", "0") == "1":
        return True

    # pytest sets this automatically for the currently running test
    if "PYTEST_CURRENT_TEST" in os.environ:
        return True

    # pytest module is loaded in this process
    if "pytest" in sys.modules:
        return True

    # Conventional ENV/APP_ENV markers
    env_val = os.environ.get("ENV", "").strip().lower()
    app_env_val = os.environ.get("APP_ENV", "").strip().lower()
    if env_val in ("test", "testing") or app_env_val in ("test", "testing"):
        return True

    # CI=true without explicit opt-in
    if os.environ.get("CI", "").strip().lower() in ("true", "1"):
        if os.environ.get("FB_WATCHER_ENABLE_HONEYBADGER_IN_TESTS", "0") != "1":
            return True

    return False


# ---------------------------------------------------------------------------
# Enable check
# ---------------------------------------------------------------------------

def error_reporting_enabled() -> bool:
    """
    Return True only if Honeybadger should be active.

    Conditions: API key is set AND we are not in a test environment.
    """
    if is_test_environment():
        return False
    api_key = os.environ.get("HONEYBADGER_API_KEY", "").strip().strip("'\"")
    return bool(api_key)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_configured = False


def configure_error_reporting() -> bool:
    """
    Configure Honeybadger if appropriate.

    - Never calls honeybadger.configure() in a test environment.
    - Safe to call multiple times (idempotent after first successful call).
    - Returns True if Honeybadger was successfully configured, False otherwise.
    """
    global _configured

    if is_test_environment():
        _logger.debug("[error_reporting] Test environment detected — Honeybadger NOT configured")
        return False

    api_key = os.environ.get("HONEYBADGER_API_KEY", "").strip().strip("'\"")
    if not api_key:
        return False

    if _configured:
        return True

    try:
        from honeybadger import honeybadger  # type: ignore[import]
        honeybadger.configure(api_key=api_key)
        _configured = True
        _logger.info("[error_reporting] Honeybadger configured with key %s***", api_key[:4])
        return True
    except Exception as exc:
        _logger.warning("[error_reporting] Failed to configure Honeybadger: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Notification
# ---------------------------------------------------------------------------

def notify_exception(exc: BaseException, *, context: dict | None = None) -> bool:
    """
    Report an exception to Honeybadger.

    - Returns True if the notification was actually sent.
    - Returns False if disabled (test env, no API key) or if the call failed.
    - Never raises — all errors are caught and logged locally.
    - Never calls honeybadger.notify() in a test environment.
    """
    if not error_reporting_enabled():
        _logger.debug(
            "[error_reporting] Skipping Honeybadger notification (disabled). exc=%s", exc
        )
        return False

    try:
        from honeybadger import honeybadger  # type: ignore[import]
        if not _configured:
            configure_error_reporting()
        kwargs: dict = {}
        if context:
            kwargs["context"] = context
        honeybadger.notify(exc, **kwargs)
        return True
    except Exception as notify_exc:
        _logger.warning(
            "[error_reporting] Honeybadger.notify() failed: %s (original exc: %s)",
            notify_exc,
            exc,
        )
        return False
