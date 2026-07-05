import sqlite3

import pytest

from scraper.config import BootstrapSettings, get_settings, override_settings


def test_get_settings_returns_singleton():
    import scraper.config as config

    settings = get_settings()
    assert settings is get_settings()
    assert isinstance(settings, BootstrapSettings)
    assert settings.DB_PATH is not None
    # Module-level attribute access proxies to the same live singleton.
    assert config.DB_PATH == settings.DB_PATH


def test_override_settings_restores_previous_value_on_exit():
    import scraper.config as config

    original = get_settings().DB_PATH
    with override_settings(DB_PATH="data/test_overridden.db"):
        assert get_settings().DB_PATH == "data/test_overridden.db"
        assert config.DB_PATH == "data/test_overridden.db"
    assert get_settings().DB_PATH == original


def test_runtime_settings_falls_back_to_bootstrap_settings():
    """RuntimeSettings.load_from_db() should fall back to the live
    BootstrapSettings singleton (not the DB, not an env var) when a field is
    configured in neither of those places."""
    from scraper.settings import RuntimeSettings

    with override_settings(DB_PATH="data/test_monkeypatched.db"):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()

        settings = RuntimeSettings.load_from_db(conn)
        conn.close()

        # DB_PATH isn't itself a RuntimeSettings field, but this confirms the
        # override is visible to any code resolving settings through
        # get_settings() while the RuntimeSettings load happens.
        assert get_settings().DB_PATH == "data/test_monkeypatched.db"
        assert settings.smtp_server == get_settings().SMTP_SERVER


def test_run_worker_in_web_process_defaults_to_true(monkeypatch):
    monkeypatch.delenv("RUN_WORKER_IN_WEB_PROCESS", raising=False)
    assert BootstrapSettings.load_from_env().RUN_WORKER_IN_WEB_PROCESS is True


@pytest.mark.parametrize("value", ["0", "false", "False", "FALSE"])
def test_run_worker_in_web_process_can_be_disabled(monkeypatch, value):
    monkeypatch.setenv("RUN_WORKER_IN_WEB_PROCESS", value)
    assert BootstrapSettings.load_from_env().RUN_WORKER_IN_WEB_PROCESS is False


@pytest.mark.parametrize("value", ["1", "true", "yes"])
def test_run_worker_in_web_process_stays_enabled_for_truthy_values(monkeypatch, value):
    monkeypatch.setenv("RUN_WORKER_IN_WEB_PROCESS", value)
    assert BootstrapSettings.load_from_env().RUN_WORKER_IN_WEB_PROCESS is True
