from unittest.mock import MagicMock, patch
from scraper.config import get_settings, override_settings
from scraper.scraper import find_matching_keyword, extract_post_id, scrape_once
from scraper.scrape_types import ScrapedMatch


def test_find_matching_keyword():
    keywords = ["baby clothes", " stroller", "toy"]

    # Matches case-insensitively
    assert find_matching_keyword("I have some baby clothes for sale", keywords) == "baby clothes"
    assert find_matching_keyword("Baby Clothes are great", keywords) == "baby clothes"

    # Matches substring spacing
    assert find_matching_keyword("A new stroller for sale", keywords) == " stroller"

    # Matches multiple keywords (returns first match in list order)
    assert find_matching_keyword("baby clothes and toy", keywords) == "baby clothes"

    # No match
    assert find_matching_keyword("looking for shoes", keywords) is None
    assert find_matching_keyword("", keywords) is None
    assert find_matching_keyword(None, keywords) is None
    assert find_matching_keyword("some text", []) is None


def test_extract_post_id():
    assert extract_post_id("https://m.facebook.com/groups/123/permalink/456789/?ref=share") == "456789"
    assert extract_post_id("https://www.facebook.com/groups/abc/posts/112233/?_rdr") == "112233"
    assert extract_post_id("https://m.facebook.com/story.php?story_fbid=556677&id=8899") == "556677"
    assert extract_post_id("https://www.facebook.com/share/p/18aL9e94t2/?mibextid=NSMWBT") == "18aL9e94t2"
    assert extract_post_id(None) is None
    assert extract_post_id("https://google.com") is None
    # Never trust post-shaped paths on non-Facebook origins.
    assert extract_post_id("https://example.com/groups/testgroup/posts/12345/") is None
    assert extract_post_id("https://facebook.com.evil.com/groups/testgroup/posts/12345/") is None
    assert extract_post_id("ftp://www.facebook.com/groups/testgroup/posts/12345/") is None


def test_canonicalize_url():
    from scraper.scraper import canonicalize_url

    # story.php keeping and sorting story_fbid and id, normalizing domain
    assert (
        canonicalize_url("https://m.facebook.com/story.php?story_fbid=556677&id=8899&mibextid=123")
        == "https://www.facebook.com/story.php?id=8899&story_fbid=556677"
    )
    assert (
        canonicalize_url("https://m.facebook.com/story.php?id=8899&story_fbid=556677")
        == "https://www.facebook.com/story.php?id=8899&story_fbid=556677"
    )

    # permalinks stripping all parameters and normalizing domain
    assert (
        canonicalize_url("https://m.facebook.com/groups/123/permalink/456789/?ref=share&mibextid=123")
        == "https://www.facebook.com/groups/123/permalink/456789/"
    )

    # share links stripping all parameters and normalizing domain
    assert (
        canonicalize_url("https://www.facebook.com/share/p/18aL9e94t2/?mibextid=NSMWBT")
        == "https://www.facebook.com/share/p/18aL9e94t2/"
    )

    # handles None/empty
    assert canonicalize_url(None) is None


def test_make_post_signature_time_agnostic():
    from scraper.scraper import make_post_signature

    sig1 = make_post_signature("Alice", "6h ago", "Selling treadmill")
    sig2 = make_post_signature("Alice", "Yesterday at 4:30 PM", "Selling treadmill")

    # Signatures must be identical regardless of the relative time text
    assert sig1 == sig2
    assert sig1 == "alice|selling treadmill"


def test_make_post_signature_image_url_stable():
    from scraper.scraper import make_post_signature

    url_a = "https://cdn.xx.fbcdn.net/v/t39.30808-6/123_n.jpg?oh=abc&oe=DEF"
    url_b = "https://cdn.xx.fbcdn.net/v/t39.30808-6/123_n.jpg?oh=xyz&oe=GHI"
    sig_a = make_post_signature("Bob", "1h ago", "", [url_a])
    sig_b = make_post_signature("Bob", "2h ago", "", [url_b])
    assert sig_a == sig_b


def test_make_post_signature_image_only():
    from scraper.scraper import make_post_signature

    # Empty body, but has image_urls
    sig1 = make_post_signature("Bob", "1h ago", "", ["https://cdn.xx.fbcdn.net/v/t39.30808-6/123_n.jpg"])
    sig2 = make_post_signature("Bob", "2h ago", "", ["https://cdn.xx.fbcdn.net/v/t39.30808-6/123_n.jpg"])

    assert sig1 == sig2
    assert "bob|image_only|" in sig1

    # Different image url must result in different signature
    sig3 = make_post_signature("Bob", "1h ago", "", ["https://cdn.xx.fbcdn.net/v/t39.30808-6/456_n.jpg"])
    assert sig1 != sig3


def test_find_matching_keyword_in_labels():
    from scraper.scraper import find_matching_keyword_in_labels

    keywords = ["treadmill", "plant"]

    # Matches case insensitively & substring
    assert find_matching_keyword_in_labels(["Houseplant", "Flora"], keywords) == "plant"
    assert find_matching_keyword_in_labels(["Treadmill machine"], keywords) == "treadmill"

    # No match
    assert find_matching_keyword_in_labels(["Car", "Wheel"], keywords) is None
    assert find_matching_keyword_in_labels([], keywords) is None


def test_analyze_post_images_with_vision_mock(tmp_path):
    from unittest.mock import patch, MagicMock
    from scraper import scraper as scr
    import os

    get_settings().DB_PATH = str(tmp_path / "test.db")
    conn = scr.init_db()

    env = {
        "GOOGLE_VISION_API_KEY": "fake_api_key",
        "AZURE_VISION_ENDPOINT": "",
        "AZURE_VISION_API_KEY": "",
    }
    with patch.dict(os.environ, env, clear=False):
        with patch("requests.get") as mock_get, patch("google.cloud.vision.ImageAnnotatorClient") as mock_client_cls:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = b"fake_image_bytes"
            mock_get.return_value = mock_resp

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_label_ann = MagicMock()
            mock_label_ann.description = "We found a Houseplant"
            mock_label_resp = MagicMock()
            mock_label_resp.label_annotations = [mock_label_ann]
            mock_client.label_detection.return_value = mock_label_resp
            mock_client.object_localization.return_value = MagicMock(localized_object_annotations=[])

            url = "http://example.com/img.jpg"
            matched_kw, images_b64, rationale = scr.analyze_post_images_with_vision(conn, [url], ["plant"])

            assert matched_kw == "plant"
            assert len(images_b64) == 1
            assert images_b64[0] is not None
            assert "Google Vision matched keyword 'plant'" in rationale
            mock_client.label_detection.assert_called_once()

            mock_client.label_detection.reset_mock()
            mock_get.reset_mock()

            matched_kw2, images_b642, rationale2 = scr.analyze_post_images_with_vision(conn, [url], ["plant"])

            assert matched_kw2 == "plant"
            assert len(images_b642) == 1
            assert rationale2 is not None
            mock_client.label_detection.assert_not_called()
            mock_get.assert_not_called()


def test_record_vision_image_event_increments_stats(tmp_path):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "test.db")
    conn = scr.init_db()

    scr.record_vision_image_event(conn, "abc123", "http://example.com/a.jpg", cache_hit=False)
    scr.record_vision_image_event(conn, "def456", "http://example.com/b.jpg", cache_hit=True)

    stats = scr.get_image_stats(conn)
    assert stats["total"] == 2
    assert stats["last_1h"] == 2


