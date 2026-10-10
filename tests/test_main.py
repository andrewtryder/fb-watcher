import os
import tempfile
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch

# Configure environment variables for testing before importing main
TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEMP_DB_PATH = TEMP_DB.name
TEMP_DB.close()

os.environ["DB_PATH"] = TEMP_DB_PATH
os.environ["WEB_PASSWORD"] = "testpassword"
os.environ["TARGET_URLS"] = ""
os.environ["TARGET_URL"] = ""

from main import app, canonicalize_group_url


@pytest.fixture(scope="module")
def client():
    # Force DB initialization for testing
    import scraper.scraper as scr
    from scraper.config import get_settings

    get_settings().TARGET_URLS = []
    get_settings().DB_PATH = TEMP_DB_PATH
    # This module exercises the dashboard API against a real DB it mutates
    # directly; a real background scraper loop running concurrently serves
    # no purpose here and only risks flakiness/slower tests.
    get_settings().RUN_WORKER_IN_WEB_PROCESS = False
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
    assert (
        canonicalize_group_url("https://www.facebook.com/groups/123456/")
        == "https://m.facebook.com/groups/123456/?sorting_setting=CHRONOLOGICAL"
    )
    assert (
        canonicalize_group_url("facebook.com/groups/abc?ref=share")
        == "https://m.facebook.com/groups/abc?ref=share&sorting_setting=CHRONOLOGICAL"
    )
    assert (
        canonicalize_group_url("http://m.facebook.com/groups/foo-bar")
        == "https://m.facebook.com/groups/foo-bar?sorting_setting=CHRONOLOGICAL"
    )

    # Invalid URLs
    with pytest.raises(ValueError):
        canonicalize_group_url("https://google.com")
    with pytest.raises(ValueError):
        canonicalize_group_url("https://www.facebook.com/somepage")

    # Lookalike hosts that merely contain "facebook.com" as a substring must
    # be rejected, not just hosts that don't contain it at all.
    with pytest.raises(ValueError):
        canonicalize_group_url("https://facebook.com.evil.com/groups/123456/")
    with pytest.raises(ValueError):
        canonicalize_group_url("https://evilfacebook.com/groups/123456/")
    with pytest.raises(ValueError):
        canonicalize_group_url("https://notfacebook.com/groups/123456/")


