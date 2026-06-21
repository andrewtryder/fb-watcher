import os
import tempfile
import pytest
from fastapi.testclient import TestClient

# Configure environment variables for testing before importing main
TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEMP_DB_PATH = TEMP_DB.name
TEMP_DB.close()

os.environ["DB_PATH"] = TEMP_DB_PATH
os.environ["WEB_PASSWORD"] = "testpassword"
os.environ["TARGET_URLS"] = ""
os.environ["TARGET_URL"] = ""

from main import app, get_db, canonicalize_group_url

@pytest.fixture(scope="module")
def client():
    # Force DB initialization for testing
    import scraper.scraper as scr
    scr.TARGET_URLS = []
    scr.DB_PATH = TEMP_DB_PATH
    scr.init_db()
    
    # Clean up any seeded groups/keywords to start fresh
    import sqlite3
    conn = sqlite3.connect(TEMP_DB_PATH)
    conn.execute("DELETE FROM keywords")
    conn.execute("DELETE FROM groups")
    conn.commit()
    conn.close()
    
    with TestClient(app) as c:
        yield c
        
    # Cleanup temp db after test execution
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

def test_canonicalize_group_url():
    # Valid facebook urls
    assert canonicalize_group_url("https://www.facebook.com/groups/123456/") == "https://m.facebook.com/groups/123456/?sorting_setting=CHRONOLOGICAL"
    assert canonicalize_group_url("facebook.com/groups/abc?ref=share") == "https://m.facebook.com/groups/abc?ref=share&sorting_setting=CHRONOLOGICAL"
    assert canonicalize_group_url("http://m.facebook.com/groups/foo-bar") == "https://m.facebook.com/groups/foo-bar?sorting_setting=CHRONOLOGICAL"
    
    # Invalid URLs
    with pytest.raises(ValueError):
        canonicalize_group_url("https://google.com")
    with pytest.raises(ValueError):
        canonicalize_group_url("https://www.facebook.com/somepage")

def test_unauthenticated_api(client):
    # API endpoints should fail without authorization
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/groups").status_code == 401
    assert client.get("/api/keywords").status_code == 401
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/debug/dom").status_code == 401
    assert client.get("/api/debug/screenshot").status_code == 401


def test_auth_login_flow(client):
    # Wrong password
    response = client.post("/login", data={"password": "wrongpassword"})
    assert response.status_code == 200
    assert "Invalid Password" in response.text
    
    # Correct password redirect
    response = client.post("/login", data={"password": "testpassword"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"

def test_group_crud(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    
    # Add a group
    add_response = client.post("/api/groups", data={
        "name": "Test Neighborhood Group",
        "url": "https://www.facebook.com/groups/testneighborhood/?ref=share"
    }, cookies=cookies)
    assert add_response.status_code == 200
    assert add_response.json()["status"] == "success"
    assert add_response.json()["url"] == "https://m.facebook.com/groups/testneighborhood/?ref=share&sorting_setting=CHRONOLOGICAL"
    
    # Get group list
    list_response = client.get("/api/groups", cookies=cookies)
    assert list_response.status_code == 200
    groups = list_response.json()
    assert len(groups) == 1
    assert groups[0]["name"] == "Test Neighborhood Group"
    assert groups[0]["url"] == "https://m.facebook.com/groups/testneighborhood/?ref=share&sorting_setting=CHRONOLOGICAL"
    group_id = groups[0]["id"]
    
    # Add a global keyword
    add_kw = client.post("/api/keywords", data={
        "word": "baby clothes"
    }, cookies=cookies)
    assert add_kw.status_code == 200
    assert add_kw.json()["status"] == "success"
    
    # List keywords
    kw_list = client.get("/api/keywords", cookies=cookies)
    assert kw_list.status_code == 200
    kws = kw_list.json()
    assert len(kws) == 1
    assert kws[0]["word"] == "baby clothes"
    kw_id = kws[0]["id"]
    
    # Update group name
    update_group = client.post(f"/api/groups/{group_id}", data={
        "name": "Updated Neighborhood Group"
    }, cookies=cookies)
    assert update_group.status_code == 200
    assert update_group.json()["status"] == "success"
    
    # Verify group name updated
    list_response_updated = client.get("/api/groups", cookies=cookies)
    assert list_response_updated.json()[0]["name"] == "Updated Neighborhood Group"

    # Delete keyword
    del_kw = client.delete(f"/api/keywords/{kw_id}", cookies=cookies)
    assert del_kw.status_code == 200
    
    # Delete group
    del_group = client.delete(f"/api/groups/{group_id}", cookies=cookies)
    assert del_group.status_code == 200
    
    # Verify group is deleted
    list_response2 = client.get("/api/groups", cookies=cookies)
    assert len(list_response2.json()) == 0

def test_settings_api(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    
    # Save settings
    save_resp = client.post("/api/settings", data={
        "smtp_user": "test@gmail.com",
        "alert_recipient": "recv@gmail.com",
        "smtp_password": "mysecretpassword"
    }, cookies=cookies)
    assert save_resp.status_code == 200
    
    # Get settings
    get_resp = client.get("/api/settings", cookies=cookies)
    assert get_resp.status_code == 200
    settings = get_resp.json()
    assert settings["smtp_user"] == "test@gmail.com"
    assert settings["alert_recipient"] == "recv@gmail.com"
    assert settings["has_password"] is True

def test_posts_and_screenshots(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    
    # Check listing posts
    resp = client.get("/api/posts", cookies=cookies)
    assert resp.status_code == 200
    posts = resp.json()
    assert isinstance(posts, list)
    
    # 404 for invalid screenshot
    resp_screenshot = client.get("/api/posts/99999/screenshot", cookies=cookies)
    assert resp_screenshot.status_code == 404


def test_debug_endpoints(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    
    # Ensure 404 when file does not exist
    dom_path = "/tmp/fb_dom_dump.html"
    scr_path = "/tmp/fb_last_page.png"
    
    if os.path.exists(dom_path):
        os.remove(dom_path)
    if os.path.exists(scr_path):
        os.remove(scr_path)
        
    assert client.get("/api/debug/dom", cookies=cookies).status_code == 404
    assert client.get("/api/debug/screenshot", cookies=cookies).status_code == 404
    
    # Write mock files and verify content
    with open(dom_path, "w", encoding="utf-8") as f:
        f.write("<html>Mock DOM</html>")
        
    with open(scr_path, "wb") as f:
        f.write(b"Mock Screenshot Data")
        
    resp_dom = client.get("/api/debug/dom", cookies=cookies)
    assert resp_dom.status_code == 200
    assert resp_dom.text == "<html>Mock DOM</html>"
    
    resp_scr = client.get("/api/debug/screenshot", cookies=cookies)
    assert resp_scr.status_code == 200
    assert resp_scr.content == b"Mock Screenshot Data"
    
    # Cleanup
    if os.path.exists(dom_path):
        os.remove(dom_path)
    if os.path.exists(scr_path):
        os.remove(scr_path)


def test_delete_matching_posts(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    resp = client.delete("/api/posts", cookies=cookies)
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"


