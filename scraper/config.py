# scraper/config.py
"""Process-wide bootstrap configuration.

`BootstrapSettings` holds everything derived from the environment (and the
local `.env` file) once at process startup: paths, credentials, feature
toggles that require a restart to change, etc. It's a plain, mutable
Pydantic model rather than a frozen one -- production code should treat the
singleton returned by `get_settings()` as read-only, but tests routinely
need to point `DB_PATH` at a temp file or force a credential/toggle for a
single test, and `override_settings()` below makes that an explicit,
self-restoring operation instead of monkeypatching module globals.

Settings that *can* change at runtime without a redeploy (SMTP creds,
interval tuning, vision quotas, notification provider -- everything editable
from the Settings UI) live in `scraper.settings.RuntimeSettings` instead,
loaded fresh from the `settings` DB table on every use.
"""
import os
import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

# Load .env file if it exists locally
env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if os.path.exists(env_path):
    with open(env_path, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version  # noqa: E402

# Not user-configurable, so it lives outside BootstrapSettings.
POST_ID_RE = re.compile(r"(?:/posts/|/permalink/|/share/[a-z]/|story_fbid=)([a-zA-Z0-9_-]+)")


def _default_cookies_json_path(chrome_profile_path: str) -> str:
    parent_dir = os.path.dirname(os.path.abspath(chrome_profile_path)) if chrome_profile_path else "."
    return os.path.join(parent_dir, "cookies.json")


class BootstrapSettings(BaseModel):
    """Static, environment-derived configuration loaded once at process startup."""

    model_config = ConfigDict(validate_assignment=False)

    TARGET_URL: Optional[str] = None
    TARGET_URLS: list[str] = Field(default_factory=list)
    CHROME_PROFILE_PATH: str = "/app/chrome-profile"
    honeybadger_key: Optional[str] = None
    KEYWORDS: list[str] = Field(default_factory=list)
    DB_PATH: str = "data/posts.db"
    COOKIES_JSON_PATH: str = ""
    LOGIN_DEBUG_DIR: str = ""
    MIN_INTERVAL_SECONDS: int = 240
    MAX_INTERVAL_SECONDS: int = 600
    HEADLESS: bool = False
    MAX_NEW_POSTS_PER_CYCLE: int = 25
    SCAN_TARGET_CANDIDATES: int = 25
    MAX_MATCHES_PER_CYCLE: int = 5
    UNMATCHED_RECHECK_HOURS: int = 48
    FB_EMAIL: str = ""
    FB_PASSWORD: str = ""
    SMTP_SERVER: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    ALERT_RECIPIENT: str = ""
    GOOGLE_VISION_ENABLED: bool = True
    AZURE_VISION_ENABLED: bool = True
    VISION_ON_TEXT_MISS: bool = True
    AZURE_VISION_MONTHLY_LIMIT: int = 5000
    GOOGLE_VISION_MONTHLY_LIMIT: int = 1000
    VISION_MAX_IMAGES_PER_POST: int = 2
    # True (default): the web process also starts the scraper loop as a
    # background thread (scraper.runner.ScraperRunner) -- the historical,
    # single-process behavior, and what local dev (`python main.py` alone)
    # still gets out of the box. Set to false when the scraper loop is run
    # as its own OS process instead (worker.py, supervised alongside the
    # web process by supervisor.py -- see README's "Process split"
    # section); leaving this true in that setup would double-run the
    # scrape loop.
    RUN_WORKER_IN_WEB_PROCESS: bool = True

    @classmethod
    def load_from_env(cls) -> "BootstrapSettings":
        """Read the current process environment into a fresh settings object.

        Mirrors the historical env-parsing rules exactly (legacy env var
        aliases, quote-stripping, etc.) so behavior is unchanged from before
        this was a Pydantic model.
        """
        target_url = os.getenv("TARGET_URL")
        target_urls_str = os.getenv("TARGET_URLS", "")
        if target_urls_str:
            target_urls = [url.strip() for url in target_urls_str.split(",") if url.strip()]
        elif target_url:
            target_urls = [target_url]
        else:
            target_urls = []

        chrome_profile_path = os.getenv(
            "CHROME_PROFILE_PATH", os.getenv("FIREFOX_PROFILE_PATH", "/app/chrome-profile")
        ).strip("'\"")

        cookies_json_path = os.getenv("COOKIES_JSON_PATH", "").strip("'\"")
        if not cookies_json_path:
            cookies_json_path = _default_cookies_json_path(chrome_profile_path)

        login_debug_dir = os.getenv("LOGIN_DEBUG_DIR", "").strip("'\"")
        if not login_debug_dir:
            login_debug_dir = "/data/debug/login" if os.getenv("FLY_APP_NAME") else "data/debug/login"

        return cls(
            TARGET_URL=target_url,
            TARGET_URLS=target_urls,
            CHROME_PROFILE_PATH=chrome_profile_path,
            honeybadger_key=os.getenv("HONEYBADGER_API_KEY"),
            KEYWORDS=[k.strip().lower() for k in os.getenv("KEYWORDS", "").split(",") if k.strip()],
            DB_PATH=os.getenv("DB_PATH", "data/posts.db").strip("'\""),
            COOKIES_JSON_PATH=cookies_json_path,
            LOGIN_DEBUG_DIR=login_debug_dir,
            MIN_INTERVAL_SECONDS=int(os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240"))),
            MAX_INTERVAL_SECONDS=int(os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600"))),
            HEADLESS=os.getenv("HEADLESS", "0") == "1" or os.getenv("FIREFOX_HEADLESS", "0") == "1",
            MAX_NEW_POSTS_PER_CYCLE=int(os.getenv("MAX_NEW_POSTS_PER_CYCLE", "25")),
            SCAN_TARGET_CANDIDATES=int(os.getenv("SCAN_TARGET_CANDIDATES", os.getenv("MAX_NEW_POSTS_PER_CYCLE", "25"))),
            MAX_MATCHES_PER_CYCLE=int(os.getenv("MAX_MATCHES_PER_CYCLE", os.getenv("MAX_NEW_POSTS_PER_CYCLE", "5"))),
            UNMATCHED_RECHECK_HOURS=int(os.getenv("UNMATCHED_RECHECK_HOURS", "48")),
            FB_EMAIL=os.getenv("FB_EMAIL", "").strip("'\""),
            FB_PASSWORD=os.getenv("FB_PASSWORD", "").strip("'\""),
            SMTP_SERVER=os.getenv("SMTP_SERVER", "smtp.gmail.com").strip("'\""),
            SMTP_PORT=int(os.getenv("SMTP_PORT", "587")),
            SMTP_USER=os.getenv("SMTP_USER", "").strip("'\""),
            SMTP_PASSWORD=os.getenv("SMTP_PASSWORD", "").strip("'\""),
            ALERT_RECIPIENT=os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")).strip("'\""),
            GOOGLE_VISION_ENABLED=os.getenv("GOOGLE_VISION_ENABLED", "1").strip().lower() not in ("0", "false"),
            AZURE_VISION_ENABLED=os.getenv("AZURE_VISION_ENABLED", "1").strip().lower() not in ("0", "false"),
            VISION_ON_TEXT_MISS=os.getenv("VISION_ON_TEXT_MISS", "1").strip().lower() not in ("0", "false"),
            AZURE_VISION_MONTHLY_LIMIT=int(os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000")),
            GOOGLE_VISION_MONTHLY_LIMIT=int(os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000")),
            VISION_MAX_IMAGES_PER_POST=int(os.getenv("VISION_MAX_IMAGES_PER_POST", "2")),
            RUN_WORKER_IN_WEB_PROCESS=os.getenv("RUN_WORKER_IN_WEB_PROCESS", "1").strip().lower() not in ("0", "false"),
        )


_settings: BootstrapSettings = BootstrapSettings.load_from_env()

# Configure error reporting via centralized, test-safe wrapper. Deferred
# until after the singleton exists (not a bare configure call) so that
# tests which import scraper.config never accidentally initialise
# Honeybadger.
try:
    from scraper.error_reporting import configure_error_reporting
    configure_error_reporting()
except Exception as _er_exc:
    import logging as _logging
    _logging.getLogger(__name__).warning("[config] Could not configure error reporting: %s", _er_exc)


def get_settings() -> BootstrapSettings:
    """Return the process-wide BootstrapSettings singleton."""
    return _settings


def set_settings(new_settings: BootstrapSettings) -> None:
    """Replace the process-wide BootstrapSettings singleton outright."""
    global _settings
    _settings = new_settings


def reload_settings() -> BootstrapSettings:
    """Re-derive settings from the current environment and install them as
    the new singleton. Mainly for tests that mutate `os.environ` and want to
    exercise the real env-parsing logic in `load_from_env()`."""
    set_settings(BootstrapSettings.load_from_env())
    return _settings


class override_settings:
    """Context manager that temporarily overrides fields on the live
    BootstrapSettings singleton, restoring the previous values on exit.

    Preferred over patching individual module attributes:

        with override_settings(DB_PATH=str(tmp_path / "test.db")):
            ...
    """

    def __init__(self, **overrides):
        self._overrides = overrides
        self._previous: dict = {}

    def __enter__(self) -> BootstrapSettings:
        settings = get_settings()
        for key, value in self._overrides.items():
            self._previous[key] = getattr(settings, key)
            setattr(settings, key, value)
        return settings

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        settings = get_settings()
        for key, value in self._previous.items():
            setattr(settings, key, value)


def __getattr__(name):
    """Module-level attribute access (PEP 562) so existing call sites like
    `getattr(config, "DB_PATH", ...)` keep working transparently against the
    live BootstrapSettings singleton, without needing every caller updated
    to call `get_settings()` directly. `SESSION_STATUS`/`LAST_RUN` proxy to
    the separate thread-safe runtime state singleton, since those change on
    every scrape cycle rather than being bootstrap config.
    """
    if name.startswith("__"):
        raise AttributeError(name)
    if name == "SESSION_STATUS":
        from scraper.runtime_state import runtime_state
        return runtime_state.get_session_status()
    if name == "LAST_RUN":
        from scraper.runtime_state import runtime_state
        return runtime_state.get_last_run()
    settings = get_settings()
    if name in BootstrapSettings.model_fields:
        return getattr(settings, name)
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = list(BootstrapSettings.model_fields.keys()) + [
    "BootstrapSettings",
    "get_settings",
    "set_settings",
    "reload_settings",
    "override_settings",
    "POST_ID_RE",
    "FACEBOOK_MOBILE_URL",
    "MOBILE_USER_AGENT",
    "get_chrome_major_version",
    # SESSION_STATUS and LAST_RUN are also available (proxied to
    # scraper.runtime_state via __getattr__ above) but are intentionally
    # left out of __all__ since they aren't real module attributes and
    # static analysis can't see them there.
]
