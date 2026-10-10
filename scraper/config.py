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


def load_dotenv_if_present(env_path: Optional[str] = None) -> None:
    """Load key-value pairs from a local .env file into os.environ if present.

    Only sets keys that are not already present in os.environ (preserves real
    process environment overrides). Strips quotes and ignores comments/blank lines.
    """
    if env_path is None:
        env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    key_clean = key.strip()
                    val_clean = val.strip().strip("'\"")
                    os.environ.setdefault(key_clean, val_clean)


load_dotenv_if_present()


def parse_env_str(name: str, default: str = "", aliases: Optional[list[str]] = None) -> str:
    """Read a stripped string from env, checking aliases if name is unset or empty."""
    candidates = [name] + (aliases or [])
    for key in candidates:
        val = os.getenv(key)
        if val is not None:
            clean = val.strip("'\"").strip()
            if clean:
                return clean
    return default


def parse_env_int(name: str, default: int, aliases: Optional[list[str]] = None) -> int:
    """Read an integer from env, checking aliases and falling back if invalid."""
    candidates = [name] + (aliases or [])
    for key in candidates:
        val = os.getenv(key)
        if val is not None:
            clean = val.strip("'\"").strip()
            if clean:
                try:
                    return int(clean)
                except ValueError:
                    pass
    return default


def parse_env_bool(name: str, default: bool, aliases: Optional[list[str]] = None) -> bool:
    """Read a boolean from env, accepting 1/true/yes/on vs 0/false/no/off."""
    candidates = [name] + (aliases or [])
    for key in candidates:
        val = os.getenv(key)
        if val is not None:
            clean = val.strip("'\"").strip().lower()
            if clean in ("1", "true", "yes", "on"):
                return True
            if clean in ("0", "false", "no", "off"):
                return False
    return default


def parse_env_list(name: str, default: Optional[list[str]] = None) -> list[str]:
    """Read a comma-separated list of strings from env."""
    val = os.getenv(name)
    if val is not None:
        return [item.strip() for item in val.split(",") if item.strip()]
    return default or []


