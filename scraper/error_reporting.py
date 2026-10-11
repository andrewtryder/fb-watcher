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
import threading
import time

_logger = logging.getLogger(__name__)

# Alert throttling and deduplication state
_ALERT_THROTTLE_LOCK = threading.Lock()
_RECENT_ALERTS: dict[str, dict] = {}
DEFAULT_THROTTLE_WINDOW_SECONDS: float = 900.0  # 15 minutes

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

# Honeybadger SDK default sensitive-field filters preserved alongside application secrets
DEFAULT_PARAMS_FILTERS: tuple[str, ...] = (
    "password",
    "password_confirmation",
    "credit_card",
    "CSRF_COOKIE",
)

APP_SENSITIVE_PARAMS: tuple[str, ...] = (
    "fb_password",
    "web_password",
    "session_secret",
    "smtp_password",
    "pushover_app_key",
    "pushover_user_key",
    "google_vision_api_key",
    "azure_vision_key",
    "azure_vision_key_secondary",
    "honeybadger_api_key",
    "fly_api_token",
    "api_key",
    "secret",
    "token",
    "cookie",
    "session_token",
    "csrf_token",
    "authorization",
)

SENSITIVE_PARAMS_FILTERS: list[str] = list(dict.fromkeys(DEFAULT_PARAMS_FILTERS + APP_SENSITIVE_PARAMS))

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

        honeybadger.configure(
            api_key=api_key,
            params_filters=SENSITIVE_PARAMS_FILTERS,
        )
        _configured = True
        _logger.info("[error_reporting] Honeybadger configured with key %s***", api_key[:4])
        return True
    except Exception as exc:
        _logger.warning("[error_reporting] Failed to configure Honeybadger: %s", exc)
        return False


def sanitize_exception(exc: BaseException) -> BaseException:
    """Return an exception with any sensitive tokens in its string arguments redacted."""
    from scraper.logging import redact_message

    if not exc.args:
        return exc
    sanitized_args = tuple(redact_message(str(arg)) if isinstance(arg, str) else arg for arg in exc.args)
    if sanitized_args == exc.args:
        return exc
    try:
        new_exc = type(exc)(*sanitized_args)
        new_exc.__traceback__ = exc.__traceback__
        return new_exc
    except Exception:
        return exc


def get_alert_fingerprint(exc: BaseException, context: dict | None) -> str:
    """Generate a stable fingerprint for an exception and its operational context."""
    from scraper.logging import redact_message

    component = context.get("component", "") if context else ""
    phase = context.get("phase", "") if context else ""
    db_op = context.get("db_op", "") if context else ""
    group = context.get("group", "") if context else ""
    exc_type = type(exc).__qualname__
    exc_msg = redact_message(str(exc)[:200])
    return f"{exc_type}:{exc_msg}:{component}:{phase}:{db_op}:{group}"


def should_throttle_alert(
    fingerprint: str, window_seconds: float = DEFAULT_THROTTLE_WINDOW_SECONDS
) -> tuple[bool, int]:
    """Check if an alert should be suppressed due to recent duplication.

    Returns (should_throttle, suppressed_count).
    """
    now = time.time()
    with _ALERT_THROTTLE_LOCK:
        entry = _RECENT_ALERTS.get(fingerprint)
        if entry is None:
            _RECENT_ALERTS[fingerprint] = {"last_sent": now, "suppressed_count": 0}
            return False, 0

        last_sent = entry["last_sent"]
        if now - last_sent < window_seconds:
            entry["suppressed_count"] += 1
            return True, entry["suppressed_count"]

        suppressed = entry["suppressed_count"]
        entry["last_sent"] = now
        entry["suppressed_count"] = 0
        return False, suppressed


def clear_alert_rate_limits() -> None:
    """Clear in-memory alert rate limit history."""
    with _ALERT_THROTTLE_LOCK:
        _RECENT_ALERTS.clear()


def notify_exception(
    exc: BaseException,
    *,
    context: dict | None = None,
    force: bool = False,
    throttle_window_seconds: float = DEFAULT_THROTTLE_WINDOW_SECONDS,
) -> bool:
    """Report an exception to Honeybadger with rate-limiting and secret redaction.

    - Returns True if the notification was actually sent.
    - Returns False if disabled (test env, no API key), rate-limited/suppressed, or if the call failed.
    - Never raises — all errors are caught and logged locally.
    - Never calls honeybadger.notify() in a test environment.
    """
    if not error_reporting_enabled():
        _logger.debug("[error_reporting] Skipping Honeybadger notification (disabled). exc=%s", exc)
        return False

    # Redact sensitive credentials/tokens from context and exception before reporting
    from scraper.logging import redact_dict, redact_message

    sanitized_context = redact_dict(context) if context else {}
    sanitized_exc = sanitize_exception(exc)

    fingerprint = get_alert_fingerprint(sanitized_exc, sanitized_context)
    if not force:
        throttled, suppressed = should_throttle_alert(fingerprint, throttle_window_seconds)
        if throttled:
            _logger.info(
                "[error_reporting] Throttled repeated Honeybadger alert for %s (suppressed %d times)",
                fingerprint,
                suppressed,
            )
            return False
        if suppressed > 0:
            sanitized_context["_throttled_occurrences_suppressed"] = suppressed

    try:
        from honeybadger import honeybadger  # type: ignore[import]

        if not _configured:
            configure_error_reporting()
        kwargs: dict = {}
        if sanitized_context:
            kwargs["context"] = sanitized_context
        honeybadger.notify(sanitized_exc, **kwargs)
        return True
    except Exception as notify_exc:
        _logger.warning(
            "[error_reporting] Honeybadger.notify() failed: %s (original exc: %s)",
            redact_message(str(notify_exc)),
            redact_message(str(exc)),
        )
        return False