def test_unauthenticated_api(client):
    # API endpoints should fail without authorization
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/groups").status_code == 401
    assert client.get("/api/keywords").status_code == 401
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/debug/dom").status_code == 401
    assert client.get("/api/debug/screenshot").status_code == 401
    assert client.get("/api/debug/login").status_code == 401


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
    add_response = client.post(
        "/api/groups",
        data={"name": "Test Neighborhood Group", "url": "https://www.facebook.com/groups/testneighborhood/?ref=share"},
        cookies=cookies,
    )
    assert add_response.status_code == 200
    assert add_response.json()["status"] == "success"
    assert (
        add_response.json()["url"]
        == "https://m.facebook.com/groups/testneighborhood/?ref=share&sorting_setting=CHRONOLOGICAL"
    )

    # Get group list
    list_response = client.get("/api/groups", cookies=cookies)
    assert list_response.status_code == 200
    groups = list_response.json()
    assert len(groups) == 1
    assert groups[0]["name"] == "Test Neighborhood Group"
    assert groups[0]["url"] == "https://m.facebook.com/groups/testneighborhood/?ref=share&sorting_setting=CHRONOLOGICAL"
    group_id = groups[0]["id"]

    # Add a global keyword
    add_kw = client.post("/api/keywords", data={"word": "baby clothes"}, cookies=cookies)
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
    update_group = client.post(f"/api/groups/{group_id}", data={"name": "Updated Neighborhood Group"}, cookies=cookies)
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
    with patch.dict("os.environ", {"SMTP_PASSWORD": "mysecretpassword"}):
        save_resp = client.post(
            "/api/settings",
            data={
                "smtp_user": "test@gmail.com",
                "alert_recipient": "recv@gmail.com",
                "smtp_password": "some_other_password",
                "notification_provider": "pushover",
                "pushover_user_key": "u123",
                "pushover_app_key": "a123",
            },
            cookies=cookies,
        )
        assert save_resp.status_code == 200

        # Get settings
        get_resp = client.get("/api/settings", cookies=cookies)
        assert get_resp.status_code == 200
        settings = get_resp.json()
        assert settings["smtp_user"] == "test@gmail.com"
        assert settings["alert_recipient"] == "recv@gmail.com"
        assert settings["has_password"] is True
        assert settings["has_pushover_user_key"] is True
        assert settings["has_pushover_app_key"] is True
        assert settings["pushover_user_key"] == "••••••••"
        assert settings["pushover_app_key"] == "••••••••"
        assert "u123" not in settings["pushover_user_key"]
        assert "a123" not in settings["pushover_app_key"]
        assert "smtp_password" not in settings  # Never returns the password

        # Test notification endpoint
        with patch("scraper.pushover.send_pushover_message", return_value=(True, "Success")) as mock_push:
            test_resp = client.post(
                "/api/test-notification",
                data={"notification_provider": "pushover", "pushover_user_key": "u123", "pushover_app_key": "a123"},
                cookies=cookies,
            )
            assert test_resp.status_code == 200
            assert test_resp.json()["status"] == "success"
            mock_push.assert_called_once()

        # Query DB directly to prove smtp_password was not written
        import sqlite3

        conn = sqlite3.connect(TEMP_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = 'smtp_password'")
        row = cur.fetchone()
        conn.close()
        assert row is None


def test_posts_and_screenshots(client, auth_cookie):
    cookies = {"session_token": auth_cookie}

    # Check listing posts
    resp = client.get("/api/posts", cookies=cookies)
    assert resp.status_code == 200
    posts = resp.json()
    assert set(posts) >= {"items", "total", "limit", "offset"}
    assert isinstance(posts["items"], list)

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


def _seed_matched_posts(db_path: str):
    import sqlite3
    from datetime import datetime, UTC

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("DELETE FROM posts")
    conn.commit()
    now = datetime.now(UTC).isoformat()
    cur.execute(
        """
        INSERT INTO posts (created_at, author, body, url, matched_keyword, alert_sent)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (now, "Alice", "Selling table", "https://www.facebook.com/groups/1/permalink/111/", "table", 1),
    )
    cur.execute(
        """
        INSERT INTO posts (created_at, author, body, url, matched_keyword, alert_sent)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (now, "Bob", "Free chair", "https://www.facebook.com/groups/1/permalink/222/", "chair", 1),
    )
    cur.execute(
        """
        INSERT INTO posts (created_at, author, body, url, matched_keyword, alert_sent)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (now, "Carol", "Unmatched post", "https://www.facebook.com/groups/1/permalink/333/", None, 0),
    )
    conn.commit()
    cur.execute("SELECT id FROM posts WHERE matched_keyword IS NOT NULL ORDER BY id")
    matched_ids = [row[0] for row in cur.fetchall()]
    conn.close()
    return matched_ids


def test_delete_single_post(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    matched_ids = _seed_matched_posts(TEMP_DB_PATH)
    post_id = matched_ids[0]

    resp = client.delete(f"/api/posts/{post_id}", cookies=cookies)
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    assert resp.json()["deleted"] == 1

    list_resp = client.get("/api/posts?matched_only=true", cookies=cookies)
    remaining_ids = [p["id"] for p in list_resp.json()["items"]]
    assert post_id not in remaining_ids

    missing_resp = client.delete("/api/posts/99999", cookies=cookies)
    assert missing_resp.status_code == 404


def test_bulk_delete_posts(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    matched_ids = _seed_matched_posts(TEMP_DB_PATH)

    resp = client.post(
        "/api/posts/bulk-delete",
        json={"ids": matched_ids},
        cookies=cookies,
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    assert resp.json()["deleted"] == len(matched_ids)

    list_resp = client.get("/api/posts?matched_only=true", cookies=cookies)
    assert list_resp.json()["items"] == []

    # Unmatched post should remain
    import sqlite3

    conn = sqlite3.connect(TEMP_DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM posts WHERE matched_keyword IS NULL")
    assert cur.fetchone()[0] == 1
    conn.close()


def test_bulk_delete_empty_ids(client, auth_cookie):
    cookies = {"session_token": auth_cookie}
    resp = client.post("/api/posts/bulk-delete", json={"ids": []}, cookies=cookies)
    assert resp.status_code == 200
    assert resp.json()["deleted"] == 0


def test_bulk_delete_rejects_oversized_ids_list(client, auth_cookie):
    from app.models import MAX_BULK_DELETE_IDS

    cookies = {"session_token": auth_cookie}
    too_many_ids = list(range(1, MAX_BULK_DELETE_IDS + 2))
    resp = client.post("/api/posts/bulk-delete", json={"ids": too_many_ids}, cookies=cookies)
    assert resp.status_code == 422

    # The maximum allowed count should still be accepted (validation only,
    # no posts need to actually exist for this to pass request validation).
    exactly_max_ids = list(range(1, MAX_BULK_DELETE_IDS + 1))
    resp_ok = client.post("/api/posts/bulk-delete", json={"ids": exactly_max_ids}, cookies=cookies)
    assert resp_ok.status_code == 200


def test_status_parse_stats(client, auth_cookie):
    import sqlite3
    from datetime import datetime, UTC, timedelta

    cookies = {"session_token": auth_cookie}
    now = datetime.now(UTC)
    timestamps = {
        "recent": (now - timedelta(minutes=30)).isoformat(),
        "within_12h": (now - timedelta(hours=6)).isoformat(),
        "within_24h": (now - timedelta(hours=20)).isoformat(),
        "old": (now - timedelta(days=2)).isoformat(),
    }

    conn = sqlite3.connect(TEMP_DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM posts")
    cur.execute("DELETE FROM settings WHERE key = 'parsed_posts_total'")
    conn.commit()

    for created_at in timestamps.values():
        cur.execute(
            """
            INSERT INTO posts (created_at, author, body, url, matched_keyword, alert_sent)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (created_at, "Author", "Body", f"https://www.facebook.com/groups/1/permalink/{created_at}/", None, 0),
        )
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("parsed_posts_total", "10"),
    )
    conn.commit()
    conn.close()

    resp = client.get("/api/status", cookies=cookies)
    assert resp.status_code == 200
    stats = resp.json()["parse_stats"]
    assert stats["total"] == 10
    assert stats["last_24h"] == 3
    assert stats["last_12h"] == 2
    assert stats["last_1h"] == 1


