# tests/conftest.py
"""
Global pytest configuration.

IMPORTANT: FB_WATCHER_TESTING=1 is set here at module level, before any
scraper imports occur. This ensures that scraper.error_reporting never
enables Honeybadger during the test run even if HONEYBADGER_API_KEY is
present in the environment or .env file.
"""
import os

# Must be set before any scraper module is imported.
os.environ.setdefault("FB_WATCHER_TESTING", "1")
