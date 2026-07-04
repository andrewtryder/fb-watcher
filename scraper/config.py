# scraper/config.py
import os
import re
import sys

# Load .env file if it exists locally
env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if os.path.exists(env_path):
    with open(env_path, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

# Store configurations in a private dictionary so module-level __getattr__ intercepts all access
import typing

TARGET_URL: typing.Optional[str]
TARGET_URLS: list[str]
CHROME_PROFILE_PATH: str
honeybadger_key: typing.Optional[str]
KEYWORDS: list[str]
DB_PATH: str
COOKIES_JSON_PATH: str
LOGIN_DEBUG_DIR: str
MIN_INTERVAL_SECONDS: int
MAX_INTERVAL_SECONDS: int
HEADLESS: bool
MAX_NEW_POSTS_PER_CYCLE: int
FB_EMAIL: str
FB_PASSWORD: str
POST_ID_RE: re.Pattern
SMTP_SERVER: str
SMTP_PORT: int
SMTP_USER: str
SMTP_PASSWORD: str
ALERT_RECIPIENT: str
GOOGLE_VISION_ENABLED: bool
AZURE_VISION_ENABLED: bool
VISION_ON_TEXT_MISS: bool
AZURE_VISION_MONTHLY_LIMIT: int
GOOGLE_VISION_MONTHLY_LIMIT: int
VISION_MAX_IMAGES_PER_POST: int
LAST_RUN: typing.Optional[float]
SESSION_STATUS: str

_values = {}

_values["TARGET_URL"] = os.getenv("TARGET_URL")
TARGET_URLS_STR = os.getenv("TARGET_URLS", "")
if TARGET_URLS_STR:
    _values["TARGET_URLS"] = [url.strip() for url in TARGET_URLS_STR.split(",") if url.strip()]
elif _values["TARGET_URL"]:
    _values["TARGET_URLS"] = [_values["TARGET_URL"]]
else:
    _values["TARGET_URLS"] = []

_values["CHROME_PROFILE_PATH"] = os.getenv(
    "CHROME_PROFILE_PATH", os.getenv("FIREFOX_PROFILE_PATH", "/app/chrome-profile")
).strip("'\"")

from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version

honeybadger_key = os.getenv("HONEYBADGER_API_KEY")
_values["honeybadger_key"] = honeybadger_key

# Configure error reporting via centralized, test-safe wrapper.
# This is intentionally deferred (not a bare configure call) so that tests
# which import scraper.config are never accidentally initialising Honeybadger.
try:
    from scraper.error_reporting import configure_error_reporting
    configure_error_reporting()
except Exception as _er_exc:
    import logging as _logging
    _logging.getLogger(__name__).warning("[config] Could not configure error reporting: %s", _er_exc)

_values["KEYWORDS"] = [
    k.strip().lower()
    for k in os.getenv("KEYWORDS", "").split(",")
    if k.strip()
]

_values["DB_PATH"] = os.getenv("DB_PATH", "data/posts.db").strip("'\"")

def _default_cookies_json_path() -> str:
    # Use dynamically resolved CHROME_PROFILE_PATH to support test monkeypatching
    try:
        profile_path = sys.modules[__name__].CHROME_PROFILE_PATH
    except AttributeError:
        profile_path = _values.get("CHROME_PROFILE_PATH", "/app/chrome-profile")
    parent_dir = os.path.dirname(os.path.abspath(profile_path)) if profile_path else "."
    return os.path.join(parent_dir, "cookies.json")

_values["COOKIES_JSON_PATH"] = os.getenv("COOKIES_JSON_PATH", "").strip("'\"")
if not _values["COOKIES_JSON_PATH"]:
    _values["COOKIES_JSON_PATH"] = _default_cookies_json_path()

_values["LOGIN_DEBUG_DIR"] = os.getenv("LOGIN_DEBUG_DIR", "").strip("'\"")
if not _values["LOGIN_DEBUG_DIR"]:
    _values["LOGIN_DEBUG_DIR"] = "/data/debug/login" if os.getenv("FLY_APP_NAME") else "data/debug/login"

_values["MIN_INTERVAL_SECONDS"] = int(os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240")))
_values["MAX_INTERVAL_SECONDS"] = int(os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600")))
_values["HEADLESS"] = os.getenv("HEADLESS", "0") == "1" or os.getenv("FIREFOX_HEADLESS", "0") == "1"
_values["MAX_NEW_POSTS_PER_CYCLE"] = int(os.getenv("MAX_NEW_POSTS_PER_CYCLE", "5"))
_values["FB_EMAIL"] = os.getenv("FB_EMAIL", "").strip("'\"")
_values["FB_PASSWORD"] = os.getenv("FB_PASSWORD", "").strip("'\"")
_values["POST_ID_RE"] = re.compile(r"(?:/posts/|/permalink/|/share/[a-z]/|story_fbid=)([a-zA-Z0-9_-]+)")

_values["SMTP_SERVER"] = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip("'\"")
_values["SMTP_PORT"] = int(os.getenv("SMTP_PORT", "587"))
_values["SMTP_USER"] = os.getenv("SMTP_USER", "").strip("'\"")
_values["SMTP_PASSWORD"] = os.getenv("SMTP_PASSWORD", "").strip("'\"")
_values["ALERT_RECIPIENT"] = os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")).strip("'\"")

_values["GOOGLE_VISION_ENABLED"] = os.getenv("GOOGLE_VISION_ENABLED", "1").strip().lower() not in ("0", "false")
_values["AZURE_VISION_ENABLED"] = os.getenv("AZURE_VISION_ENABLED", "1").strip().lower() not in ("0", "false")
_values["VISION_ON_TEXT_MISS"] = os.getenv("VISION_ON_TEXT_MISS", "1").strip().lower() not in ("0", "false")
_values["AZURE_VISION_MONTHLY_LIMIT"] = int(os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"))
_values["GOOGLE_VISION_MONTHLY_LIMIT"] = int(os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000"))
_values["VISION_MAX_IMAGES_PER_POST"] = int(os.getenv("VISION_MAX_IMAGES_PER_POST", "2"))

# LAST_RUN and SESSION_STATUS live in runtime_state (thread-safe); see __getattr__ below.

# Export list to support from config import *
__all__ = list(_values.keys()) + [
    "FACEBOOK_MOBILE_URL",
    "MOBILE_USER_AGENT",
    "get_chrome_major_version",
    "_default_cookies_json_path",
]

def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    if name == "SESSION_STATUS":
        from scraper.runtime_state import runtime_state
        return runtime_state.get_session_status()
    if name == "LAST_RUN":
        from scraper.runtime_state import runtime_state
        return runtime_state.get_last_run()
    # Check scraper.scraper first (for test monkeypatching compatibility)
    scr = sys.modules.get("scraper.scraper")
    if scr and hasattr(scr, name):
        return getattr(scr, name)
    if name in _values:
        return _values[name]
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