def test_status_image_stats(client, auth_cookie):
    import sqlite3
    from datetime import datetime, UTC, timedelta

    cookies = {"session_token": auth_cookie}
    now = datetime.now(UTC)
    timestamps = {
        "recent": (now - timedelta(minutes=30)).isoformat(),
        "within_12h": (now - timedelta(hours=6)).isoformat(),
        "within_24h": (now - timedelta(hours=20)).isoformat(),
        "old": (now - timedelta(days=2)).isoformat(),
    }

    conn = sqlite3.connect(TEMP_DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM vision_image_events")
    cur.execute("DELETE FROM settings WHERE key = 'images_processed_total'")
    conn.commit()

    for idx, created_at in enumerate(timestamps.values()):
        cur.execute(
            """
            INSERT INTO vision_image_events (processed_at, image_url_hash, image_url, cache_hit)
            VALUES (?, ?, ?, ?)
            """,
            (created_at, f"hash{idx}", f"http://example.com/{idx}.jpg", 0),
        )
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("images_processed_total", "10"),
    )
    conn.commit()
    conn.close()

    resp = client.get("/api/status", cookies=cookies)
    assert resp.status_code == 200
    stats = resp.json()["image_stats"]
    assert stats["total"] == 10
    assert stats["last_24h"] == 3
    assert stats["last_12h"] == 2
    assert stats["last_1h"] == 1


def test_status_vision_usage(client, auth_cookie):
    import sqlite3
    from scraper import scraper as scr
    from scraper.scraper import _current_vision_month

    cookies = {"session_token": auth_cookie}
    month = _current_vision_month()

    conn = sqlite3.connect(TEMP_DB_PATH)
    cur = conn.cursor()
    for key in (
        "azure_vision_usage_month",
        "azure_vision_usage_count",
        "google_vision_usage_month",
        "google_vision_usage_count",
        "azure_vision_monthly_limit",
        "google_vision_monthly_limit",
    ):
        cur.execute("DELETE FROM settings WHERE key = ?", (key,))
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_month", month),
    )
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_count", "42"),
    )
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("google_vision_usage_month", month),
    )
    cur.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        ("google_vision_usage_count", "7"),
    )
    conn.commit()
    conn.close()

    resp = client.get("/api/status", cookies=cookies)
    assert resp.status_code == 200
    usage = resp.json()["vision_usage"]
    assert usage["azure"]["count"] == 42
    assert usage["azure"]["limit"] == scr.AZURE_VISION_MONTHLY_LIMIT
    assert usage["azure"]["month"] == month
    assert usage["google"]["count"] == 7
    assert usage["google"]["limit"] == scr.GOOGLE_VISION_MONTHLY_LIMIT
    assert usage["google"]["month"] == month