def test_azure_vision_analyze_mock(tmp_path):
    import sqlite3
    from unittest.mock import patch, MagicMock
    from scraper.scraper import (
        analyze_post_images_with_vision,
        _parse_azure_vision_response,
    )
    import os

    parsed = _parse_azure_vision_response(
        {
            "tagsResult": {"values": [{"name": "Houseplant"}]},
            "objectsResult": {"values": [{"tags": [{"name": "potted plant"}]}]},
        }
    )
    assert parsed[0] == ["Houseplant"]
    assert parsed[1] == ["potted plant"]

    db_file = tmp_path / "azure_vision.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()

    azure_response = {
        "tagsResult": {"values": [{"name": "Houseplant"}]},
        "objectsResult": {"values": []},
    }
    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 200
    mock_post_resp.json.return_value = azure_response

    env = {
        "AZURE_VISION_ENDPOINT": "https://test.cognitiveservices.azure.com",
        "AZURE_VISION_API_KEY": "azure-key-1",
        "GOOGLE_VISION_API_KEY": "",
        "GOOGLE_APPLICATION_CREDENTIALS": "",
        "GOOGLE_APPLICATION_CREDENTIALS_JSON": "",
    }
    with patch.dict(os.environ, env, clear=False):
        with patch("requests.get") as mock_get, patch("requests.post", return_value=mock_post_resp) as mock_post:
            mock_get_resp = MagicMock()
            mock_get_resp.status_code = 200
            mock_get_resp.content = b"fake_image_bytes"
            mock_get.return_value = mock_get_resp

            matched_kw, images_b64, rationale = analyze_post_images_with_vision(
                conn,
                ["http://example.com/img.jpg"],
                ["plant"],
            )

            assert matched_kw == "plant"
            assert len(images_b64) == 1
            assert "Azure Vision matched keyword 'plant'" in rationale
            mock_post.assert_called_once()

            cur = conn.cursor()
            cur.execute("SELECT value FROM settings WHERE key = 'azure_vision_usage_count'")
            row = cur.fetchone()
            assert row is not None
            assert int(row[0]) == 1
    conn.close()


def test_vision_falls_back_to_google_when_azure_quota_exceeded(tmp_path):
    import sqlite3
    from unittest.mock import patch, MagicMock
    from scraper.scraper import analyze_post_images_with_vision, AZURE_VISION_MONTHLY_LIMIT
    import os

    db_file = tmp_path / "quota_test.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    from scraper.scraper import _current_vision_month

    month = _current_vision_month()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_month", month),
    )
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_count", str(AZURE_VISION_MONTHLY_LIMIT)),
    )
    conn.commit()

    env = {
        "AZURE_VISION_ENDPOINT": "https://test.cognitiveservices.azure.com",
        "AZURE_VISION_API_KEY": "azure-key-1",
        "GOOGLE_VISION_API_KEY": "fake_google_key",
    }
    with patch.dict(os.environ, env, clear=False):
        with (
            patch("requests.get") as mock_get,
            patch("requests.post") as mock_post,
            patch("google.cloud.vision.ImageAnnotatorClient") as mock_client_cls,
        ):
            mock_get_resp = MagicMock()
            mock_get_resp.status_code = 200
            mock_get_resp.content = b"fake_image_bytes"
            mock_get.return_value = mock_get_resp

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_label_ann = MagicMock()
            mock_label_ann.description = "Houseplant"
            mock_client.label_detection.return_value = MagicMock(label_annotations=[mock_label_ann])
            mock_client.object_localization.return_value = MagicMock(localized_object_annotations=[])

            matched_kw, _, rationale = analyze_post_images_with_vision(
                conn,
                ["http://example.com/img.jpg"],
                ["plant"],
            )

            assert matched_kw == "plant"
            assert "Google Vision matched keyword 'plant'" in rationale
            mock_post.assert_not_called()
    conn.close()


def test_vision_skips_when_both_quotas_exceeded(tmp_path):
    import sqlite3
    from unittest.mock import patch, MagicMock
    from scraper.scraper import (
        analyze_post_images_with_vision,
        AZURE_VISION_MONTHLY_LIMIT,
        GOOGLE_VISION_MONTHLY_LIMIT,
        _current_vision_month,
    )
    import os

    db_file = tmp_path / "both_quota.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    month = _current_vision_month()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_month", month),
    )
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_count", str(AZURE_VISION_MONTHLY_LIMIT)),
    )
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("google_vision_usage_month", month),
    )
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("google_vision_usage_count", str(GOOGLE_VISION_MONTHLY_LIMIT)),
    )
    conn.commit()

    env = {
        "AZURE_VISION_ENDPOINT": "https://test.cognitiveservices.azure.com",
        "AZURE_VISION_API_KEY": "azure-key-1",
        "GOOGLE_VISION_API_KEY": "fake_google_key",
    }
    with patch.dict(os.environ, env, clear=False):
        with (
            patch("requests.get") as mock_get,
            patch("requests.post") as mock_post,
            patch("google.cloud.vision.ImageAnnotatorClient") as mock_client_cls,
        ):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            matched_kw, images_b64, rationale = analyze_post_images_with_vision(
                conn,
                ["http://example.com/img.jpg"],
                ["plant"],
            )

            assert matched_kw is None
            assert images_b64 == []
            assert rationale is None
            mock_get.assert_not_called()
            mock_post.assert_not_called()
            mock_client.label_detection.assert_not_called()
            mock_client.object_localization.assert_not_called()
    conn.close()


def test_vision_cache_works_when_both_quotas_exceeded(tmp_path):
    from unittest.mock import patch, MagicMock
    from scraper import scraper as scr
    import os

    get_settings().DB_PATH = str(tmp_path / "cache_quota.db")
    conn = scr.init_db()

    month = scr._current_vision_month()
    scr.set_setting(conn, "azure_vision_usage_month", month)
    scr.set_setting(conn, "azure_vision_usage_count", str(scr.AZURE_VISION_MONTHLY_LIMIT))
    scr.set_setting(conn, "google_vision_usage_month", month)
    scr.set_setting(conn, "google_vision_usage_count", str(scr.GOOGLE_VISION_MONTHLY_LIMIT))

    url = "http://example.com/cached.jpg"
    url_hash = scr.hash_image_url(url)
    scr.upsert_vision_image_cache(conn, url_hash, url, "plant", "cached match", "cached_b64")

    env = {
        "AZURE_VISION_ENDPOINT": "https://test.cognitiveservices.azure.com",
        "AZURE_VISION_API_KEY": "azure-key-1",
        "GOOGLE_VISION_API_KEY": "fake_google_key",
    }
    with patch.dict(os.environ, env, clear=False):
        with (
            patch("requests.get") as mock_get,
            patch("requests.post") as mock_post,
            patch("google.cloud.vision.ImageAnnotatorClient") as mock_client_cls,
        ):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            matched_kw, images_b64, rationale = scr.analyze_post_images_with_vision(conn, [url], ["plant"])

            assert matched_kw == "plant"
            assert rationale == "cached match"
            assert images_b64 == ["cached_b64"]
            mock_get.assert_not_called()
            mock_post.assert_not_called()
            mock_client.label_detection.assert_not_called()
            mock_client.object_localization.assert_not_called()


def test_vision_usage_monthly_reset(tmp_path):
    import sqlite3
    from scraper.scraper import get_vision_usage, increment_vision_usage

    db_file = tmp_path / "usage_reset.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_month", "2020-01"),
    )
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_count", "999"),
    )
    conn.commit()

    assert get_vision_usage(conn, "azure") == 0

    increment_vision_usage(conn, "azure", 3)
    assert get_vision_usage(conn, "azure") == 3
    conn.close()


