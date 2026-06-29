# scraper/scraper.py
import os
import re

# Load .env file if it exists locally
env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

TARGET_URL = os.getenv("TARGET_URL")
TARGET_URLS_STR = os.getenv("TARGET_URLS", "")
if TARGET_URLS_STR:
    TARGET_URLS = [url.strip() for url in TARGET_URLS_STR.split(",") if url.strip()]
elif TARGET_URL:
    TARGET_URLS = [TARGET_URL]
else:
    TARGET_URLS = []

CHROME_PROFILE_PATH = os.getenv(
    "CHROME_PROFILE_PATH", os.getenv("FIREFOX_PROFILE_PATH", "/app/chrome-profile")
).strip("'\"")

from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version

honeybadger_key = os.getenv("HONEYBADGER_API_KEY")
if honeybadger_key:
    from honeybadger import honeybadger
    honeybadger.configure(api_key=honeybadger_key.strip("'\""))

KEYWORDS = [
    k.strip().lower()
    for k in os.getenv("KEYWORDS", "").split(",")
    if k.strip()
]

DB_PATH = os.getenv("DB_PATH", "data/posts.db").strip("'\"")

def _default_cookies_json_path() -> str:
    parent_dir = os.path.dirname(os.path.abspath(CHROME_PROFILE_PATH)) if CHROME_PROFILE_PATH else "."
    return os.path.join(parent_dir, "cookies.json")

COOKIES_JSON_PATH = os.getenv("COOKIES_JSON_PATH", "").strip("'\"")
if not COOKIES_JSON_PATH:
    COOKIES_JSON_PATH = _default_cookies_json_path()

LOGIN_DEBUG_DIR = os.getenv("LOGIN_DEBUG_DIR", "").strip("'\"")
if not LOGIN_DEBUG_DIR:
    LOGIN_DEBUG_DIR = "/data/debug/login" if os.getenv("FLY_APP_NAME") else "data/debug/login"

MIN_INTERVAL_SECONDS = int(os.getenv("MIN_INTERVAL_SECONDS", os.getenv("CYCLE_MIN_SECONDS", "240")))
MAX_INTERVAL_SECONDS = int(os.getenv("MAX_INTERVAL_SECONDS", os.getenv("CYCLE_MAX_SECONDS", "600")))
HEADLESS = os.getenv("HEADLESS", "0") == "1" or os.getenv("FIREFOX_HEADLESS", "0") == "1"
MAX_NEW_POSTS_PER_CYCLE = int(os.getenv("MAX_NEW_POSTS_PER_CYCLE", "5"))
FB_EMAIL = os.getenv("FB_EMAIL", "").strip("'\"")
FB_PASSWORD = os.getenv("FB_PASSWORD", "").strip("'\"")
POST_ID_RE = re.compile(r"(?:/posts/|/permalink/|/share/[a-z]/|story_fbid=)([a-zA-Z0-9_-]+)")

SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip("'\"")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip("'\"")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip("'\"")
ALERT_RECIPIENT = os.getenv("ALERT_RECIPIENT", os.getenv("SMTP_USER", "")).strip("'\"")

GOOGLE_VISION_ENABLED = os.getenv("GOOGLE_VISION_ENABLED", "1").strip().lower() not in ("0", "false")
AZURE_VISION_ENABLED = os.getenv("AZURE_VISION_ENABLED", "1").strip().lower() not in ("0", "false")
VISION_ON_TEXT_MISS = os.getenv("VISION_ON_TEXT_MISS", "1").strip().lower() not in ("0", "false")
AZURE_VISION_MONTHLY_LIMIT = int(os.getenv("AZURE_VISION_MONTHLY_LIMIT", "5000"))
GOOGLE_VISION_MONTHLY_LIMIT = int(os.getenv("GOOGLE_VISION_MONTHLY_LIMIT", "1000"))

LAST_RUN = None
SESSION_STATUS = "OK"

# Re-export all the sub-modules
from scraper.logging import *
from scraper.state import *
from scraper.resilience import *
from scraper.db import *
from scraper.browser import *
from scraper.facebook_parser import *
from scraper.vision import *
from scraper.notifications import *
from scraper.jobs import *

# Explicitly re-export private names that are accessed directly in tests
from scraper.db import _current_vision_month
from scraper.vision import _parse_azure_vision_response
