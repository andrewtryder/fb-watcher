import os
import tempfile
import pytest
from fastapi.testclient import TestClient

TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEMP_DB_PATH = TEMP_DB.name
TEMP_DB.close()

os.environ["DB_PATH"] = TEMP_DB_PATH
os.environ["WEB_PASSWORD"] = "testpassword"
os.environ["TARGET_URLS"] = ""
os.environ["TARGET_URL"] = ""

from main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    import scraper.scraper as scr
    from scraper.config import get_settings

    get_settings().TARGET_URLS = []
    get_settings().DB_PATH = TEMP_DB_PATH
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
    response = client.post("/login", data={"password": "testpassword"}, follow_redirects=False)
    assert response.status_code == 303
    return response.cookies.get("session_token")


def test_static_stylesheets_served(client):
    res_dash = client.get("/static/css/dashboard.css")
    assert res_dash.status_code == 200
    assert "text/css" in res_dash.headers["content-type"]
    assert ".kw-chip" in res_dash.text
    assert ".animate-spin" in res_dash.text

    res_login = client.get("/static/css/login.css")
    assert res_login.status_code == 200
    assert "text/css" in res_login.headers["content-type"]
    assert ".login-card" in res_login.text


def test_static_scripts_served(client):
    expected_scripts = [
        ("tailwind-config.js", "tailwind.config"),
        ("api.js", "function apiFetch"),
        ("state.js", "function switchTab"),
        ("status.js", "async function loadStatus"),
        ("matches.js", "async function loadMatches"),
        ("groups.js", "async function loadGroups"),
        ("settings.js", "async function loadSettings"),
        ("diagnostics.js", "async function loadDecisionLogs"),
        ("app.js", "DOMContentLoaded"),
    ]
    for filename, marker in expected_scripts:
        res = client.get(f"/static/js/{filename}")
        assert res.status_code == 200, f"Failed to fetch /static/js/{filename}"
        assert marker in res.text, f"Marker '{marker}' not found in {filename}"


def test_login_page_renders_external_assets(client):
    res = client.get("/login")
    assert res.status_code == 200
    assert '<link rel="stylesheet" href="/static/css/dashboard.css">' in res.text
    assert '<link rel="stylesheet" href="/static/css/login.css">' in res.text
    assert "FB Watcher" in res.text
    assert 'name="password"' in res.text


def test_dashboard_renders_modular_scripts_in_order(client, auth_cookie):
    client.cookies.set("session_token", auth_cookie)
    res = client.get("/")
    assert res.status_code == 200

    html = res.text
    # External CSS and Tailwind config in <head>
    assert '<script src="/static/js/tailwind-config.js"></script>' in html
    assert '<link rel="stylesheet" href="/static/css/dashboard.css"/>' in html

    # Script files in bottom of <body>
    script_tags = [
        '<script src="/static/js/api.js"></script>',
        '<script src="/static/js/state.js"></script>',
        '<script src="/static/js/status.js"></script>',
        '<script src="/static/js/matches.js"></script>',
        '<script src="/static/js/groups.js"></script>',
        '<script src="/static/js/settings.js"></script>',
        '<script src="/static/js/diagnostics.js"></script>',
        '<script src="/static/js/app.js"></script>',
    ]
    last_pos = -1
    for tag in script_tags:
        pos = html.find(tag)
        assert pos != -1, f"Expected script tag {tag} not found"
        assert pos > last_pos, f"Script tag {tag} is out of expected dependency order"
        last_pos = pos


def test_dashboard_modal_accessibility_attributes(client, auth_cookie):
    client.cookies.set("session_token", auth_cookie)
    res = client.get("/")
    assert res.status_code == 200
    html = res.text

    # Match detail drawer accessibility
    assert 'role="dialog"' in html
    assert 'aria-modal="true"' in html
    assert 'aria-labelledby="match_detail_title"' in html

    # Decision log modal accessibility
    assert 'aria-labelledby="modal_decision_title"' in html
    assert 'aria-label="Close evaluation details"' in html