def test_capture_element_screenshot_base64_resize():
    from unittest.mock import MagicMock
    from scraper.scraper import capture_element_screenshot_base64
    from PIL import Image
    import io
    import base64

    # Create a 1200x900 dummy viewport PNG
    viewport_img = Image.new("RGB", (1200, 900), color="blue")
    viewport_bytes = io.BytesIO()
    viewport_img.save(viewport_bytes, format="PNG")
    viewport_png = viewport_bytes.getvalue()

    # Bounding rect: element at x=0, y=0, 900x600 inside the 1200x900 viewport
    fake_rect = {"x": 0, "y": 0, "w": 900, "h": 600}

    mock_driver = MagicMock()
    mock_element = MagicMock()

    # execute_script: first call is scrollIntoView (returns None), second is getBoundingClientRect (returns rect)
    mock_driver.execute_script.side_effect = [None, fake_rect]
    mock_driver.get_screenshot_as_png.return_value = viewport_png

    b64_res = capture_element_screenshot_base64(mock_driver, mock_element)
    assert b64_res is not None

    # Decode and check: crop was 900x600, then resized to max_width=800
    res_bytes = base64.b64decode(b64_res)
    res_img = Image.open(io.BytesIO(res_bytes))
    assert res_img.size[0] == 800  # max_width=800
    assert res_img.size[1] == 800 * 600 // 900  # proportional height = 533


def test_signature_db_migration(tmp_path):
    import sqlite3
    import scraper.scraper as scr

    db_file = tmp_path / "test_migration.db"

    # Connect and insert old signatures directly
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()

    # Create target schema
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   TEXT NOT NULL,
            author       TEXT,
            body         TEXT,
            url          TEXT,
            image_urls   TEXT,
            fb_post_id   TEXT,
            fb_post_time TEXT,
            signature    TEXT,
            group_url    TEXT,
            matched_keyword TEXT,
            alert_sent   INTEGER DEFAULT 0
        )
        """
    )

    # Insert old format signatures
    cur.execute(
        "INSERT INTO posts (created_at, signature) VALUES (?, ?)",
        ("2026-06-20", "sue ellston|6h ago|can anyone use this metal bar?"),
    )
    cur.execute(
        "INSERT INTO posts (created_at, signature) VALUES (?, ?)",
        ("2026-06-20", "sarah beausoleil|Yesterday at 4:30 PM|iso stuff"),
    )
    # Insert already migrated or unrelated signature format
    cur.execute(
        "INSERT INTO posts (created_at, signature) VALUES (?, ?)", ("2026-06-20", "unrelated_sig_without_pipes")
    )
    conn.commit()
    conn.close()

    # Now run init_db pointing to this database
    with override_settings(DB_PATH=str(db_file), TARGET_URLS=[], TARGET_URL=None):
        migrated_conn = scr.init_db()
        migrated_cur = migrated_conn.cursor()

        migrated_cur.execute("SELECT id, signature FROM posts ORDER BY id")
        rows = migrated_cur.fetchall()

        # Row 1 should be migrated to 2-part
        assert rows[0][1] == "sue ellston|can anyone use this metal bar?"
        # Row 2 should be migrated to 2-part
        assert rows[1][1] == "sarah beausoleil|iso stuff"
        # Row 3 should be unchanged
        assert rows[2][1] == "unrelated_sig_without_pipes"
        migrated_conn.close()


def test_prune_old_posts_3_days(tmp_path):
    import sqlite3
    import datetime as dt
    from scraper.scraper import prune_old_posts

    db_file = tmp_path / "test_pruning.db"
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   TEXT NOT NULL,
            matched_keyword TEXT
        )
        """
    )

    # Insert posts with different created_at values
    now = dt.datetime.now(dt.UTC)
    two_days_ago = (now - dt.timedelta(days=2)).isoformat()
    four_days_ago = (now - dt.timedelta(days=4)).isoformat()

    # 1. Unmatched post 2 days ago (keep)
    cur.execute("INSERT INTO posts (created_at, matched_keyword) VALUES (?, ?)", (two_days_ago, None))
    # 2. Unmatched post 4 days ago (delete)
    cur.execute("INSERT INTO posts (created_at, matched_keyword) VALUES (?, ?)", (four_days_ago, None))
    # 3. Matched post 4 days ago (keep)
    cur.execute("INSERT INTO posts (created_at, matched_keyword) VALUES (?, ?)", (four_days_ago, "plant"))

    conn.commit()

    # Run pruning
    prune_old_posts(conn)

    cur.execute("SELECT id, created_at, matched_keyword FROM posts ORDER BY id")
    rows = cur.fetchall()

    # Check that post 2 was deleted, but 1 and 3 are kept
    assert len(rows) == 2
    assert rows[0][1] == two_days_ago
    assert rows[1][2] == "plant"

    conn.close()


def test_cleanup_chrome_profile_locks(tmp_path):
    import os
    from scraper.scraper import cleanup_chrome_profile_locks

    profile_dir = tmp_path / "chrome-profile"
    profile_dir.mkdir()

    # Create mock lock files
    lock_file = profile_dir / "lock"
    lock_file.write_text("lock content")

    singleton_lock = profile_dir / "SingletonLock"
    # Create as symlink if supported, otherwise regular file
    try:
        os.symlink("nonexistent-target", str(singleton_lock))
    except (OSError, AttributeError):
        singleton_lock.write_text("singleton lock fallback")

    singleton_socket = profile_dir / "SingletonSocket"
    singleton_socket.write_text("socket")

    # Verify they exist
    assert os.path.lexists(str(lock_file))
    assert os.path.lexists(str(singleton_lock))
    assert os.path.lexists(str(singleton_socket))

    # Run cleanup
    with override_settings(CHROME_PROFILE_PATH=str(profile_dir)):
        cleanup_chrome_profile_locks()

    # Verify they are deleted
    assert not os.path.lexists(str(lock_file))
    assert not os.path.lexists(str(singleton_lock))
    assert not os.path.lexists(str(singleton_socket))


def test_default_cookies_json_path(tmp_path):
    from scraper.config import _default_cookies_json_path

    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    assert _default_cookies_json_path(str(profile)) == str(tmp_path / "cookies.json")


def test_detect_risk_checkpoint_url_and_text():
    from scraper.scraper import detect_risk_checkpoint

    class FakeEl:
        def __init__(self, text):
            self.text = text

    class FakeDriver:
        def __init__(self, url, body_text=""):
            self._url = url
            self._body_text = body_text

        @property
        def current_url(self):
            return self._url

        def find_element(self, by, value):
            return FakeEl(self._body_text)

    assert detect_risk_checkpoint(FakeDriver("https://m.facebook.com/checkpoint/")).startswith("SMS_CHECKPOINT:")
    assert detect_risk_checkpoint(
        FakeDriver("https://m.facebook.com/", "Enter the verification code we sent")
    ).startswith("SMS_CHECKPOINT:")
    assert detect_risk_checkpoint(FakeDriver("https://m.facebook.com/", "Welcome back")) is None


def test_capture_login_debug_writes_files(tmp_path, monkeypatch):
    import os
    import scraper.scraper as scr

    monkeypatch.setattr(get_settings(), "LOGIN_DEBUG_DIR", str(tmp_path))

    class FakeDriver:
        def get_screenshot_as_png(self):
            return b"fakepng"

        def execute_script(self, script):
            return "<html>debug</html>"

    result = scr.capture_login_debug(FakeDriver(), "pre_login")
    assert result is not None
    png_path, html_path = result
    assert os.path.exists(png_path)
    assert os.path.exists(html_path)
    assert png_path.endswith("_pre_login.png")
    assert html_path.endswith("_pre_login.html")


