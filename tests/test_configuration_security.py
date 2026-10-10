# tests/test_configuration_security.py
"""Comprehensive tests for configuration precedence, validation, vision quotas,
secret redaction, and missing credential handling.
"""

import os
import sqlite3
import tempfile
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.auth import SESSION_TOKEN
from app.main import app
from scraper.config import BootstrapSettings, parse_env_bool, parse_env_int, parse_env_str
from scraper.db import clear_db_pushover_credentials
from scraper.notifications import NotificationResult, send_alert
from scraper.settings import RuntimeSettings
from scraper.vision import _analyze_image_bytes_with_google


@pytest.fixture
def temp_db():
    db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_path = db_file.name
    db_file.close()

    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS vision_usage (provider TEXT PRIMARY KEY, call_count INTEGER)")
    conn.commit()

    yield conn, db_path

    conn.close()
    if os.path.exists(db_path):
        os.remove(db_path)


@pytest.fixture
def auth_client():
    client = TestClient(app)
    return client


# ---------------------------------------------------------------------------
# 1. Settings Precedence Tests
# ---------------------------------------------------------------------------


def test_settings_precedence_db_overrides_env(temp_db):
    """DB settings table takes precedence over environment variables."""
    conn, _ = temp_db
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('smtp_server', 'smtp.from-db.com')")
    conn.commit()

    with patch.dict(os.environ, {"SMTP_SERVER": "smtp.from-env.com"}, clear=False):
        settings = RuntimeSettings.load_from_db(conn)
        assert settings.smtp_server == "smtp.from-db.com"


def test_settings_precedence_env_overrides_bootstrap_when_db_empty(temp_db):
    """When DB is empty, live environment variables take precedence over bootstrap defaults."""
    conn, _ = temp_db
    with patch.dict(os.environ, {"SMTP_SERVER": "smtp.live-env.com"}, clear=False):
        settings = RuntimeSettings.load_from_db(conn)
        assert settings.smtp_server == "smtp.live-env.com"


def test_settings_precedence_empty_db_string_falls_back_to_env(temp_db):
    """An empty string in DB falls back to the live environment variable."""
    conn, _ = temp_db
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_user_key', '')")
    conn.commit()

    with patch.dict(os.environ, {"PUSHOVER_USER_KEY": "u_from_fly_secret"}, clear=False):
        settings = RuntimeSettings.load_from_db(conn)
        assert settings.pushover_user_key == "u_from_fly_secret"


def test_settings_precedence_bootstrap_fallback(temp_db):
    """When neither DB nor env variable is present, bootstrap default is used."""
    conn, _ = temp_db
    bootstrap = BootstrapSettings(SMTP_SERVER="smtp.bootstrap-custom.com")
    with patch.dict(os.environ, {}, clear=True):
        settings = RuntimeSettings.load_from_db(conn, bootstrap=bootstrap)
        assert settings.smtp_server == "smtp.bootstrap-custom.com"


# ---------------------------------------------------------------------------
# 2. Invalid Configuration Values & Pydantic Validation
# ---------------------------------------------------------------------------


def test_runtime_settings_validation_rejects_invalid_port():
    """Pydantic validation rejects negative or out-of-range SMTP port."""
    with pytest.raises(ValidationError) as exc:
        RuntimeSettings(
            smtp_server="smtp.gmail.com",
            smtp_port=0,
            smtp_user="",
            alert_recipient="",
            min_interval_seconds=240,
            max_interval_seconds=600,
            max_new_posts_per_cycle=25,
            scan_target_candidates=25,
            max_matches_per_cycle=5,
            vision_max_images_per_post=2,
            unmatched_recheck_hours=48,
            vision_on_text_miss=True,
            google_vision_enabled=True,
            azure_vision_enabled=True,
            azure_vision_endpoint="",
            azure_vision_api_version="2023-10-01",
            azure_vision_monthly_limit=5000,
            google_vision_monthly_limit=1000,
            notification_provider="none",
            pushover_user_key="",
            pushover_app_key="",
            reuse_browser=True,
            browser_max_cycles=10,
            browser_max_age_seconds=3600,
        )
    assert "Invalid SMTP port" in str(exc.value)


