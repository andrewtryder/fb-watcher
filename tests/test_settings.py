import os
import sqlite3
import tempfile
import pytest
from unittest.mock import patch
from scraper.settings import RuntimeSettings
from scraper.config import BootstrapSettings


@pytest.fixture
def temp_db():
    db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_path = db_file.name
    db_file.close()

    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()

    yield conn, db_path

    conn.close()
    if os.path.exists(db_path):
        os.remove(db_path)


def test_settings_loading_from_db(temp_db):
    conn, _ = temp_db
    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_server", "smtp.example.com"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_port", "25"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_user", "testuser"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("alert_recipient", "alert@example.com"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("min_interval_seconds", "300"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("max_interval_seconds", "900"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("max_new_posts_per_cycle", "10"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("unmatched_recheck_hours", "24"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("vision_on_text_miss", "false"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("google_vision_enabled", "0"))
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_endpoint", "https://test.cognitiveservices.azure.com"),
    )
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("azure_vision_api_version", "v1.0"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("azure_vision_monthly_limit", "200"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("google_vision_monthly_limit", "150"))
    conn.commit()

    # Clear env to make sure it loads purely from DB
    with patch.dict(os.environ, {}, clear=True):
        settings = RuntimeSettings.load_from_db(conn)

        assert settings.smtp_server == "smtp.example.com"
        assert settings.smtp_port == 25
        assert settings.smtp_user == "testuser"
        assert settings.alert_recipient == "alert@example.com"
        assert settings.min_interval_seconds == 300
        assert settings.max_interval_seconds == 900
        assert settings.max_new_posts_per_cycle == 10
        assert settings.unmatched_recheck_hours == 24
        assert settings.vision_on_text_miss is False
        assert settings.google_vision_enabled is False
        assert settings.azure_vision_endpoint == "https://test.cognitiveservices.azure.com"
        assert settings.azure_vision_api_version == "v1.0"
        assert settings.azure_vision_monthly_limit == 200
        assert settings.google_vision_monthly_limit == 150


def test_settings_env_fallback(temp_db):
    conn, _ = temp_db
    # Database is empty. Load should fall back to env.
    env_vars = {
        "SMTP_SERVER": "smtp.env.com",
        "SMTP_PORT": "465",
        "SMTP_USER": "envuser",
        "ALERT_RECIPIENT": "envalert@example.com",
        "MIN_INTERVAL_SECONDS": "150",
        "MAX_INTERVAL_SECONDS": "450",
        "MAX_NEW_POSTS_PER_CYCLE": "15",
        "UNMATCHED_RECHECK_HOURS": "12",
        "VISION_ON_TEXT_MISS": "no",
        "GOOGLE_VISION_ENABLED": "off",
        "AZURE_VISION_ENDPOINT": "https://env.cognitiveservices.azure.com",
        "AZURE_VISION_API_VERSION": "v2.0",
        "AZURE_VISION_MONTHLY_LIMIT": "1000",
        "GOOGLE_VISION_MONTHLY_LIMIT": "500",
    }
    with patch.dict(os.environ, env_vars, clear=True):
        settings = RuntimeSettings.load_from_db(conn)

        assert settings.smtp_server == "smtp.env.com"
        assert settings.smtp_port == 465
        assert settings.smtp_user == "envuser"
        assert settings.alert_recipient == "envalert@example.com"
        assert settings.min_interval_seconds == 150
        assert settings.max_interval_seconds == 450
        assert settings.max_new_posts_per_cycle == 15
        assert settings.unmatched_recheck_hours == 12
        assert settings.vision_on_text_miss is False
        assert settings.google_vision_enabled is False
        assert settings.azure_vision_endpoint == "https://env.cognitiveservices.azure.com"
        assert settings.azure_vision_api_version == "v2.0"
        assert settings.azure_vision_monthly_limit == 1000
        assert settings.google_vision_monthly_limit == 500


def test_bool_and_int_parsing(temp_db):
    conn, _ = temp_db
    cur = conn.cursor()

    # Test valid/invalid integers and booleans
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("min_interval_seconds", "invalid_int"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("max_interval_seconds", "-5"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("vision_on_text_miss", "1"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("google_vision_enabled", "yes"))
    conn.commit()

    with patch.dict(os.environ, {}, clear=True):
        settings = RuntimeSettings.load_from_db(conn)

        # min_interval_seconds falls back to the default (240) if invalid
        assert settings.min_interval_seconds == 240
        # max_interval_seconds must be >= min_interval_seconds, so it resolves to max(min, 600)
        assert settings.max_interval_seconds == 600
        assert settings.vision_on_text_miss is True
        assert settings.google_vision_enabled is True


def test_steady_state_defaults(temp_db):
    conn, _ = temp_db
    with patch.dict(os.environ, {}, clear=True):
        settings = RuntimeSettings.load_from_db(conn)

    assert settings.max_new_posts_per_cycle == 25
    assert settings.scan_target_candidates == 25
    assert settings.max_matches_per_cycle == 5
    assert settings.unmatched_recheck_hours == 48


def test_max_new_posts_only_legacy_fallback_for_missing_split_limits(temp_db):
    conn, _ = temp_db
    with patch.dict(os.environ, {"MAX_NEW_POSTS_PER_CYCLE": "11"}, clear=True):
        settings = RuntimeSettings.load_from_db(conn, bootstrap=BootstrapSettings.load_from_env())

    assert settings.max_new_posts_per_cycle == 11
    assert settings.scan_target_candidates == 11
    assert settings.max_matches_per_cycle == 11


def test_send_alert_reads_password_from_env_only(temp_db):
    conn, _ = temp_db

    # Write smtp_password to DB to simulate a legacy DB having it
    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_password", "db_password"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("smtp_user", "test@example.com"))
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("notification_provider", "email"))
    conn.commit()

    from scraper.notifications import send_alert

    # Patch SMTP and environment
    with patch("smtplib.SMTP") as mock_smtp_class, patch.dict("os.environ", {"SMTP_PASSWORD": "env_password"}):
        mock_smtp = mock_smtp_class.return_value.__enter__.return_value

        # Trigger send_alert
        send_alert(conn, "test_alert", "This is a test message")

        # Verify it logged in with "env_password" (from env) and NOT "db_password" (from DB)
        mock_smtp.login.assert_called_once_with("test@example.com", "env_password")


def test_get_vision_usage_stats_reports_effective_runtime_quotas(temp_db):
    """get_vision_usage_stats must report effective runtime limits configured in SQLite settings."""
    conn, _ = temp_db
    from scraper.db_vision import get_vision_usage_stats

    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('azure_vision_monthly_limit', '7500')")
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('google_vision_monthly_limit', '2500')")
    conn.commit()

    stats = get_vision_usage_stats(conn)
    assert stats["azure"]["limit"] == 7500
    assert stats["google"]["limit"] == 2500