def test_google_vision_disabled_skips_fallback(tmp_path, monkeypatch):
    import sqlite3
    from unittest.mock import patch, MagicMock
    import scraper.scraper as scr
    from scraper.scraper import analyze_post_images_with_vision, AZURE_VISION_MONTHLY_LIMIT

    monkeypatch.setattr(get_settings(), "GOOGLE_VISION_ENABLED", False)

    db_file = tmp_path / "google_disabled.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    month = scr._current_vision_month()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_month", month),
    )
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        ("azure_vision_usage_count", str(AZURE_VISION_MONTHLY_LIMIT)),
    )
    conn.commit()

    env = {
        "AZURE_VISION_ENDPOINT": "https://test.cognitiveservices.azure.com",
        "AZURE_VISION_API_KEY": "azure-key-1",
        "GOOGLE_VISION_API_KEY": "fake_google_key",
    }
    with patch.dict("os.environ", env, clear=False):
        with patch("requests.get") as mock_get, patch("google.cloud.vision.ImageAnnotatorClient") as mock_client_cls:
            mock_get.return_value = MagicMock(status_code=200, content=b"bytes")
            matched_kw, _, _ = analyze_post_images_with_vision(conn, ["http://example.com/img.jpg"], ["plant"])
            assert matched_kw is None
            mock_client_cls.assert_not_called()
    conn.close()


def test_all_images_cached_with_no_match(tmp_path):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "cache_check.db")
    conn = scr.init_db()

    url = "http://cdn.example.com/photo.jpg"
    url_hash = scr.hash_image_url(url)
    scr.upsert_vision_image_cache(conn, url_hash, url, None, None, None)

    assert scr.all_images_cached_with_no_match(conn, [url]) is True
    scr.upsert_vision_image_cache(conn, url_hash, url, "plant", "matched", None)
    assert scr.all_images_cached_with_no_match(conn, [url]) is False
    conn.close()


def test_record_seen_post_dedup(tmp_path):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "seen.db")
    conn = scr.init_db()

    group_url = "https://m.facebook.com/groups/test"
    scr.record_seen_post(conn, "sig1|author|body", group_url, "post123")
    sigs = scr.load_existing_signatures(conn, group_url)
    ids = scr.load_existing_fb_post_ids(conn, group_url)
    assert "sig1|author|body" in sigs
    assert "post123" in ids
    conn.close()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.click_into_post")
@patch("scraper.scraper.dump_dom_via_js")
@patch("scraper.notifications.send_alert")
def test_funnel_cached_images_skip_copy_link(
    mock_send_alert,
    mock_dump_dom,
    mock_click_into,
    mock_extract_post,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
    tmp_path,
):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "funnel_cache.db")
    conn = scr.init_db()

    mock_check_session.return_value = (True, "OK")
    mock_container = MagicMock()
    mock_collect_containers.side_effect = [[mock_container], []]

    img_url = "http://cdn.example.com/chair.jpg"
    mock_body_el = MagicMock()
    mock_extract_post.return_value = (
        "Seller",
        "1 hour ago",
        "Nice chair for free",
        mock_body_el,
        [img_url],
        "999",
    )

    url_hash = scr.hash_image_url(img_url)
    scr.upsert_vision_image_cache(conn, url_hash, img_url, None, None, None)

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", "https://m.facebook.com/groups/test", "2026-06-20T00:00:00Z"),
    )
    group_id = cur.lastrowid
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("baby clothes", "2026-06-20T00:00:00Z"),
    )
    conn.commit()

    mock_driver = MagicMock()
    scrape_once(
        mock_driver,
        conn,
        group_id,
        "Test Group",
        "https://m.facebook.com/groups/test",
    )

    mock_click_into.assert_not_called()
    mock_send_alert.assert_not_called()
    cur.execute("SELECT COUNT(*) FROM posts")
    assert cur.fetchone()[0] == 0
    cur.execute("SELECT COUNT(*) FROM seen_posts")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.click_into_post")
@patch("scraper.scraper.dump_dom_via_js")
@patch("scraper.notifications.send_alert")
def test_in_cycle_fb_post_id_dedup(
    mock_send_alert,
    mock_dump_dom,
    mock_click_into,
    mock_extract_post,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
    tmp_path,
):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "funnel_dedup.db")
    conn = scr.init_db()

    mock_check_session.return_value = (True, "OK")
    mock_container_a = MagicMock()
    mock_container_b = MagicMock()
    mock_collect_containers.side_effect = [[mock_container_a, mock_container_b], []]

    mock_body_el = MagicMock()
    mock_extract_post.side_effect = [
        ("Seller", "1 hour ago", "baby clothes for sale", mock_body_el, [], "555"),
        ("Seller", "1 hour ago", "baby clothes for sale", mock_body_el, [], "555"),
    ]
    mock_click_into.return_value = (
        "https://m.facebook.com/groups/test/permalink/555",
        "555",
    )

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", "https://m.facebook.com/groups/test", "2026-06-20T00:00:00Z"),
    )
    group_id = cur.lastrowid
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("baby clothes", "2026-06-20T00:00:00Z"),
    )
    conn.commit()

    mock_driver = MagicMock()
    with patch("scraper.scraper.capture_element_screenshot_base64", return_value=None):
        scrape_once(
            mock_driver,
            conn,
            group_id,
            "Test Group",
            "https://m.facebook.com/groups/test",
        )

    mock_click_into.assert_not_called()
    mock_send_alert.assert_called_once()
    cur.execute("SELECT COUNT(*), MAX(link_source) FROM posts")
    count, link_source = cur.fetchone()
    assert count == 1
    assert link_source == "constructed_from_post_id"
    conn.close()