def test_runtime_settings_validation_rejects_min_interval_under_10():
    """Pydantic validation rejects min interval less than 10 seconds."""
    with pytest.raises(ValidationError) as exc:
        RuntimeSettings(
            smtp_server="smtp.gmail.com",
            smtp_port=587,
            smtp_user="",
            alert_recipient="",
            min_interval_seconds=5,
            max_interval_seconds=600,
            max_new_posts_per_cycle=25,
            scan_target_candidates=25,
            max_matches_per_cycle=5,
            vision_max_images_per_post=2,
            unmatched_recheck_hours=48,
            vision_on_text_miss=True,
            google_vision_enabled=True,
            azure_vision_enabled=True,
            azure_vision_endpoint="",
            azure_vision_api_version="2023-10-01",
            azure_vision_monthly_limit=5000,
            google_vision_monthly_limit=1000,
            notification_provider="none",
            pushover_user_key="",
            pushover_app_key="",
            reuse_browser=True,
            browser_max_cycles=10,
            browser_max_age_seconds=3600,
        )
    assert "Minimum interval must be at least 10" in str(exc.value)


def test_runtime_settings_validation_rejects_max_less_than_min():
    """Pydantic validation rejects max_interval_seconds < min_interval_seconds."""
    with pytest.raises(ValidationError) as exc:
        RuntimeSettings(
            smtp_server="smtp.gmail.com",
            smtp_port=587,
            smtp_user="",
            alert_recipient="",
            min_interval_seconds=300,
            max_interval_seconds=200,
            max_new_posts_per_cycle=25,
            scan_target_candidates=25,
            max_matches_per_cycle=5,
            vision_max_images_per_post=2,
            unmatched_recheck_hours=48,
            vision_on_text_miss=True,
            google_vision_enabled=True,
            azure_vision_enabled=True,
            azure_vision_endpoint="",
            azure_vision_api_version="2023-10-01",
            azure_vision_monthly_limit=5000,
            google_vision_monthly_limit=1000,
            notification_provider="none",
            pushover_user_key="",
            pushover_app_key="",
            reuse_browser=True,
            browser_max_cycles=10,
            browser_max_age_seconds=3600,
        )
    assert "must be >= min_interval_seconds" in str(exc.value)


def test_runtime_settings_validation_rejects_invalid_notification_provider():
    """Pydantic validation rejects unsupported notification providers."""
    with pytest.raises(ValidationError) as exc:
        RuntimeSettings(
            smtp_server="smtp.gmail.com",
            smtp_port=587,
            smtp_user="",
            alert_recipient="",
            min_interval_seconds=240,
            max_interval_seconds=600,
            max_new_posts_per_cycle=25,
            scan_target_candidates=25,
            max_matches_per_cycle=5,
            vision_max_images_per_post=2,
            unmatched_recheck_hours=48,
            vision_on_text_miss=True,
            google_vision_enabled=True,
            azure_vision_enabled=True,
            azure_vision_endpoint="",
            azure_vision_api_version="2023-10-01",
            azure_vision_monthly_limit=5000,
            google_vision_monthly_limit=1000,
            notification_provider="telegram",
            pushover_user_key="",
            pushover_app_key="",
            reuse_browser=True,
            browser_max_cycles=10,
            browser_max_age_seconds=3600,
        )
    assert "Invalid notification provider" in str(exc.value)


# ---------------------------------------------------------------------------
# 3. Dynamic Setting Updates
# ---------------------------------------------------------------------------


def test_dynamic_setting_updates_in_db(temp_db):
    """Mutating SQLite settings table immediately reflects on the next load_from_db call."""
    conn, _ = temp_db
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('min_interval_seconds', '300')")
    conn.commit()

    settings_v1 = RuntimeSettings.load_from_db(conn)
    assert settings_v1.min_interval_seconds == 300

    # Dynamically update the setting
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('min_interval_seconds', '450')")
    conn.commit()

    settings_v2 = RuntimeSettings.load_from_db(conn)
    assert settings_v2.min_interval_seconds == 450


# ---------------------------------------------------------------------------
# 4. Vision Quota Enforcement
# ---------------------------------------------------------------------------


def test_google_vision_quota_enforcement(temp_db):
    """Google Vision call is skipped when monthly usage reaches the configured monthly_limit."""
    conn, _ = temp_db
    from scraper.db import increment_vision_usage

    increment_vision_usage(conn, "google", 100)

    mock_client = MagicMock()
    # Monthly limit set to 100, usage is 100 -> quota reached, 0 api calls
    kw, rat, calls = _analyze_image_bytes_with_google(b"fake_bytes", ["couch"], conn, mock_client, monthly_limit=100)
    assert kw is None
    assert rat is None
    assert calls == 0
    mock_client.label_detection.assert_not_called()

    # Increase quota limit dynamically to 105 -> execution allowed
    mock_response = MagicMock()
    label = MagicMock()
    label.description = "couch"
    mock_response.label_annotations = [label]
    mock_client.label_detection.return_value = mock_response

    kw, rat, calls = _analyze_image_bytes_with_google(b"fake_bytes", ["couch"], conn, mock_client, monthly_limit=105)
    assert kw == "couch"
    assert calls == 1
    mock_client.label_detection.assert_called_once()


