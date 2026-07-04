from unittest.mock import MagicMock, PropertyMock

from scraper.browser import check_session_status


def _driver_with_url(url: str) -> MagicMock:
    driver = MagicMock()
    driver.current_url = url
    return driver


def test_check_session_status_ok_on_normal_page():
    driver = _driver_with_url("https://m.facebook.com/groups/test")
    body = MagicMock()
    body.text = "Welcome to the group. Recent posts from members."
    driver.find_element.return_value = body
    driver.find_elements.return_value = []

    ok, reason = check_session_status(driver)
    assert ok is True
    assert reason == "OK"


def test_check_session_status_fails_on_login_url():
    driver = _driver_with_url("https://m.facebook.com/login.php")
    ok, reason = check_session_status(driver)
    assert ok is False
    assert "login" in reason.lower()


def test_check_session_status_fails_on_login_form():
    driver = _driver_with_url("https://m.facebook.com/groups/test")
    body = MagicMock()
    body.text = "Group feed content"
    driver.find_element.return_value = body

    def find_elements_side_effect(by, selector):
        if "email" in selector or "pass" in selector or "password" in selector:
            return [MagicMock()]
        return []

    driver.find_elements.side_effect = find_elements_side_effect
    ok, reason = check_session_status(driver)
    assert ok is False
    assert "login form" in reason.lower()


def test_check_session_status_fails_on_captcha_text():
    driver = _driver_with_url("https://m.facebook.com/groups/test")
    body = MagicMock()
    body.text = "Please complete the captcha to continue"
    driver.find_element.return_value = body
    driver.find_elements.return_value = []
    ok, reason = check_session_status(driver)
    assert ok is False
    assert "captcha" in reason.lower()


def test_check_session_status_fail_closed_on_exception():
    driver = MagicMock()
    type(driver).current_url = PropertyMock(side_effect=RuntimeError("driver dead"))

    ok, reason = check_session_status(driver)
    assert ok is False
    assert reason.startswith("Session check error:")