def test_expired_seen_signatures_eligible_for_recheck(tmp_path):
    import datetime as dt
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "expired_seen.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"
    old_seen_at = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=72)).isoformat()
    recent_seen_at = dt.datetime.now(dt.UTC).isoformat()

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at)
        VALUES (?, ?, ?, ?)
        """,
        ("old|sig", "old123", group_url, old_seen_at),
    )
    cur.execute(
        """
        INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at)
        VALUES (?, ?, ?, ?)
        """,
        ("recent|sig", "recent456", group_url, recent_seen_at),
    )
    conn.commit()

    active_sigs = scr.load_existing_signatures(conn, group_url)
    expired_sigs = scr.load_expired_seen_signatures(conn, group_url)
    active_ids = scr.load_existing_fb_post_ids(conn, group_url)

    assert "recent|sig" in active_sigs
    assert "old|sig" not in active_sigs
    assert "old|sig" in expired_sigs
    assert "recent456" in active_ids
    assert "old123" not in active_ids
    conn.close()


def test_unmatched_recheck_zero_disables_seen_suppression(tmp_path):
    import datetime as dt
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "seen_zero.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"
    now = dt.datetime.now(dt.UTC).isoformat()
    fp = "rules-a"
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at, rules_fingerprint)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("seller|free table", "post-1", group_url, now, fp),
    )
    conn.commit()

    assert "seller|free table" not in scr.load_existing_signatures(
        conn, group_url, unmatched_recheck_hours=0, rules_fingerprint=fp
    )
    assert "post-1" not in scr.load_existing_fb_post_ids(
        conn, group_url, unmatched_recheck_hours=0, rules_fingerprint=fp
    )
    conn.close()


def test_seen_posts_are_rule_fingerprint_sensitive(tmp_path):
    import datetime as dt
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "seen_rules.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"
    now = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at, rules_fingerprint)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("seller|free table", "post-1", group_url, now, "old-rules"),
    )
    conn.commit()

    assert "seller|free table" not in scr.load_existing_signatures(
        conn, group_url, unmatched_recheck_hours=48, rules_fingerprint="new-rules"
    )
    assert "post-1" not in scr.load_existing_fb_post_ids(
        conn, group_url, unmatched_recheck_hours=48, rules_fingerprint="new-rules"
    )
    assert "seller|free table" in scr.load_existing_signatures(
        conn, group_url, unmatched_recheck_hours=48, rules_fingerprint="old-rules"
    )
    assert "post-1" in scr.load_existing_fb_post_ids(
        conn, group_url, unmatched_recheck_hours=48, rules_fingerprint="old-rules"
    )
    conn.close()


def test_matched_posts_still_dedupe_when_unmatched_recheck_zero(tmp_path):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "matched_zero.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, fb_post_id, signature, group_url,
            matched_keyword, alert_sent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free table",
            "https://www.facebook.com/groups/test/permalink/1/",
            "post-1",
            "post-1|seller|free table",
            group_url,
            "table",
            1,
        ),
    )
    conn.commit()

    assert "post-1" in scr.load_existing_fb_post_ids(conn, group_url, unmatched_recheck_hours=0)
    assert "seller|free table" in scr.load_existing_signatures(conn, group_url, unmatched_recheck_hours=0)
    conn.close()


def test_vision_cache_rules_invalidate_no_match(tmp_path):
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "vision_rules.db")
    conn = scr.init_db()
    img_url = "http://cdn.example.com/table.jpg"
    url_hash = scr.hash_image_url(img_url)

    scr.upsert_vision_image_cache(conn, url_hash, img_url, None, None, None, rules_fingerprint="old")

    assert scr.get_vision_image_cache(conn, url_hash, rules_fingerprint="new") is None
    assert not scr.all_images_cached_with_no_match(conn, [img_url], rules_fingerprint="new")
    assert scr.all_images_cached_with_no_match(conn, [img_url], rules_fingerprint="old")
    conn.close()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.click_into_post")
@patch("scraper.scraper.dump_dom_via_js")
@patch("scraper.notifications.send_alert")
@patch("scraper.scraper.capture_element_screenshot_base64")
def test_recheck_after_ttl_matches_new_keyword(
    mock_capture,
    mock_send_alert,
    mock_dump_dom,
    mock_click_into,
    mock_extract_post,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
    tmp_path,
):
    import datetime as dt
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "recheck_ttl.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", group_url, "2026-06-20T00:00:00Z"),
    )
    group_id = cur.lastrowid
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("treadmill", "2026-06-20T00:00:00Z"),
    )
    old_seen_at = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=72)).isoformat()
    cur.execute(
        """
        INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at)
        VALUES (?, ?, ?, ?)
        """,
        ("seller|free treadmill", "777", group_url, old_seen_at),
    )
    conn.commit()

    mock_check_session.return_value = (True, "OK")
    mock_container = MagicMock()
    mock_collect_containers.side_effect = [[mock_container], []]
    mock_body_el = MagicMock()
    mock_extract_post.return_value = (
        "Seller",
        "1 hour ago",
        "Free treadmill pickup today",
        mock_body_el,
        [],
        "777",
    )
    mock_click_into.return_value = (
        "https://m.facebook.com/groups/test/permalink/777",
        "777",
    )
    mock_capture.return_value = None

    mock_driver = MagicMock()
    scrape_once(mock_driver, conn, group_id, "Test Group", group_url)

    mock_click_into.assert_not_called()
    mock_send_alert.assert_called_once()
    cur.execute("SELECT COUNT(*), MAX(link_source) FROM posts")
    count, link_source = cur.fetchone()
    assert count == 1
    assert link_source == "constructed_from_post_id"
    conn.close()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.click_into_post")
@patch("scraper.scraper.dump_dom_via_js")
@patch("scraper.notifications.send_alert")
@patch("scraper.scraper.analyze_post_images_with_vision")
def test_vision_on_text_miss_disabled_skips_vision(
    mock_analyze_vision,
    mock_send_alert,
    mock_dump_dom,
    mock_click_into,
    mock_extract_post,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
    tmp_path,
    monkeypatch,
):
    from scraper import scraper as scr

    monkeypatch.setattr(get_settings(), "VISION_ON_TEXT_MISS", False)
    get_settings().DB_PATH = str(tmp_path / "vision_disabled.db")
    conn = scr.init_db()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('vision_on_text_miss', '0')")
    conn.commit()
    group_url = "https://m.facebook.com/groups/test"

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", group_url, "2026-06-20T00:00:00Z"),
    )
    group_id = cur.lastrowid
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("treadmill", "2026-06-20T00:00:00Z"),
    )
    conn.commit()

    mock_check_session.return_value = (True, "OK")
    mock_container = MagicMock()
    mock_collect_containers.side_effect = [[mock_container], []]
    mock_body_el = MagicMock()
    mock_extract_post.return_value = (
        "Seller",
        "1 hour ago",
        "Nice chair for free",
        mock_body_el,
        ["http://cdn.example.com/chair.jpg"],
        "888",
    )

    mock_driver = MagicMock()
    scrape_once(mock_driver, conn, group_id, "Test Group", group_url)

    mock_analyze_vision.assert_not_called()
    mock_click_into.assert_not_called()
    mock_send_alert.assert_not_called()
    cur.execute("SELECT COUNT(*) FROM seen_posts")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.click_into_post")
@patch("scraper.scraper.dump_dom_via_js")
@patch("scraper.notifications.send_alert")
@patch("scraper.scraper.analyze_post_images_with_vision")
def test_funnel_still_skips_vision_when_cache_has_no_match(
    mock_analyze_vision,
    mock_send_alert,
    mock_dump_dom,
    mock_click_into,
    mock_extract_post,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
    tmp_path,
):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "vision_cache_skip.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", group_url, "2026-06-20T00:00:00Z"),
    )
    group_id = cur.lastrowid
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("treadmill", "2026-06-20T00:00:00Z"),
    )
    conn.commit()

    from scraper.matching_rules import matching_rules_fingerprint

    img_url = "http://cdn.example.com/chair.jpg"
    url_hash = scr.hash_image_url(img_url)
    rules_fingerprint = matching_rules_fingerprint(["treadmill"], [], [], vision_on_text_miss=True)
    scr.upsert_vision_image_cache(conn, url_hash, img_url, None, None, None, rules_fingerprint=rules_fingerprint)

    mock_check_session.return_value = (True, "OK")
    mock_container = MagicMock()
    mock_collect_containers.side_effect = [[mock_container], []]
    mock_body_el = MagicMock()
    mock_extract_post.return_value = (
        "Seller",
        "1 hour ago",
        "Nice chair for free",
        mock_body_el,
        [img_url],
        "999",
    )

    mock_driver = MagicMock()
    scrape_once(mock_driver, conn, group_id, "Test Group", group_url)

    mock_analyze_vision.assert_not_called()
    mock_click_into.assert_not_called()
    cur.execute("SELECT COUNT(*) FROM seen_posts")
    assert cur.fetchone()[0] == 1
    conn.close()


def test_expand_signature_aliases():
    from scraper.scraper import expand_signature_aliases

    assert expand_signature_aliases("123|seller|free treadmill") == {
        "123|seller|free treadmill",
        "seller|free treadmill",
    }
    assert expand_signature_aliases("seller|free treadmill") == {"seller|free treadmill"}
    assert expand_signature_aliases("bob|image_only|abc123") == {"bob|image_only|abc123"}


def test_load_existing_signatures_includes_author_body_alias(tmp_path):
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "sig_alias.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, signature, group_url, matched_keyword, alert_sent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-06-20T00:00:00Z",
            "Seller",
            "Free treadmill pickup today",
            "https://www.facebook.com/groups/test/permalink/123/",
            "123|seller|free treadmill pickup today",
            group_url,
            "treadmill",
            1,
        ),
    )
    conn.commit()

    sigs = scr.load_existing_signatures(conn, group_url)
    assert "123|seller|free treadmill pickup today" in sigs
    assert "seller|free treadmill pickup today" in sigs
    conn.close()


def test_expired_seen_excludes_already_matched_posts(tmp_path):
    import datetime as dt
    from scraper import scraper as scr

    get_settings().DB_PATH = str(tmp_path / "expired_matched.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"
    old_seen_at = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=72)).isoformat()

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at)
        VALUES (?, ?, ?, ?)
        """,
        ("seller|free treadmill", "777", group_url, old_seen_at),
    )
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, signature, group_url, matched_keyword, alert_sent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-06-20T00:00:00Z",
            "Seller",
            "Free treadmill",
            "https://www.facebook.com/groups/test/permalink/777/",
            "777|seller|free treadmill",
            group_url,
            "treadmill",
            1,
        ),
    )
    conn.commit()

    expired = scr.load_expired_seen_signatures(conn, group_url)
    assert "seller|free treadmill" not in expired
    conn.close()


