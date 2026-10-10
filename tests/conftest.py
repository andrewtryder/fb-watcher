# tests/conftest.py
"""
Global pytest configuration.

IMPORTANT: FB_WATCHER_TESTING=1 is set here at module level, before any
scraper imports occur. This ensures that scraper.error_reporting never
enables Honeybadger during the test run even if HONEYBADGER_API_KEY is
present in the environment or .env file.

WEB_PASSWORD is also defaulted here for the same reason: app/auth.py
computes PASSWORD_HASH once at import time, so whichever test module happens
to import app.auth/main first "wins" and fixes that value for the rest of
the process. Individual test modules also set WEB_PASSWORD themselves
(redundantly, to the same value) for clarity, but conftest.py is always
collected first by pytest, so setting it here removes the dependency on
test file collection order.
"""

import os

# Must be set before any scraper/app module is imported.
os.environ.setdefault("FB_WATCHER_TESTING", "1")
os.environ.setdefault("WEB_PASSWORD", "testpassword")
