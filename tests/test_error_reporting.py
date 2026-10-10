# tests/test_error_reporting.py
"""
Tests for the centralized Honeybadger error-reporting wrapper.

All tests verify that Honeybadger is never called during a test run
even when HONEYBADGER_API_KEY is set in the environment.
"""

import sys
from unittest.mock import patch, MagicMock


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _reload_error_reporting():
    """Reload error_reporting to reset the _configured flag."""
    import scraper.error_reporting as er_mod

    er_mod._configured = False
    return er_mod


# ---------------------------------------------------------------------------
# is_test_environment
# ---------------------------------------------------------------------------


class TestIsTestEnvironment:
    def test_fb_watcher_testing_flag(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        from scraper.error_reporting import is_test_environment

        assert is_test_environment() is True

    def test_pytest_current_test_env(self, monkeypatch):
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_x.py::test_y (call)")
        monkeypatch.delenv("FB_WATCHER_TESTING", raising=False)
        from scraper.error_reporting import is_test_environment

        assert is_test_environment() is True

    def test_pytest_in_sys_modules(self, monkeypatch):
        monkeypatch.delenv("FB_WATCHER_TESTING", raising=False)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        # pytest IS in sys.modules (we are running inside pytest right now)
        assert "pytest" in sys.modules
        from scraper.error_reporting import is_test_environment

        assert is_test_environment() is True

    def test_env_test_value(self, monkeypatch):
        monkeypatch.setenv("ENV", "test")
        monkeypatch.delenv("FB_WATCHER_TESTING", raising=False)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        # Remove pytest from sys.modules temporarily
        orig = sys.modules.pop("pytest", None)
        try:
            from scraper import error_reporting

            assert error_reporting.is_test_environment() is True
        finally:
            if orig is not None:
                sys.modules["pytest"] = orig
        monkeypatch.delenv("ENV", raising=False)

    def test_ci_true_without_opt_in(self, monkeypatch):
        monkeypatch.setenv("CI", "true")
        monkeypatch.delenv("FB_WATCHER_TESTING", raising=False)
        monkeypatch.delenv("FB_WATCHER_ENABLE_HONEYBADGER_IN_TESTS", raising=False)
        orig = sys.modules.pop("pytest", None)
        try:
            from scraper import error_reporting

            assert error_reporting.is_test_environment() is True
        finally:
            if orig is not None:
                sys.modules["pytest"] = orig
        monkeypatch.delenv("CI", raising=False)


# ---------------------------------------------------------------------------
# error_reporting_enabled
# ---------------------------------------------------------------------------


class TestErrorReportingEnabled:
    def test_disabled_in_test_env(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        monkeypatch.setenv("HONEYBADGER_API_KEY", "fake-key-12345")
        from scraper.error_reporting import error_reporting_enabled

        assert error_reporting_enabled() is False

    def test_disabled_without_api_key(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        monkeypatch.delenv("HONEYBADGER_API_KEY", raising=False)
        from scraper.error_reporting import error_reporting_enabled

        assert error_reporting_enabled() is False


# ---------------------------------------------------------------------------
# configure_error_reporting
# ---------------------------------------------------------------------------


class TestConfigureErrorReporting:
    def test_configure_not_called_in_test_env(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        monkeypatch.setenv("HONEYBADGER_API_KEY", "fake-key-12345")
        mock_hb = MagicMock()
        mock_hb_module = MagicMock()
        mock_hb_module.honeybadger = mock_hb
        with patch.dict("sys.modules", {"honeybadger": mock_hb_module}):
            er = _reload_error_reporting()
            result = er.configure_error_reporting()
        assert result is False
        mock_hb.configure.assert_not_called()

    def test_configure_is_noop_when_no_key(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        monkeypatch.delenv("HONEYBADGER_API_KEY", raising=False)
        er = _reload_error_reporting()
        result = er.configure_error_reporting()
        assert result is False


# ---------------------------------------------------------------------------
# notify_exception
# ---------------------------------------------------------------------------


class TestNotifyException:
    def test_notify_returns_false_in_test_env(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        monkeypatch.setenv("HONEYBADGER_API_KEY", "fake-key-12345")
        mock_hb = MagicMock()
        mock_hb_module = MagicMock()
        mock_hb_module.honeybadger = mock_hb
        with patch.dict("sys.modules", {"honeybadger": mock_hb_module}):
            er = _reload_error_reporting()
            result = er.notify_exception(ValueError("test error"))
        assert result is False
        mock_hb.notify.assert_not_called()

    def test_notify_does_not_raise_on_failure(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        # Should not raise even if something goes wrong internally
        from scraper.error_reporting import notify_exception

        # Should return False quietly
        result = notify_exception(RuntimeError("boom"))
        assert result is False

    def test_notify_with_context_returns_false_in_test(self, monkeypatch):
        monkeypatch.setenv("FB_WATCHER_TESTING", "1")
        monkeypatch.setenv("HONEYBADGER_API_KEY", "fake-key")
        from scraper.error_reporting import notify_exception

        result = notify_exception(Exception("ctx test"), context={"key": "value"})
        assert result is False


# ---------------------------------------------------------------------------
# Integration: honeybadger_disabled_under_pytest_even_with_api_key
# ---------------------------------------------------------------------------


def test_honeybadger_disabled_under_pytest_even_with_api_key(monkeypatch):
    """
    Core acceptance test: running inside pytest + HONEYBADGER_API_KEY set
    must still prevent any Honeybadger calls.
    """
    monkeypatch.setenv("HONEYBADGER_API_KEY", "fake-key-integration")
    # We are in pytest so is_test_environment() should be True
    from scraper.error_reporting import is_test_environment, error_reporting_enabled

    assert is_test_environment() is True
    assert error_reporting_enabled() is False


def test_app_exception_handler_does_not_notify_in_tests(monkeypatch):
    """
    The FastAPI global exception handler must not call Honeybadger.notify
    during tests even if HONEYBADGER_API_KEY is set.
    """
    monkeypatch.setenv("HONEYBADGER_API_KEY", "fake-key-handler")
    monkeypatch.setenv("DB_PATH", ":memory:")
    monkeypatch.setenv("TARGET_URLS", "")
    monkeypatch.setenv("TARGET_URL", "")
    monkeypatch.setenv("WEB_PASSWORD", "testpass")

    mock_hb = MagicMock()
    mock_hb_module = MagicMock()
    mock_hb_module.honeybadger = mock_hb

    with patch.dict("sys.modules", {"honeybadger": mock_hb_module}):
        from scraper.error_reporting import notify_exception

        # Simulate what the handler does
        exc = RuntimeError("simulated 500")
        result = notify_exception(exc, context={"path": "/test"})
        assert result is False
        mock_hb.notify.assert_not_called()


def test_sanitize_exception_redacts_credentials(monkeypatch):
    """sanitize_exception must scrub sensitive passwords and tokens from exception args."""
    monkeypatch.setenv("FB_PASSWORD", "SuperSecretFBPass")
    from scraper.error_reporting import sanitize_exception

    exc = ValueError("Failed logging in with password: SuperSecretFBPass and Bearer abcd1234efgh5678")
    sanitized = sanitize_exception(exc)
    assert "SuperSecretFBPass" not in str(sanitized)
    assert "[REDACTED]" in str(sanitized)


def test_get_alert_fingerprint_redacts_credentials(monkeypatch):
    """get_alert_fingerprint must scrub secrets from the generated fingerprint string."""
    monkeypatch.setenv("FB_PASSWORD", "SuperSecretFBPass")
    from scraper.error_reporting import get_alert_fingerprint

    exc = ValueError("Failed logging in with password: SuperSecretFBPass")
    fp = get_alert_fingerprint(exc, {"component": "scraper"})
    assert "SuperSecretFBPass" not in fp
    assert "[REDACTED]" in fp


def test_configure_error_reporting_sets_filter_keys(monkeypatch):
    """configure_error_reporting must supply filter_keys to Honeybadger."""
    monkeypatch.setenv("HONEYBADGER_API_KEY", "test-hb-key")
    _mod = _reload_error_reporting()

    # Temporarily bypass is_test_environment
    with patch.object(_mod, "is_test_environment", return_value=False):
        mock_hb = MagicMock()
        mock_hb_module = MagicMock()
        mock_hb_module.honeybadger = mock_hb
        with patch.dict("sys.modules", {"honeybadger": mock_hb_module}):
            _mod.configure_error_reporting()
            mock_hb.configure.assert_called_once()
            _, kwargs = mock_hb.configure.call_args
            assert "filter_keys" in kwargs
            assert "password" in kwargs["filter_keys"]
            assert "token" in kwargs["filter_keys"]