@patch("scraper.notifications.send_alert")
def test_save_posts_no_duplicate_alert_for_signature_alias(mock_send_alert, tmp_path):
    from scraper.scraper import save_posts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dup_alert.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, signature, group_url, fb_post_id,
            matched_keyword, alert_sent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-06-20T00:00:00Z",
            "Seller",
            "Free treadmill pickup today",
            "https://www.facebook.com/groups/test/permalink/123/",
            "123|seller|free treadmill pickup today",
            group_url,
            "123",
            "treadmill",
            1,
        ),
    )
    conn.commit()

    duplicate_post = ScrapedMatch(
        signature="share456|seller|free treadmill pickup today",
        fb_post_id="share456",
        url="https://www.facebook.com/share/p/share456/",
        fb_post_time="1 hour ago",
        author="Seller",
        body="Free treadmill pickup today",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="treadmill",
        match_rationale='Keyword match in post text: "treadmill"',
    )

    inserted = save_posts(conn, [duplicate_post], ["treadmill"], "Test Group")

    assert inserted == 0
    mock_send_alert.assert_not_called()
    cur.execute("SELECT COUNT(*) FROM posts")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.notifications.send_alert")
def test_save_posts_records_seen_post_on_match(mock_send_alert, tmp_path):
    from scraper.scraper import save_posts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "seen_on_match.db")
    conn = scr.init_db()
    group_url = "https://m.facebook.com/groups/test"

    post = ScrapedMatch(
        signature="123|seller|free treadmill",
        fb_post_id="123",
        url="https://www.facebook.com/groups/test/permalink/123/",
        fb_post_time="1 hour ago",
        author="Seller",
        body="Free treadmill",
        image_urls=[],
        group_url=group_url,
        screenshot_b64=None,
        matched_keyword="treadmill",
        match_rationale='Keyword match in post text: "treadmill"',
    )

    inserted = save_posts(conn, [post], ["treadmill"], "Test Group")

    assert inserted == 1
    mock_send_alert.assert_called_once()
    cur = conn.cursor()
    cur.execute("SELECT signature FROM seen_posts WHERE group_url = ?", (group_url,))
    assert cur.fetchone()[0] == "123|seller|free treadmill"
    cur.execute("SELECT alert_sent FROM posts")
    assert cur.fetchone()[0] == 1
    conn.close()


def test_extract_post_id_group_posts_url():
    from scraper.facebook_parser import extract_post_id

    assert extract_post_id("https://www.facebook.com/groups/12345/posts/67890/?ref=share") == "67890"
    assert extract_post_id("https://www.facebook.com/groups/12345/permalink/67890/") == "67890"


def test_extract_post_id_story_fbid():
    from scraper.facebook_parser import extract_post_id

    assert extract_post_id("https://m.facebook.com/story.php?story_fbid=556677&id=8899") == "556677"
    assert extract_post_id("https://m.facebook.com/story.php?multi_permalinks=112233&id=8899") == "112233"


def test_extract_post_id_fbid():
    from scraper.facebook_parser import extract_post_id

    assert extract_post_id("https://www.facebook.com/photo.php?fbid=999888") == "999888"
    assert extract_post_id("https://www.facebook.com/watch/?v=777666") == "777666"
    assert extract_post_id("https://www.facebook.com/groups/123/posts/abc_def123/") == "abc_def123"


def test_extract_post_from_html_snapshot_basic_post():
    from scraper.facebook_parser import _extract_post_from_html_snapshot

    html = """
    <div role="article">
        <h2><strong>John Doe</strong></h2>
        <abbr title="Monday, June 29, 2026 at 10:00 AM">10h ago</abbr>
        <div data-ad-preview="message">Looking for a free bike frame to build up. Any condition is fine.</div>
        <a href="/groups/123/posts/77777/">permalink</a>
    </div>
    """
    author, fb_post_time, body, image_urls, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
    assert author == "John Doe"
    assert fb_post_time == "Monday, June 29, 2026 at 10:00 AM"
    assert "free bike frame" in body
    assert len(image_urls) == 0
    assert fb_post_id == "77777"
    # candidate_url should be set for /posts/ anchors
    assert candidate_url is not None and "77777" in candidate_url


def test_extract_post_from_html_snapshot_image_only():
    from scraper.facebook_parser import _extract_post_from_html_snapshot

    html = """
    <div role="article">
        <h3><strong>Jane Smith</strong></h3>
        <span class="f5">5h ago</span>
        <img src="https://cdn.facebook.com/images/nice_pic.jpg" width="600" height="400">
        <a href="/groups/123/permalink/88888/">permalink</a>
    </div>
    """
    author, fb_post_time, body, image_urls, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
    assert author == "Jane Smith"
    assert "5h ago" in fb_post_time
    assert body == ""
    assert image_urls == ["https://cdn.facebook.com/images/nice_pic.jpg"]
    assert fb_post_id == "88888"
    # candidate_url should be set for /permalink/ anchors
    assert candidate_url is not None and "88888" in candidate_url


def test_collect_post_containers_uses_fallback_when_primary_empty():
    from unittest.mock import MagicMock
    from scraper.facebook_parser import collect_post_containers

    mock_driver = MagicMock()

    mock_el = MagicMock()
    mock_el.id = "elem123"

    def side_effect(by, query):
        if by == "xpath":
            return []
        if by == "css selector" and query == "div[role='article']":
            return [mock_el]
        return []

    mock_driver.find_elements.side_effect = side_effect

    containers = collect_post_containers(mock_driver)
    assert len(containers) == 1
    assert containers[0] == mock_el


def test_adaptive_scroll_stops_after_no_growth():
    from unittest.mock import MagicMock
    from scraper.browser import scroll_feed_adaptive

    mock_driver = MagicMock()
    mock_driver.execute_script.return_value = 800

    mock_collector = MagicMock(return_value=[MagicMock(), MagicMock()])

    res = scroll_feed_adaptive(
        mock_driver, target_candidates=10, max_scrolls=5, base_delay=0.1, no_growth_limit=2, collector=mock_collector
    )

    assert res["scrolls"] == 2
    assert res["stopped_reason"] == "no_growth"


def test_get_permalink_copy_link_uses_passed_card_not_author_lookup():
    from unittest.mock import MagicMock
    from scraper.facebook_parser import get_permalink_via_copy_link

    mock_driver = MagicMock()
    mock_card = MagicMock()
    mock_more_btn = MagicMock()
    mock_card.find_element.return_value = mock_more_btn

    mock_copy_btn = MagicMock()
    mock_copy_btn.text = "Copy link"

    mock_driver.find_elements.return_value = [mock_copy_btn]

    def _exec(script, *args):
        if "return !!window.__copy_link_interceptor" in script:
            return True
        if "return window.__last_copied_text" in script:
            return "https://www.facebook.com/groups/123/posts/456"
        return None

    mock_driver.execute_script.side_effect = _exec

    canonical, fb_post_id = get_permalink_via_copy_link(mock_driver, mock_card, timeout=2)

    assert canonical == "https://www.facebook.com/groups/123/posts/456"
    assert fb_post_id == "456"

    mock_card.find_element.assert_called_once()
    mock_driver.find_element.assert_not_called()


