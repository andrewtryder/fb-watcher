import os
import tempfile
import pytest
import sqlite3
from unittest.mock import patch
from fastapi.testclient import TestClient

TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEMP_DB_PATH = TEMP_DB.name
TEMP_DB.close()

os.environ["DB_PATH"] = TEMP_DB_PATH
os.environ["WEB_PASSWORD"] = "testpassword"
os.environ["TARGET_URLS"] = ""
os.environ["TARGET_URL"] = ""

from main import app

@pytest.fixture(scope="module")
def client():
    # Force DB initialization for testing
    import scraper.scraper as scr
    from scraper.config import get_settings
    get_settings().TARGET_URLS = []
    get_settings().DB_PATH = TEMP_DB_PATH
    # These tests assert exact health_state values they set themselves;
    # a real background scraper loop racing to update the same state would
    # make that flaky, and isn't needed to test the health endpoints.
    get_settings().RUN_WORKER_IN_WEB_PROCESS = False
    scr.init_db()
    
    with TestClient(app) as c:
        yield c
        
    if os.path.exists(TEMP_DB_PATH):
        try:
            os.remove(TEMP_DB_PATH)
        except OSError:
            pass

@pytest.fixture
def auth_cookie(client):
    # Log in to get session cookie
    response = client.post("/login", data={"password": "testpassword"}, follow_redirects=False)
    assert response.status_code == 303
    return response.cookies.get("session_token")

def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}

def test_readyz(client):
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}

def test_readyz_db_unreachable(client):
    # Patch DB path or sqlite3 connect to simulate db unreachable
    with patch("sqlite3.connect", side_effect=sqlite3.OperationalError("Unable to open database")):
        response = client.get("/readyz")
        assert response.status_code == 503
        assert "Database unreachable" in response.json()["detail"]

def test_api_health_unauthenticated(client):
    response = client.get("/api/health")
    assert response.status_code == 401

def test_api_health_authenticated(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    
    # Force some values in health_state
    from scraper.state import health_state
    import datetime as dt
    
    now_iso = dt.datetime.now(dt.UTC).isoformat()
    health_state.update(
        last_successful_cycle_at=now_iso,
        last_successful_group_scrape_at=now_iso,
        last_successful_group="Test Group",
        last_match_saved_at=now_iso,
        last_alert_sent_at=now_iso
    )
    
    response = client.get("/api/health", cookies=cookies)
    assert response.status_code == 200
    
    data = response.json()
    assert data["web_alive"] is True
    assert data["db_reachable"] is True
    assert isinstance(data["scraper_loop_alive"], bool)
    assert data["last_successful_cycle_at"] == now_iso
    assert data["last_successful_group_scrape_at"] == now_iso
    assert data["last_successful_group"] == "Test Group"
    assert data["last_match_saved_at"] == now_iso
    assert data["last_alert_sent_at"] == now_iso
    assert data["last_successful_scrape_at"] == now_iso  # Alias mirrors group scrape success
    
    # Assert counter presence
    assert "consecutive_cycle_failures" in data
    assert "consecutive_group_failures" in data
    assert "circuit_breakers" in data
    assert "metrics" in data
