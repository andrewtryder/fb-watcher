import os
import tempfile
import sqlite3
import pytest
import zipfile
import io
import json
import datetime as dt
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from scraper.config import override_settings
from scraper.db import init_db
from scraper.login_debug import (
    redact_url,
    sanitize_dom,
    collect_cookie_summary,
    start_login_debug_attempt,
    finalize_login_debug_bundle,
    build_login_debug_zip
)
from scraper.browser import (
    classify_login_page,
    dismiss_safe_overlays,
    attempt_auto_login
)
from main import app, get_db

@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    
    # Initialize DB schema
    conn = sqlite3.connect(path, check_same_thread=False)
    # Patch get_db_path to return our temp path
    with patch("scraper.db.get_db_path", return_value=path):
        init_db()
    
    yield conn
    conn.close()
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass

def test_login_debug_bundle_table_created(temp_db):
    cur = temp_db.cursor()
    cur.execute("PRAGMA table_info(login_debug_bundles)")
    columns = {row[1] for row in cur.fetchall()}
    assert "attempt_id" in columns
    assert "zip_blob" in columns
    assert "login_classification" in columns
    assert "session_status_reason" in columns

def test_redact_url_removes_query_params():
    url = "https://www.facebook.com/groups/123456789/posts/987654321?foo=bar&baz=qux#hash"
    redacted = redact_url(url)
    assert "foo=bar" not in redacted
    assert "baz=qux" not in redacted
    assert "[ID]" in redacted
    assert "123456789" not in redacted

def test_sanitize_dom_removes_password_and_script_content():
    html = """
    <html>
        <head>
            <script>console.log('sensitive data');</script>
        </head>
        <body>
            <form>
                <input type="text" name="email" value="user@example.com">
                <input type="password" name="pass" value="secretpass">
                <input type="text" name="other" value="normalvalue">
            </form>
            <div class="test">data:image/png;base64,AAAAABBBBBCCCCCDDDDD etc.</div>
        </body>
    </html>
    """
    sanitized = sanitize_dom(html)
    assert "<script>" not in sanitized
    assert "console.log" not in sanitized
    assert 'name="pass"' not in sanitized
    assert "secretpass" not in sanitized
    assert "user@example.com" not in sanitized
    assert "[REDACTED]" in sanitized

def test_collect_cookie_summary_does_not_include_values():
    driver = MagicMock()
    driver.get_cookies.return_value = [
        {"name": "c_user", "value": "10001", "domain": ".facebook.com", "expiry": 12345},
        {"name": "xs", "value": "secretxsvalue", "domain": ".facebook.com", "expiry": 12345},
        {"name": "foo", "value": "bar", "domain": "other.com", "expiry": None}
    ]
    summary = collect_cookie_summary(driver)
    assert summary["has_c_user"] is True
    assert summary["has_xs"] is True
    assert summary["fb_cookie_count"] == 2
    for cookie in summary["cookies"]:
        assert "value" not in cookie
        assert cookie["name"] in ["c_user", "xs", "foo"]

def test_build_login_debug_zip_contains_manifest(tmp_path):
    # Setup files in attempt directory
    attempt_dir = str(tmp_path)
    with open(os.path.join(attempt_dir, "pre_login.png"), "wb") as f:
        f.write(b"fake_png")
    
    manifest = {"attempt_id": "test-123", "status": "failed"}
    zip_bytes, size, sha256 = build_login_debug_zip(attempt_dir, manifest)
    
    assert len(zip_bytes) > 0
    assert size == len(zip_bytes)
    assert len(sha256) == 64
    
    # Read zip bytes back
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        namelist = z.namelist()
        assert "manifest.json" in namelist
        assert "pre_login.png" in namelist
        
        manifest_data = json.loads(z.read("manifest.json").decode())
        assert manifest_data["attempt_id"] == "test-123"