def test_post_processing_logs_operations(tmp_path):
    from scraper.db import init_db, insert_post_processing_log, prune_old_posts
    import datetime as dt
    from unittest.mock import patch

    db_file = tmp_path / "posts.db"
    with patch("scraper.db.get_db_path", return_value=str(db_file)):
        conn = init_db()

    # Insert a log
    insert_post_processing_log(
        conn,
        run_id="test_run_1",
        group_url="https://m.facebook.com/groups/test",
        author="John Doe",
        post_time="2h ago",
        body="Baby crib for sale",
        image_urls=["http://example.com/img.jpg"],
        fb_post_id="12345",
        signature="sig1",
        matched=True,
        matched_keyword="baby",
        skip_reason=None,
        process_log="Step 1: check keywords\nStep 2: matched!",
    )

    cur = conn.cursor()
    cur.execute("SELECT * FROM post_processing_logs")
    rows = cur.fetchall()
    assert len(rows) == 1
    row = dict(zip([col[0] for col in cur.description], rows[0]))
    assert row["run_id"] == "test_run_1"
    assert row["matched"] == 1
    assert row["matched_keyword"] == "baby"
    assert row["process_log"] == "Step 1: check keywords\nStep 2: matched!"

    # Test pruning
    # Insert a log from 8 days ago
    eight_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=8)).isoformat()
    cur.execute(
        """
        INSERT INTO post_processing_logs (
            run_id, scraped_at, group_url, author, post_time, body, image_urls,
            fb_post_id, signature, matched, matched_keyword, skip_reason, process_log
        ) VALUES ('old_run', ?, 'url', 'auth', 'time', 'body', '[]', 'id', 'sig', 0, NULL, 'reason', 'steps')
        """,
        (eight_days_ago,),
    )
    conn.commit()

    cur.execute("SELECT COUNT(*) FROM post_processing_logs")
    assert cur.fetchone()[0] == 2

    # Prune
    prune_old_posts(conn)

    # Old log should be deleted, new log should remain
    cur.execute("SELECT run_id FROM post_processing_logs")
    remaining_runs = [r[0] for r in cur.fetchall()]
    assert len(remaining_runs) == 1
    assert "test_run_1" in remaining_runs
    assert "old_run" not in remaining_runs


def test_pushover_message_success():
    from scraper.pushover import send_pushover_message
    from unittest.mock import patch, MagicMock

    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_post.return_value = mock_resp

        success, msg = send_pushover_message(
            "userkey123", "appkey123", "Test Message", "Test Title", "http://post.url", "dGVzdA=="
        )
        assert success is True
        assert msg == "Success"
        mock_post.assert_called_once()
        kwargs = mock_post.call_args[1]
        assert kwargs["data"]["user"] == "userkey123"
        assert kwargs["data"]["token"] == "appkey123"
        assert "attachment" in kwargs["files"]


def test_notifications_routing(tmp_path):
    from scraper.db import init_db, set_setting
    from scraper.notifications import send_alert
    from unittest.mock import patch

    db_file = tmp_path / "posts.db"
    with patch("scraper.db.get_db_path", return_value=str(db_file)):
        conn = init_db()

    # None provider
    set_setting(conn, "notification_provider", "none")
    with patch("scraper.pushover.send_pushover_message") as mock_push, patch("smtplib.SMTP") as mock_smtp:
        send_alert(conn, "test_alert", "hello world")
        mock_push.assert_not_called()
        mock_smtp.assert_not_called()

    # Pushover provider
    set_setting(conn, "notification_provider", "pushover")
    set_setting(conn, "pushover_user_key", "usr123")
    set_setting(conn, "pushover_app_key", "app123")
    with patch("scraper.pushover.send_pushover_message", return_value=(True, "Success")) as mock_push:
        send_alert(conn, "test_alert", "hello world", author="John", keyword="free")
        mock_push.assert_called_once()
        assert mock_push.call_args[1]["user_key"] == "usr123"
        assert mock_push.call_args[1]["app_key"] == "app123"


@patch("scraper.jobs.dispatch_pending_alerts")
def test_save_posts_calls_dispatch_after_insert(mock_dispatch, tmp_path):
    from scraper.scraper import save_posts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "outbox_order.db")
    conn = scr.init_db()

    post = ScrapedMatch(
        signature="123|seller|free treadmill",
        fb_post_id="123",
        url="https://www.facebook.com/groups/test/permalink/123/",
        fb_post_time="1 hour ago",
        author="Seller",
        body="Free treadmill",
        image_urls=[],
        group_url="https://m.facebook.com/groups/test",
        screenshot_b64=None,
        matched_keyword="treadmill",
        match_rationale='Keyword match in post text: "treadmill"',
    )

    save_posts(conn, [post], ["treadmill"], "Test Group")

    mock_dispatch.assert_called_once_with(conn)
    cur = conn.cursor()
    cur.execute("SELECT alert_sent FROM posts WHERE matched_keyword IS NOT NULL")
    assert cur.fetchone()[0] == 0
    conn.close()


@patch("scraper.jobs.dispatch_pending_alerts")
def test_save_posts_persists_text_match_without_permalink(mock_dispatch, tmp_path):
    from scraper.scraper import save_posts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "no_permalink_save.db")
    conn = scr.init_db()

    post = ScrapedMatch(
        signature="seller|free table",
        fb_post_id="post-1",
        url=None,
        fb_post_time="1 hour ago",
        author="Seller",
        body="Free table",
        image_urls=["https://cdn.example.com/table.jpg"],
        group_url="https://m.facebook.com/groups/test",
        screenshot_b64=None,
        matched_keyword="table",
        match_rationale='Keyword match in post text: "table"',
    )

    save_posts(conn, [post], ["table"], "Test Group")

    mock_dispatch.assert_called_once_with(conn)
    cur = conn.cursor()
    cur.execute("SELECT url, matched_keyword, alert_sent, group_url, fb_post_id FROM posts")
    row = cur.fetchone()
    assert row[0] is None
    assert row[1] == "table"
    assert row[2] == 0
    assert row[3] == "https://m.facebook.com/groups/test"
    assert row[4] == "post-1"
    conn.close()