# ---------------------------------------------------------------------------
# 5. Missing Credentials Handling
# ---------------------------------------------------------------------------


def test_notifications_missing_smtp_credentials(temp_db):
    """Email alert gracefully returns sent=False when credentials are missing."""
    conn, _ = temp_db
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('notification_provider', 'email')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('smtp_user', '')")
    conn.commit()

    with patch.dict(os.environ, {"SMTP_PASSWORD": ""}):
        result = send_alert(conn, "test", "Test alert message")
        assert isinstance(result, NotificationResult)
        assert result.sent is False
        assert result.provider == "email"
        assert "SMTP credentials" in result.reason


def test_notifications_missing_pushover_credentials(temp_db):
    """Pushover alert gracefully returns sent=False when keys are missing."""
    conn, _ = temp_db
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('notification_provider', 'pushover')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_user_key', '')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_app_key', '')")
    conn.commit()

    with patch.dict(os.environ, {"PUSHOVER_USER_KEY": "", "PUSHOVER_APP_KEY": ""}):
        result = send_alert(conn, "test", "Test alert message")
        assert isinstance(result, NotificationResult)
        assert result.sent is False
        assert result.provider == "pushover"
        assert "Pushover credentials not configured" in result.reason


# ---------------------------------------------------------------------------
# 6. Secret Redaction in API Responses & Masked Key Preservation
# ---------------------------------------------------------------------------


def test_api_settings_redacts_secrets_and_preserves_on_update(auth_client, temp_db):
    """GET /api/settings redacts secrets and POST /api/settings does not overwrite with mask."""
    _, db_path = temp_db
    cookies = {"session_token": SESSION_TOKEN}
    from scraper.config import override_settings

    # Override app's DB to use temp_db
    with override_settings(DB_PATH=db_path), patch.dict(os.environ, {"SMTP_PASSWORD": "supersecretpassword"}):
        # 1. Save settings with real Pushover credentials
        save_resp = auth_client.post(
            "/api/settings",
            data={
                "notification_provider": "pushover",
                "pushover_user_key": "u_real_user_key_123",
                "pushover_app_key": "a_real_app_key_456",
            },
            cookies=cookies,
        )
        assert save_resp.status_code == 200

        # 2. Query GET /api/settings: Verify raw secrets are NEVER exposed
        get_resp = auth_client.get("/api/settings", cookies=cookies)
        assert get_resp.status_code == 200
        data = get_resp.json()

        assert data["has_password"] is True
        assert data["has_pushover_user_key"] is True
        assert data["has_pushover_app_key"] is True
        assert data["pushover_user_key"] == "••••••••"
        assert data["pushover_app_key"] == "••••••••"
        assert "u_real_user_key_123" not in str(data)
        assert "a_real_app_key_456" not in str(data)
        assert "supersecretpassword" not in str(data)

        # 3. Simulate user editing max_interval in UI and saving back with masked Pushover keys
        update_resp = auth_client.post(
            "/api/settings",
            data={
                "notification_provider": "pushover",
                "pushover_user_key": "••••••••",
                "pushover_app_key": "••••••••",
                "max_interval_seconds": 750,
            },
            cookies=cookies,
        )
        assert update_resp.status_code == 200

        # Verify the database retained the real key, not the mask string
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = 'pushover_user_key'")
        stored_user = cur.fetchone()[0]
        cur.execute("SELECT value FROM settings WHERE key = 'pushover_app_key'")
        stored_app = cur.fetchone()[0]
        conn.close()

        assert stored_user == "u_real_user_key_123"
        assert stored_app == "a_real_app_key_456"


def test_clear_db_pushover_credentials_migration(temp_db):
    """clear_db_pushover_credentials safely deletes SQLite keys without logging."""
    conn, _ = temp_db
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_user_key', 'old_key')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_app_key', 'old_app')")
    conn.commit()

    clear_db_pushover_credentials(conn)

    cur = conn.cursor()
    cur.execute("SELECT key FROM settings WHERE key IN ('pushover_user_key', 'pushover_app_key')")
    remaining = cur.fetchall()
    assert len(remaining) == 0


def test_centralized_env_parsers():
    """Verify parse_env_str, parse_env_int, parse_env_bool behavior."""
    with patch.dict(os.environ, {"TEST_STR": "  hello  ", "TEST_INT": " 42 ", "TEST_BOOL": "true"}):
        assert parse_env_str("TEST_STR", "def") == "hello"
        assert parse_env_int("TEST_INT", 10) == 42
        assert parse_env_bool("TEST_BOOL", False) is True

    with patch.dict(os.environ, {"LEGACY_ALIAS": "100"}, clear=True):
        assert parse_env_int("NEW_KEY", 20, aliases=["LEGACY_ALIAS"]) == 100
        assert parse_env_str("NEW_STR", "fallback", aliases=["LEGACY_ALIAS"]) == "100"