def test_finalize_login_debug_bundle_stores_zip_on_disk(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr("scraper.login_debug.get_login_debug_dir", lambda: str(tmp_path.parent))
    
    # Start attempt
    attempt_id = start_login_debug_attempt(temp_db, trigger="test_run", target_group_url="https://facebook.com/groups/123")
    
    # Create some mock stage files in temp folder
    attempt_dir = os.path.join(str(tmp_path.parent), attempt_id)
    os.makedirs(attempt_dir, exist_ok=True)
    with open(os.path.join(attempt_dir, "pre_login.png"), "wb") as f:
        f.write(b"imagebytes")
        
    finalize_login_debug_bundle(
        conn=temp_db,
        attempt_id=attempt_id,
        status="failed",
        failure_stage="mobile_post_submit",
        login_classification="login_form",
        session_status_reason="Login field still present"
    )
    
    # Verify DB update
    cur = temp_db.cursor()
    cur.execute("SELECT status, failure_stage, login_classification, zip_blob, zip_path, zip_size_bytes FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    row = cur.fetchone()
    assert row is not None
    assert row[0] == "failed"
    assert row[1] == "mobile_post_submit"
    assert row[2] == "login_form"
    # Zip bytes are written to disk (see scraper/blob_store.py) rather than
    # stored inline; the legacy zip_blob column stays empty going forward.
    assert row[3] is None
    assert row[4]
    assert os.path.exists(row[4])
    assert os.path.getsize(row[4]) > 0
    assert row[5] > 0
    
    # Verify temp dir was cleaned up
    assert not os.path.exists(attempt_dir)

def test_classify_login_page_password_only():
    driver = MagicMock()
    driver.current_url = "https://m.facebook.com/login/"
    
    body_el = MagicMock()
    body_el.text = "Enter your password to log in"
    driver.find_element.return_value = body_el
    
    pass_input = MagicMock()
    email_inputs = []
    
    def side_effect(by, value):
        if "email" in value:
            return email_inputs
        return [pass_input]
    driver.find_elements.side_effect = side_effect
    
    # Mock check_session_status to fail so it goes to classifier logic
    with patch("scraper.browser.check_session_status", return_value=(False, "logged out")):
        classification = classify_login_page(driver)
        assert classification == "password_only"

def test_classify_login_page_bad_password():
    driver = MagicMock()
    driver.current_url = "https://www.facebook.com/login/"
    
    body_el = MagicMock()
    body_el.text = "The password you entered is incorrect. Please try again."
    driver.find_element.return_value = body_el
    
    with patch("scraper.browser.check_session_status", return_value=(False, "bad password")):
        classification = classify_login_page(driver)
        assert classification == "bad_password"

def test_dismiss_safe_overlays_clicks_not_now():
    driver = MagicMock()
    # Mock classify_login_page
    with patch("scraper.browser.classify_login_page", return_value="unknown"):
        # Body text has no checkpoints
        body_el = MagicMock()
        body_el.text = "Everything looks normal"
        driver.find_element.return_value = body_el
        
        # Dialog mockup
        dialog_el = MagicMock()
        dialog_el.text = "Save your login info?"
        driver.find_elements.return_value = [dialog_el]
        
        # Button mockup
        btn_el = MagicMock()
        btn_el.is_displayed.return_value = True
        btn_el.text = "Not Now"
        dialog_el.find_elements.return_value = [btn_el]
        
        actions = dismiss_safe_overlays(driver, context="test")
        assert len(actions) == 1
        assert actions[0]["button_clicked"] == "Not Now"
        btn_el.click.assert_called_once()

def test_dismiss_safe_overlays_refuses_checkpoint_dialog():
    driver = MagicMock()
    with patch("scraper.browser.classify_login_page", return_value="checkpoint"):
        body_el = MagicMock()
        body_el.text = "verification code required"
        driver.find_element.return_value = body_el
        
        dialog_el = MagicMock()
        dialog_el.text = "Enter verification code"
        driver.find_elements.return_value = [dialog_el]
        
        actions = dismiss_safe_overlays(driver, context="test")
        assert len(actions) == 0

def test_attempt_auto_login_tries_desktop_after_mobile_login_form(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr("scraper.login_debug.get_login_debug_dir", lambda: str(tmp_path))
    
    driver = MagicMock()
    driver.current_url = "https://www.facebook.com/login"
    
    # Mock standard sub-functions
    mock_mobile = MagicMock(return_value=False)
    mock_desktop = MagicMock(return_value=True)
    monkeypatch.setattr("scraper.browser.attempt_mobile_login", mock_mobile)
    monkeypatch.setattr("scraper.browser.attempt_desktop_login", mock_desktop)
    
    # Initial status is False, but after desktop login it is True
    call_count = 0
    def side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count >= 4:
            return True, "OK"
        return False, "logged out"
    monkeypatch.setattr("scraper.browser.check_session_status", side_effect)
    
    # Classify page is login_form so it falls back to desktop
    monkeypatch.setattr("scraper.browser.classify_login_page", lambda d: "login_form")
    
    # Credentials are pre-configured
    monkeypatch.setattr("scraper.browser.get_fb_email", lambda: "test@fb.com")
    monkeypatch.setattr("scraper.browser.get_fb_password", lambda: "pass123")
    
    # Run auto login
    success = attempt_auto_login(driver, conn=temp_db, target_url="https://facebook.com/groups/1")
    assert success is True
    mock_mobile.assert_called_once()
    mock_desktop.assert_called_once()

# API Endpoints testing
def test_debug_bundle_download_route_returns_zip(temp_db):
    try:
        # Insert mock bundle with zip blob
        cur = temp_db.cursor()
        attempt_id = "test-endpoint-123"
        zip_data = b"PK\x03\x04fakezip"
        cur.execute(
            """
            INSERT INTO login_debug_bundles (attempt_id, created_at, status, zip_blob, zip_size_bytes)
            VALUES (?, ?, 'failed', ?, ?)
            """,
            (attempt_id, dt.datetime.now(dt.UTC).isoformat(), zip_data, len(zip_data))
        )
        temp_db.commit()
        
        # Mock FastAPI dependencies
        def override_get_db():
            yield temp_db
        app.dependency_overrides[get_db] = override_get_db
        
        client = TestClient(app)
        # Log in
        password = os.environ.get("WEB_PASSWORD", "watcher123")
        client.post("/login", data={"password": password}) # Dynamic password
        
        # List bundles
        res_list = client.get("/api/debug/login/bundles")
        assert res_list.status_code == 200
        bundles = res_list.json()
        assert len(bundles) > 0
        assert any(b["attempt_id"] == attempt_id for b in bundles)
        
        # Download zip
        res_down = client.get(f"/api/debug/login/bundles/{attempt_id}/download")
        assert res_down.status_code == 200
        assert res_down.headers["content-type"] == "application/zip"
        assert res_down.content == zip_data
    finally:
        # Clean overrides
        app.dependency_overrides.clear()

def test_debug_bundle_manifest_route_returns_json(temp_db):
    try:
        manifest = {"attempt_id": "test-manifest-123", "status": "failed"}
        cur = temp_db.cursor()
        cur.execute(
            """
            INSERT INTO login_debug_bundles (attempt_id, created_at, status, manifest_json)
            VALUES (?, ?, 'failed', ?)
            """,
            ("test-manifest-123", dt.datetime.now(dt.UTC).isoformat(), json.dumps(manifest))
        )
        temp_db.commit()
        
        def override_get_db():
            yield temp_db
        app.dependency_overrides[get_db] = override_get_db
        
        client = TestClient(app)
        password = os.environ.get("WEB_PASSWORD", "watcher123")
        client.post("/login", data={"password": password})
        
        # Get manifest
        res = client.get("/api/debug/login/bundles/test-manifest-123/manifest")
        assert res.status_code == 200
        data = res.json()
        assert data["attempt_id"] == "test-manifest-123"
        assert data["status"] == "failed"
        
        # Delete bundle
        res_del = client.delete("/api/debug/login/bundles/test-manifest-123")
        assert res_del.status_code == 200
        
        cur.execute("SELECT COUNT(*) FROM login_debug_bundles WHERE attempt_id = ?", ("test-manifest-123",))
        assert cur.fetchone()[0] == 0
    finally:
        app.dependency_overrides.clear()

    
    app.dependency_overrides.clear()


def test_repair_session_checkpoint_saves_db_bundle_and_alert_screenshot(temp_db, tmp_path, monkeypatch):
    """Checkpoint detection should persist a login_debug_bundles row and attach a screenshot to alerts."""
    from scraper.scrape_phases import build_scrape_context, repair_session_if_needed

    monkeypatch.setattr("scraper.login_debug.get_login_debug_dir", lambda: str(tmp_path))

    cur = temp_db.cursor()
    group_url = "https://m.facebook.com/groups/123456789"
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", group_url, dt.datetime.now(dt.UTC).isoformat()),
    )
    temp_db.commit()

    driver = MagicMock()
    driver.get_screenshot_as_base64.return_value = "fakeScreenshotBase64"
    driver.current_url = "https://m.facebook.com/checkpoint/"
    driver.page_source = "<html><body>verification code</body></html>"
    driver.title = "Checkpoint"
    driver.find_element.return_value = MagicMock(text="verification code")
    driver.find_elements.return_value = []
    driver.get_cookies.return_value = []
    driver.save_screenshot = MagicMock()

    ctx = build_scrape_context(temp_db, group_id=1, group_name="Test Group", group_url=group_url)

    alert_calls = []

    def capture_alert(conn, alert_type, message, **kwargs):
        alert_calls.append({"alert_type": alert_type, "kwargs": kwargs})

    with patch("scraper.scrape_phases.scr.ensure_on_group_feed"), \
         patch("scraper.scrape_phases.scr.check_session_status", return_value=(False, "checkpoint URL")), \
         patch("scraper.scrape_phases.scr.dismiss_continue_as_dialog", return_value=False), \
         override_settings(COOKIES_JSON_PATH="/nonexistent/cookies.json"), \
         patch("scraper.scrape_phases.scr.detect_risk_checkpoint", return_value="SMS_CHECKPOINT: checkpoint URL"), \
         patch("scraper.scrape_phases.capture_scrape_debug_bundle"), \
         patch("scraper.scrape_phases.scr.send_alert", side_effect=capture_alert):
        result = repair_session_if_needed(driver, temp_db, ctx)

    assert result is False
    assert len(alert_calls) == 1
    assert alert_calls[0]["alert_type"] == "login_checkpoint"
    assert alert_calls[0]["kwargs"].get("screenshot_base64") == "fakeScreenshotBase64"

    cur.execute(
        "SELECT status, trigger, zip_path, zip_size_bytes FROM login_debug_bundles WHERE trigger = ?",
        ("checkpoint_detected",),
    )
    row = cur.fetchone()
    assert row is not None
    assert row[0] == "checkpoint"
    assert row[1] == "checkpoint_detected"
    assert row[2] is not None and os.path.exists(row[2])
    assert row[3] > 0


def test_repair_session_returns_true_after_successful_relogin(temp_db, monkeypatch):
    """A credential re-login that restores a healthy session must let the scrape continue.

    Regression test: repair_session_if_needed() previously always returned False
    after calling attempt_auto_login(), even when the post-relogin session check
    (is_ok2) came back healthy.
    """
    from scraper.scrape_phases import build_scrape_context, repair_session_if_needed

    cur = temp_db.cursor()
    group_url = "https://m.facebook.com/groups/123456789"
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", group_url, dt.datetime.now(dt.UTC).isoformat()),
    )
    temp_db.commit()

    driver = MagicMock()
    ctx = build_scrape_context(temp_db, group_id=1, group_name="Test Group", group_url=group_url)

    debug_bundle_calls = []

    with patch("scraper.scrape_phases.scr.ensure_on_group_feed"), \
         patch(
             "scraper.scrape_phases.scr.check_session_status",
             side_effect=[(False, "logged_out"), (True, "OK")],
         ), \
         patch("scraper.scrape_phases.scr.dismiss_continue_as_dialog", return_value=False), \
         override_settings(
             COOKIES_JSON_PATH="/nonexistent/cookies.json",
             FB_EMAIL="user@example.com",
             FB_PASSWORD="hunter2",
         ), \
         patch("scraper.scrape_phases.scr.detect_risk_checkpoint", return_value=None), \
         patch("scraper.scrape_phases.scr.attempt_auto_login", return_value=True), \
         patch(
             "scraper.scrape_phases.capture_scrape_debug_bundle",
             side_effect=lambda *a, **k: debug_bundle_calls.append(k.get("reason")),
         ):
        result = repair_session_if_needed(driver, temp_db, ctx)

    assert result is True
    # No failure debug bundle should be captured on the successful path.
    assert debug_bundle_calls == []