@patch("scraper.pushover.send_pushover_message", return_value=(True, "Success"))
def test_dispatch_pending_alert_without_permalink_uses_group_link(mock_push, tmp_path):
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_no_permalink.db")
    conn = scr.init_db()
    scr.set_setting(conn, "notification_provider", "pushover")
    scr.set_setting(conn, "pushover_user_key", "usr123")
    scr.set_setting(conn, "pushover_app_key", "app123")
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO groups (name, url, created_at)
        VALUES (?, ?, ?)
        """,
        ("Test Group", "https://m.facebook.com/groups/test", "2026-07-04T00:00:00Z"),
    )
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            None,
        ),
    )
    conn.commit()

    count = dispatch_pending_alerts(conn)

    assert count == 1
    assert mock_push.call_args.kwargs["url"] == "https://m.facebook.com/groups/test"
    assert mock_push.call_args.kwargs["url_title"] == "Open Facebook Group"
    assert "exact post link unavailable" in mock_push.call_args.kwargs["message"]
    assert "https://m.facebook.com/groups/test" in mock_push.call_args.kwargs["message"]
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.pushover.send_pushover_message", return_value=(True, "Success"))
def test_dispatch_pending_alert_with_permalink_uses_exact_post_url(mock_push, tmp_path):
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_permalink.db")
    conn = scr.init_db()
    scr.set_setting(conn, "notification_provider", "pushover")
    scr.set_setting(conn, "pushover_user_key", "usr123")
    scr.set_setting(conn, "pushover_app_key", "app123")
    post_url = "https://www.facebook.com/groups/test/permalink/1/"
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO groups (name, url, created_at)
        VALUES (?, ?, ?)
        """,
        ("Test Group", "https://m.facebook.com/groups/test", "2026-07-04T00:00:00Z"),
    )
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free table",
            post_url,
            "[]",
            "post-1",
            "1 hour ago",
            "post-1|seller|free table",
            "https://m.facebook.com/groups/test",
            "table",
            0,
            None,
        ),
    )
    conn.commit()

    count = dispatch_pending_alerts(conn)

    assert count == 1
    assert mock_push.call_args.kwargs["url"] == post_url
    assert mock_push.call_args.kwargs["url_title"] == "View Facebook Post"
    assert post_url in mock_push.call_args.kwargs["message"]
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.notifications.send_alert")
def test_dispatch_pending_alerts_only_sends_unsent(mock_send_alert, tmp_path):
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_unsent.db")
    conn = scr.init_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free chair",
            "https://www.facebook.com/groups/test/permalink/1/",
            "[]",
            "1",
            "1 hour ago",
            "1|seller|free chair",
            "https://m.facebook.com/groups/test",
            "chair",
            0,
            None,
        ),
    )
    conn.commit()

    count = dispatch_pending_alerts(conn)
    assert count == 1
    mock_send_alert.assert_called_once()
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.notifications.send_alert")
def test_dispatch_pending_alerts_skips_already_sent(mock_send_alert, tmp_path):
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_sent.db")
    conn = scr.init_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free chair",
            "https://www.facebook.com/groups/test/permalink/1/",
            "[]",
            "1",
            "1 hour ago",
            "1|seller|free chair",
            "https://m.facebook.com/groups/test",
            "chair",
            1,
            None,
        ),
    )
    conn.commit()

    count = dispatch_pending_alerts(conn)
    assert count == 0
    mock_send_alert.assert_not_called()
    conn.close()


def _seed_pending_matched_post(conn):
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free chair",
            "https://www.facebook.com/groups/test/permalink/1/",
            "[]",
            "1",
            "1 hour ago",
            "1|seller|free chair",
            "https://m.facebook.com/groups/test",
            "chair",
            0,
            None,
        ),
    )
    conn.commit()


def test_dispatch_pending_alerts_does_not_mark_sent_when_provider_none(tmp_path):
    """A real (unmocked) send_alert() with provider='none' must not flip alert_sent."""
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_provider_none.db")
    conn = scr.init_db()
    scr.set_setting(conn, "notification_provider", "none")
    _seed_pending_matched_post(conn)

    count = dispatch_pending_alerts(conn)
    assert count == 0

    cur = conn.cursor()
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 0
    conn.close()


def test_dispatch_pending_alerts_does_not_mark_sent_when_pushover_misconfigured(tmp_path):
    """Provider set to pushover but missing credentials must not mark alert_sent."""
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_pushover_misconfigured.db")
    conn = scr.init_db()
    scr.set_setting(conn, "notification_provider", "pushover")
    scr.set_setting(conn, "pushover_user_key", "")
    scr.set_setting(conn, "pushover_app_key", "")
    _seed_pending_matched_post(conn)

    count = dispatch_pending_alerts(conn)
    assert count == 0

    cur = conn.cursor()
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 0
    conn.close()


@patch("scraper.pushover.send_pushover_message", return_value=(False, "Invalid token"))
def test_dispatch_pending_alerts_does_not_mark_sent_when_pushover_fails(mock_push, tmp_path):
    """A configured but failing Pushover dispatch must not mark alert_sent."""
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_pushover_fails.db")
    conn = scr.init_db()
    scr.set_setting(conn, "notification_provider", "pushover")
    scr.set_setting(conn, "pushover_user_key", "usr123")
    scr.set_setting(conn, "pushover_app_key", "app123")
    _seed_pending_matched_post(conn)

    count = dispatch_pending_alerts(conn)
    assert count == 0
    mock_push.assert_called_once()

    cur = conn.cursor()
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 0
    conn.close()


@patch("scraper.pushover.send_pushover_message", return_value=(True, "Success"))
def test_dispatch_pending_alerts_marks_sent_when_pushover_succeeds(mock_push, tmp_path):
    """Sanity check: a real successful send does still mark alert_sent=1."""
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "dispatch_pushover_succeeds.db")
    conn = scr.init_db()
    scr.set_setting(conn, "notification_provider", "pushover")
    scr.set_setting(conn, "pushover_user_key", "usr123")
    scr.set_setting(conn, "pushover_app_key", "app123")
    _seed_pending_matched_post(conn)

    count = dispatch_pending_alerts(conn)
    assert count == 1

    cur = conn.cursor()
    cur.execute("SELECT alert_sent FROM posts WHERE id = 1")
    assert cur.fetchone()[0] == 1
    conn.close()


@patch("scraper.notifications.send_alert")
def test_crash_recovery_replays_pending_alert(mock_send_alert, tmp_path):
    from scraper.notifications import dispatch_pending_alerts
    import scraper.scraper as scr

    get_settings().DB_PATH = str(tmp_path / "crash_recovery.db")
    conn = scr.init_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-07-04T00:00:00Z",
            "Seller",
            "Free desk",
            "https://www.facebook.com/groups/test/permalink/2/",
            "[]",
            "2",
            "2 hours ago",
            "2|seller|free desk",
            "https://m.facebook.com/groups/test",
            "desk",
            0,
            None,
        ),
    )
    conn.commit()

    dispatch_pending_alerts(conn)
    mock_send_alert.assert_called_once()
    mock_send_alert.reset_mock()
    dispatch_pending_alerts(conn)
    mock_send_alert.assert_not_called()
    conn.close()


def test_get_activity_timeseries_buckets_new_posts_and_hits():
    import sqlite3
    import tempfile
    import os
    import datetime as dt
    from scraper.db import init_db, get_activity_timeseries

    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with (
            patch("scraper.db.get_db_path", return_value=db_path),
            patch("scraper.db.get_target_urls", return_value=[]),
            patch("scraper.db.get_keywords", return_value=[]),
        ):
            init_db()
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()

        group_url = "https://m.facebook.com/groups/test-activity"
        now = dt.datetime.now(dt.UTC).replace(minute=0, second=0, microsecond=0)
        cur.execute(
            "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
            ("Activity Group", group_url, now.isoformat()),
        )
        cur.execute(
            """
            INSERT INTO posts (
                created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
                signature, group_url, matched_keyword, alert_sent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now.isoformat(),
                "Alice",
                "Free desk",
                "https://www.facebook.com/groups/test/permalink/1/",
                "[]",
                "1",
                "1 hour ago",
                "1|alice|free desk",
                group_url,
                "desk",
                0,
            ),
        )
        cur.execute(
            """
            INSERT INTO seen_posts (signature, fb_post_id, group_url, seen_at)
            VALUES (?, ?, ?, ?)
            """,
            ("2|bob|chair", "2", group_url, now.isoformat()),
        )
        conn.commit()

        series = get_activity_timeseries(conn, days=7)
        conn.close()

        assert len(series) == 1
        group = series[0]
        assert group["group_name"] == "Activity Group"
        assert group["group_url"] == group_url
        assert len(group["buckets"]) == 7 * 24
        assert sum(group["new_counts"]) == 2
        assert sum(group["hit_counts"]) == 1
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)