def test_startup_seeding_never_copies_pushover_env_to_sqlite(temp_db):
    """Startup seed_default_settings must never copy Pushover keys from env into SQLite."""
    from scraper.db_settings import seed_default_settings

    conn, _ = temp_db
    with patch.dict(os.environ, {"PUSHOVER_USER_KEY": "u_env_secret", "PUSHOVER_APP_KEY": "a_env_secret"}):
        seed_default_settings(conn)

    cur = conn.cursor()
    cur.execute("SELECT key FROM settings WHERE key IN ('pushover_user_key', 'pushover_app_key')")
    assert cur.fetchall() == []


def test_saving_settings_never_persists_env_credentials_to_sqlite(temp_db):
    """Saving unrelated settings must never copy resolved environment credentials into SQLite."""
    conn, db_path = temp_db
    from scraper.config import override_settings

    cookies = {"session_token": SESSION_TOKEN}
    with (
        override_settings(DB_PATH=db_path),
        patch.dict(
            os.environ,
            {
                "PUSHOVER_USER_KEY": "u_env_secret",
                "PUSHOVER_APP_KEY": "a_env_secret",
            },
        ),
    ):
        client = TestClient(app)

        # Submit settings change without touching pushover
        res = client.post(
            "/api/settings",
            data={
                "min_interval_seconds": "300",
                "max_interval_seconds": "600",
                "pushover_user_key": "",
                "pushover_app_key": "",
                "notification_provider": "none",
            },
            cookies=cookies,
        )
        assert res.status_code == 200

        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = 'pushover_user_key'")
        assert cur.fetchone() is None
        cur.execute("SELECT value FROM settings WHERE key = 'pushover_app_key'")
        assert cur.fetchone() is None


def test_provider_switching_and_masked_values_preserve_db_credentials(temp_db):
    """Switching notification provider or submitting masked/blank values preserves existing DB credentials."""
    conn, db_path = temp_db
    from scraper.config import override_settings

    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_user_key', 'u_orig_saved')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_app_key', 'a_orig_saved')")
    conn.commit()

    cookies = {"session_token": SESSION_TOKEN}
    with override_settings(DB_PATH=db_path):
        client = TestClient(app)

        # 1. Switch provider to email with blank pushover keys
        res = client.post(
            "/api/settings",
            data={
                "notification_provider": "email",
                "smtp_user": "user@example.com",
                "alert_recipient": "alert@example.com",
                "pushover_user_key": "",
                "pushover_app_key": "",
            },
            cookies=cookies,
        )
        assert res.status_code == 200

        # DB credentials must be preserved
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = 'pushover_user_key'")
        assert cur.fetchone()[0] == "u_orig_saved"

        # 2. Save settings with masked values
        res = client.post(
            "/api/settings",
            data={
                "notification_provider": "email",
                "smtp_user": "user@example.com",
                "alert_recipient": "alert@example.com",
                "pushover_user_key": "••••••••",
                "pushover_app_key": "••••••••",
            },
            cookies=cookies,
        )
        assert res.status_code == 200
        cur.execute("SELECT value FROM settings WHERE key = 'pushover_user_key'")
        assert cur.fetchone()[0] == "u_orig_saved"


def test_clearing_credentials_prevents_reappearance_on_restart(temp_db):
    """Clearing Pushover credentials removes them and restart does not restore them from env."""
    conn, db_path = temp_db
    from scraper.config import override_settings
    from scraper.db_settings import seed_default_settings

    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_user_key', 'u_to_delete')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('pushover_app_key', 'a_to_delete')")
    conn.commit()

    cookies = {"session_token": SESSION_TOKEN}
    with (
        override_settings(DB_PATH=db_path),
        patch.dict(
            os.environ,
            {
                "PUSHOVER_USER_KEY": "u_env_key",
                "PUSHOVER_APP_KEY": "a_env_key",
            },
        ),
    ):
        client = TestClient(app)

        # Call explicit clear endpoint
        res = client.post("/api/settings/clear-pushover-credentials", cookies=cookies)
        assert res.status_code == 200

        cur = conn.cursor()
        cur.execute("SELECT key FROM settings WHERE key IN ('pushover_user_key', 'pushover_app_key')")
        assert cur.fetchall() == []

        # Simulate application restart calling seed_default_settings
        seed_default_settings(conn)
        cur.execute("SELECT key FROM settings WHERE key IN ('pushover_user_key', 'pushover_app_key')")
        assert cur.fetchall() == []