def test_login_debug_api(client, auth_cookie, tmp_path, monkeypatch):
    from scraper.config import get_settings

    debug_dir = tmp_path / "login-debug"
    debug_dir.mkdir()
    (debug_dir / "20260624T120000_pre_login.png").write_bytes(b"png")
    (debug_dir / "20260624T120000_pre_login.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "LOGIN_DEBUG_DIR", str(debug_dir))

    cookies = {"session_token": auth_cookie}
    resp = client.get("/api/debug/login", cookies=cookies)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 2
    assert data[0]["step"] == "pre_login"

    resp = client.get("/api/debug/login/20260624T120000_pre_login.png", cookies=cookies)
    assert resp.status_code == 200
    assert resp.content == b"png"

    resp = client.get("/api/debug/login/evil..png", cookies=cookies)
    assert resp.status_code == 400


def test_list_keywords_groups_hits(client, auth_cookie):
    import sqlite3

    cookies = {"session_token": auth_cookie}
    conn = sqlite3.connect(TEMP_DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("baby clothes", "2026-06-20T00:00:00Z"),
    )
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("treadmill", "2026-06-20T00:00:00Z"),
    )
    cur.executemany(
        """
        INSERT INTO posts (
            created_at, author, body, url, matched_keyword, alert_sent
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "2026-06-21T10:00:00Z",
                "Alice",
                "Baby clothes bundle",
                "https://www.facebook.com/groups/test/permalink/1/",
                "baby clothes",
                1,
            ),
            (
                "2026-06-22T10:00:00Z",
                "Bob",
                "More baby clothes",
                "https://www.facebook.com/groups/test/permalink/2/",
                "baby clothes",
                1,
            ),
            (
                "2026-06-23T10:00:00Z",
                "Carol",
                "Free treadmill",
                "https://www.facebook.com/groups/test/permalink/3/",
                "treadmill",
                1,
            ),
        ],
    )
    conn.commit()
    conn.close()

    resp = client.get("/api/keywords", cookies=cookies)
    assert resp.status_code == 200
    keywords = {kw["word"]: kw for kw in resp.json()}

    assert keywords["baby clothes"]["hits_count"] == 2
    assert keywords["treadmill"]["hits_count"] == 1
    assert len(keywords["baby clothes"]["hits"]) == 2
    assert keywords["baby clothes"]["hits"][0]["author"] == "Bob"
    assert keywords["baby clothes"]["hits"][1]["author"] == "Alice"
    assert keywords["treadmill"]["hits"][0]["author"] == "Carol"


def test_init_db_creates_post_indexes(monkeypatch):
    import scraper.scraper as scr
    from scraper.config import get_settings

    db_path = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
    try:
        monkeypatch.setattr(get_settings(), "DB_PATH", db_path)
        conn = scr.init_db()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'posts'")
        index_names = {row[0] for row in cur.fetchall()}
        conn.close()
        assert "idx_posts_matched_keyword" in index_names
        assert "idx_posts_matched_created" in index_names
        assert "idx_posts_matched_only_created" in index_names
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_post_processing_logs_api(client, auth_cookie):
    import sqlite3
    from scraper.db import insert_post_processing_log

    cookies = {"session_token": auth_cookie}

    # Add a mock log directly to DB
    conn = sqlite3.connect(os.environ["DB_PATH"])
    insert_post_processing_log(
        conn,
        run_id="run_api_1",
        group_url="https://m.facebook.com/groups/api-test",
        author="Alice",
        post_time="10m ago",
        body="Stroller for sale",
        image_urls=["http://img.jpg"],
        fb_post_id="999",
        signature="sig-api-1",
        matched=True,
        matched_keyword="stroller",
        skip_reason=None,
        process_log="Matched!",
    )
    insert_post_processing_log(
        conn,
        run_id="run_api_1",
        group_url="https://m.facebook.com/groups/api-test",
        author="Bob",
        post_time="5m ago",
        body="Just clean comments",
        image_urls=[],
        fb_post_id="888",
        signature="sig-api-2",
        matched=False,
        matched_keyword=None,
        skip_reason="No match",
        process_log="Missed",
    )
    conn.close()

    # Query API (unauthenticated)
    client.cookies.clear()
    resp = client.get("/api/post-processing-logs")
    assert resp.status_code == 401

    # Query API (authenticated)
    resp = client.get("/api/post-processing-logs", cookies=cookies)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 2

    # Check ordering (descending scraped_at)
    assert data[0]["author"] == "Bob"
    assert data[0]["matched"] == 0
    assert data[1]["author"] == "Alice"
    assert data[1]["matched"] == 1

    # Test filtering by matched
    resp = client.get("/api/post-processing-logs?matched=1", cookies=cookies)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["author"] == "Alice"


def test_api_posts_includes_match_without_permalink(client, auth_cookie):
    import sqlite3
    from scraper.db import insert_post_processing_log

    cookies = {"session_token": auth_cookie}
    conn = sqlite3.connect(os.environ["DB_PATH"])
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free table",
            None,
            "[]",
            "post-1",
            "1 hour ago",
            "seller|free table",
            "https://m.facebook.com/groups/test",
            "table",
            0,
        ),
    )
    insert_post_processing_log(
        conn,
        "run-search",
        "https://m.facebook.com/groups/test",
        "Alice",
        "1 hour ago",
        "Free stroller unique-open-url-search",
        [],
        "post-search",
        "alice|free stroller",
        matched=True,
        matched_keyword="stroller",
        skip_reason=None,
        process_log="Matched stroller unique-open-url-search",
    )
    conn.commit()
    conn.close()

    resp = client.get("/api/posts", cookies=cookies)
    assert resp.status_code == 200
    data = resp.json()
    row = next(post for post in data["items"] if post["fb_post_id"] == "post-1")
    assert row["url"] is None
    assert row["open_url"] is None
    assert row["group_fallback_url"] == "https://m.facebook.com/groups/test"
    assert row["matched_keyword"] == "table"
    assert row["alert_sent"] == 0

    # Test searching
    resp = client.get("/api/post-processing-logs?search=unique-open-url-search", cookies=cookies)
    assert resp.status_code == 200


def test_api_posts_pagination_search_and_media_fields(client, auth_cookie):
    import sqlite3

    cookies = {"session_token": auth_cookie}
    conn = sqlite3.connect(os.environ["DB_PATH"])
    cur = conn.cursor()
    cur.execute("DELETE FROM posts")
    cur.execute("DELETE FROM groups")
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Neighborhood Freecycle", "https://m.facebook.com/groups/test", "2026-07-04T00:00:00Z"),
    )
    rows = [
        (
            "2026-07-04T00:00:03Z",
            "Alice",
            "Free stroller with rain cover",
            "https://www.facebook.com/groups/test/posts/1/",
            '["https://cdn.facebook.com/avatar/p50x50.jpg", "https://cdn.facebook.com/photos/stroller.jpg"]',
            "post-1",
            "stroller",
            "legacy-screenshot-b64",
        ),
        (
            "2026-07-04T00:00:02Z",
            "Bob",
            "ISO dining table",
            None,
            '["https://static.xx.fbcdn.net/rsrc.php/icon.png", "https://cdn.facebook.com/photos/table.jpg"]',
            "post-2",
            "table",
            None,
        ),
        (
            "2026-07-04T00:00:01Z",
            "Cara",
            "Free chair",
            None,
            "[]",
            "post-3",
            "chair",
            None,
        ),
    ]
    for row in rows:
        cur.execute(
            """
            INSERT INTO posts (
                created_at, author, body, url, image_urls, fb_post_id, group_url,
                matched_keyword, alert_sent, screenshot
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (row[0], row[1], row[2], row[3], row[4], row[5], "https://m.facebook.com/groups/test", row[6], row[7]),
        )
    conn.commit()
    conn.close()

    resp = client.get("/api/posts?limit=25&offset=0&search=post-2", cookies=cookies)
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 1
    assert payload["limit"] == 25
    item = payload["items"][0]
    assert item["author"] == "Bob"
    assert item["media_image_urls"] == ["https://cdn.facebook.com/photos/table.jpg"]
    assert item["media_count"] == 1
    assert item["screenshot_available"] is False
    assert item["group_name"] == "Neighborhood Freecycle"

    resp = client.get("/api/posts?limit=25&matched_keyword=stroller", cookies=cookies)
    item = resp.json()["items"][0]
    assert item["body"] == "Free stroller with rain cover"
    assert item["media_image_urls"] == ["https://cdn.facebook.com/photos/stroller.jpg"]
    assert item["screenshot_available"] is True
    assert item["screenshot_url"] == f"/api/posts/{item['id']}/screenshot"
