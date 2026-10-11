from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from scraper.browser import ensure_driver
import scraper.browser as browser_mod


@pytest.fixture(autouse=True)
def reset_active_driver():
    browser_mod._active_driver = None
    yield
    browser_mod._active_driver = None


@patch("scraper.browser.inject_cookies_from_file")
@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/chrome-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.cleanup_chrome_profile_locks")
def test_ensure_driver_reuses_live_driver(_cleanup, _headless, _profile, _cookies):
    driver = MagicMock()
    driver.current_url = "https://m.facebook.com/groups/test"

    with patch("scraper.browser.uc.Chrome") as mock_chrome:
        result = ensure_driver(driver)
        mock_chrome.assert_not_called()

    assert result is driver


@patch("scraper.browser.inject_cookies_from_file")
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/chrome-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.cleanup_chrome_profile_locks")
def test_ensure_driver_replaces_dead_driver(_cleanup, _headless, _profile, _version, _cookies):
    dead = MagicMock()
    type(dead).current_url = PropertyMock(side_effect=RuntimeError("dead session"))

    new_driver = MagicMock()
    new_driver.session_id = "abc123"
    new_driver.execute_script.return_value = "Mozilla/5.0"

    with patch("scraper.browser.uc.Chrome", return_value=new_driver) as mock_chrome:
        result = ensure_driver(dead)

    dead.quit.assert_called_once()
    mock_chrome.assert_called_once()
    assert result is new_driver


@patch("scraper.browser.inject_cookies_from_file")
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/chrome-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.cleanup_chrome_profile_locks")
@patch("scraper.browser.time.sleep")
def test_ensure_driver_raises_after_max_attempts(_sleep, _cleanup, _headless, _profile, _version, _cookies):
    with patch("scraper.browser.uc.Chrome", side_effect=RuntimeError("launch failed")):
        with pytest.raises(RuntimeError, match="Could not launch Chrome after 5 attempts"):
            ensure_driver(None, max_attempts=5, delay_seconds=0)