from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version  # noqa: E402
from pydantic import field_validator  # noqa: E402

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
    REUSE_BROWSER: bool = True
    BROWSER_MAX_CYCLES: int = 10
    BROWSER_MAX_AGE_SECONDS: int = 3600
    BROWSER_MAX_ATTEMPTS: int = 3
    PUSHOVER_USER_KEY: str = ""
    PUSHOVER_APP_KEY: str = ""
    AZURE_VISION_ENDPOINT: str = ""
    AZURE_VISION_API_VERSION: str = "2023-10-01"

    @field_validator("SMTP_PORT")
    @classmethod
    def validate_smtp_port(cls, v: int) -> int:
        if v <= 0 or v > 65535:
            raise ValueError(f"Invalid SMTP_PORT: {v}")
        return v

    @field_validator("MIN_INTERVAL_SECONDS")
    @classmethod
    def validate_min_interval(cls, v: int) -> int:
        if v < 10:
            raise ValueError(f"MIN_INTERVAL_SECONDS must be at least 10, got {v}")
        return v

    @classmethod
    def load_from_env(cls) -> "BootstrapSettings":
        """Read the current process environment into a fresh settings object.

        Mirrors the historical env-parsing rules exactly (legacy env var
        aliases, quote-stripping, etc.) so behavior is unchanged from before
        this was a Pydantic model.
        """
        target_url = parse_env_str("TARGET_URL", "") or None
        target_urls_list = parse_env_list("TARGET_URLS")
        if not target_urls_list and target_url:
            target_urls_list = [target_url]

        chrome_profile_path = parse_env_str(
            "CHROME_PROFILE_PATH", "/app/chrome-profile", aliases=["FIREFOX_PROFILE_PATH"]
        )

        cookies_json_path = parse_env_str("COOKIES_JSON_PATH", "")
        if not cookies_json_path:
            cookies_json_path = _default_cookies_json_path(chrome_profile_path)

        login_debug_dir = parse_env_str("LOGIN_DEBUG_DIR", "")
        if not login_debug_dir:
            login_debug_dir = "/data/debug/login" if os.getenv("FLY_APP_NAME") else "data/debug/login"

        smtp_user = parse_env_str("SMTP_USER", "")
        alert_recipient = parse_env_str("ALERT_RECIPIENT", smtp_user)

        return cls(
            TARGET_URL=target_url,
            TARGET_URLS=target_urls_list,
            CHROME_PROFILE_PATH=chrome_profile_path,
            honeybadger_key=parse_env_str("HONEYBADGER_API_KEY", "") or None,
            KEYWORDS=[k.lower() for k in parse_env_list("KEYWORDS")],
            DB_PATH=parse_env_str("DB_PATH", "data/posts.db"),
            COOKIES_JSON_PATH=cookies_json_path,
            LOGIN_DEBUG_DIR=login_debug_dir,
            MIN_INTERVAL_SECONDS=parse_env_int("MIN_INTERVAL_SECONDS", 240, aliases=["CYCLE_MIN_SECONDS"]),
            MAX_INTERVAL_SECONDS=parse_env_int("MAX_INTERVAL_SECONDS", 600, aliases=["CYCLE_MAX_SECONDS"]),
            HEADLESS=parse_env_bool("HEADLESS", False, aliases=["FIREFOX_HEADLESS"]),
            MAX_NEW_POSTS_PER_CYCLE=parse_env_int("MAX_NEW_POSTS_PER_CYCLE", 25),
            SCAN_TARGET_CANDIDATES=parse_env_int("SCAN_TARGET_CANDIDATES", 25, aliases=["MAX_NEW_POSTS_PER_CYCLE"]),
            MAX_MATCHES_PER_CYCLE=parse_env_int("MAX_MATCHES_PER_CYCLE", 5, aliases=["MAX_NEW_POSTS_PER_CYCLE"]),
            UNMATCHED_RECHECK_HOURS=parse_env_int("UNMATCHED_RECHECK_HOURS", 48),
            FB_EMAIL=parse_env_str("FB_EMAIL", ""),
            FB_PASSWORD=parse_env_str("FB_PASSWORD", ""),
            SMTP_SERVER=parse_env_str("SMTP_SERVER", "smtp.gmail.com"),
            SMTP_PORT=parse_env_int("SMTP_PORT", 587),
            SMTP_USER=smtp_user,
            SMTP_PASSWORD=parse_env_str("SMTP_PASSWORD", ""),
            ALERT_RECIPIENT=alert_recipient,
            GOOGLE_VISION_ENABLED=parse_env_bool("GOOGLE_VISION_ENABLED", True),
            AZURE_VISION_ENABLED=parse_env_bool("AZURE_VISION_ENABLED", True),
            VISION_ON_TEXT_MISS=parse_env_bool("VISION_ON_TEXT_MISS", True),
            AZURE_VISION_MONTHLY_LIMIT=parse_env_int("AZURE_VISION_MONTHLY_LIMIT", 5000),
            GOOGLE_VISION_MONTHLY_LIMIT=parse_env_int("GOOGLE_VISION_MONTHLY_LIMIT", 1000),
            VISION_MAX_IMAGES_PER_POST=parse_env_int("VISION_MAX_IMAGES_PER_POST", 2),
            RUN_WORKER_IN_WEB_PROCESS=parse_env_bool("RUN_WORKER_IN_WEB_PROCESS", True),
            REUSE_BROWSER=parse_env_bool("REUSE_BROWSER", True),
            BROWSER_MAX_CYCLES=parse_env_int("BROWSER_MAX_CYCLES", 10),
            BROWSER_MAX_AGE_SECONDS=parse_env_int("BROWSER_MAX_AGE_SECONDS", 3600),
            BROWSER_MAX_ATTEMPTS=parse_env_int("BROWSER_MAX_ATTEMPTS", 3),
            PUSHOVER_USER_KEY=parse_env_str("PUSHOVER_USER_KEY", ""),
            PUSHOVER_APP_KEY=parse_env_str("PUSHOVER_APP_KEY", ""),
            AZURE_VISION_ENDPOINT=parse_env_str("AZURE_VISION_ENDPOINT", ""),
            AZURE_VISION_API_VERSION=parse_env_str("AZURE_VISION_API_VERSION", "2023-10-01"),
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
    "load_dotenv_if_present",
    "parse_env_str",
    "parse_env_int",
    "parse_env_bool",
    "parse_env_list",
    "POST_ID_RE",
    "FACEBOOK_MOBILE_URL",
    "MOBILE_USER_AGENT",
    "get_chrome_major_version",
    # SESSION_STATUS and LAST_RUN are also available (proxied to
    # scraper.runtime_state via __getattr__ above) but are intentionally
    # left out of __all__ since they aren't real module attributes and
    # static analysis can't see them there.
]
