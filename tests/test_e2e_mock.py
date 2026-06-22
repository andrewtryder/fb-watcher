import os
import sqlite3
import tempfile
import pytest
from unittest.mock import MagicMock, patch
from scraper.scraper import scrape_once, init_db

@pytest.fixture
def temp_db():
    TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_path = TEMP_DB.name
    TEMP_DB.close()
    
    # Initialize schema
    with patch("scraper.scraper.DB_PATH", db_path), patch.dict("os.environ", {"TARGET_URLS": "", "TARGET_URL": ""}):
        init_db()
        conn = sqlite3.connect(db_path)
        
        # Clean up any seeded groups
        conn.execute("DELETE FROM keywords")
        conn.execute("DELETE FROM groups")
        conn.commit()
        
        yield conn, db_path
        conn.close()
        
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
        except OSError:
            pass

@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.capture_element_screenshot_base64")
@patch("scraper.scraper.click_into_post")
@patch("scraper.scraper.dump_dom_via_js")
@patch("scraper.scraper.send_alert")
def test_scrape_once_lifecycle(
    mock_send_alert,
    mock_dump_dom,
    mock_click_into,
    mock_capture_screenshot,
    mock_extract_post,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
    temp_db
):
    conn, db_path = temp_db
    
    # 1. Setup mock session check
    mock_check_session.return_value = (True, "OK")
    
    # 2. Setup mock container list (re-collected on each outer iteration)
    mock_container_1 = MagicMock()
    mock_container_2 = MagicMock()
    mock_collect_containers.side_effect = [
        [mock_container_1, mock_container_2], # first outer cycle
        [mock_container_2],                   # second outer cycle
        []                                    # third outer cycle (stops scrape loop)
    ]
    
    # 3. Setup mock post extraction (5-tuple)
    mock_body_el = MagicMock()
    mock_extract_post.side_effect = [
        ("Alice", "1 hour ago", "Looking for some shoes", mock_body_el, [], "111"),
        ("Bob", "2 hours ago", "Selling baby clothes in great condition", mock_body_el, [], "222")
    ]
    
    # 4. Setup mock screenshot capture
    mock_capture_screenshot.return_value = "mock_base64_data"
    
    # 5. Setup mock click_into_post (url, fb_post_id)
    mock_click_into.side_effect = [
        ("https://m.facebook.com/groups/test/permalink/111", "111"),
        ("https://m.facebook.com/groups/test/permalink/222", "222")
    ]
    
    # Add a group to the DB
    cur = conn.cursor()
    cur.execute("INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)", ("Test Group", "https://m.facebook.com/groups/test", "2026-06-20T00:00:00Z"))
    group_id = cur.lastrowid
    
    # Add a global keyword
    cur.execute("INSERT INTO keywords (word, created_at) VALUES (?, ?)", ("baby clothes", "2026-06-20T00:00:00Z"))
    conn.commit()
    
    # Mock driver
    mock_driver = MagicMock()
    
    # Execute scrape cycle
    with patch("scraper.scraper.DB_PATH", db_path):
        scrape_once(mock_driver, conn, group_id, "Test Group", "https://m.facebook.com/groups/test")
    
    # Verify processing calls
    assert mock_ensure_feed.called
    assert mock_check_session.called
    
    # Verify matched keyword alerted
    mock_send_alert.assert_called_once()
    alert_args = mock_send_alert.call_args[0]
    assert "baby clothes" in alert_args[2]
    assert mock_send_alert.call_args[1]["subject_prefix"] == "Test Group"
    assert mock_send_alert.call_args[1]["screenshot_base64"] == "mock_base64_data"
    assert mock_send_alert.call_args[1]["match_rationale"] == 'Keyword match in post text: "baby clothes"'
    
    # Verify post records were saved to db (including screenshot column)
    cur.execute("SELECT author, body, matched_keyword, alert_sent, screenshot FROM posts ORDER BY id")
    rows = cur.fetchall()
    assert len(rows) == 2
    
    # Row 1: shoes (no match)
    assert rows[0][0] == "Alice"
    assert rows[0][2] is None
    assert rows[0][3] == 0
    assert rows[0][4] is None
    
    # Row 2: baby clothes (match, alert sent, screenshot saved)
    assert rows[1][0] == "Bob"
    assert rows[1][2] == "baby clothes"
    assert rows[1][3] == 1
    assert rows[1][4] == "mock_base64_data"
