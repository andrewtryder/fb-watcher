import base64
import os
import sqlite3
import tempfile
import pytest
from unittest.mock import MagicMock, patch
from scraper.config import override_settings
from scraper.scraper import scrape_once, init_db

MOCK_SCREENSHOT_BASE64 = base64.b64encode(b"fake png bytes").decode()

@pytest.fixture
def temp_db():
    TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_path = TEMP_DB.name
    TEMP_DB.close()
    
    # Initialize schema
    with override_settings(DB_PATH=db_path, TARGET_URLS=[], TARGET_URL=None):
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
@patch("scraper.notifications.send_alert")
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
        [mock_container_1, mock_container_2],
        [],
    ]
    
    # 3. Setup mock post extraction (5-tuple)
    mock_body_el = MagicMock()
    mock_extract_post.side_effect = [
        ("Alice", "1 hour ago", "Looking for some shoes", mock_body_el, [], "111"),
        ("Bob", "2 hours ago", "Selling baby clothes in great condition", mock_body_el, [], "222")
    ]
    
    # 4. Setup mock screenshot capture
    mock_capture_screenshot.return_value = MOCK_SCREENSHOT_BASE64
    
    # 5. Setup mock click_into_post (url, fb_post_id) — only Bob triggers Copy link
    mock_click_into.return_value = (
        "https://m.facebook.com/groups/test/permalink/222",
        "222",
    )
    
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
    with override_settings(DB_PATH=db_path):
        scrape_once(mock_driver, conn, group_id, "Test Group", "https://m.facebook.com/groups/test")
    
    # Verify processing calls
    assert mock_ensure_feed.called
    assert mock_check_session.called
    
    # Verify matched keyword alerted (only Bob matches; Alice is seen-only)
    mock_send_alert.assert_called_once()
    alert_args = mock_send_alert.call_args[0]
    assert "baby clothes" in alert_args[2]
    assert mock_send_alert.call_args[1]["subject_prefix"] == "Test Group"
    assert mock_send_alert.call_args[1]["screenshot_base64"] == MOCK_SCREENSHOT_BASE64
    assert mock_send_alert.call_args[1]["match_rationale"] == 'Keyword match in post text: "baby clothes"'

    mock_click_into.assert_not_called()

    cur.execute("SELECT author, body, matched_keyword, alert_sent, screenshot_path, link_source FROM posts ORDER BY id")
    rows = cur.fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "Bob"
    assert rows[0][2] == "baby clothes"
    assert rows[0][3] == 1
    assert rows[0][5] == "constructed_from_post_id"
    # Screenshots are written to disk (see scraper/blob_store.py) rather than
    # stored inline; just confirm a path was recorded and the file exists.
    assert rows[0][4]
    assert os.path.exists(rows[0][4])

    cur.execute("SELECT signature FROM seen_posts")
    seen = [row[0].lower() for row in cur.fetchall()]
    assert any("alice" in sig for sig in seen)
    assert any("bob" in sig for sig in seen)


@patch("scraper.scrape_phases.scr.install_copy_link_hook")
@patch("scraper.scrape_phases.scr.collect_post_containers")
@patch("scraper.scrape_phases.scr.make_container_identity")
@patch("scraper.scrape_phases.scr.expand_post_text")
@patch("scraper.scrape_phases.scr.extract_post_from_container")
def test_run_match_funnel_does_not_reuse_stale_locals_after_candidate_exception(
    mock_extract,
    mock_expand,
    mock_identity,
    mock_collect_containers,
    _mock_install_hook,
    temp_db,
):
    """Regression test: a candidate that raises before reassigning author/body/etc.
    must not have its decision log row filled in with the *previous* candidate's
    values, since Python `for` loops share locals across iterations.
    """
    from scraper.scrape_phases import build_scrape_context, run_match_funnel, FunnelState
    from scraper.db import insert_post_processing_log  # noqa: F401  (ensures table exists via init_db)

    conn, db_path = temp_db
    group_url = "https://m.facebook.com/groups/test"

    ctx = build_scrape_context(conn, group_id=1, group_name="Test Group", group_url=group_url)
    ctx.run_id = "run_stale_locals_test"
    state = FunnelState(
        existing_signatures=set(),
        existing_fb_post_ids=set(),
        expired_seen_signatures=set(),
        seen_signatures_this_cycle=set(),
        seen_fb_post_ids_this_cycle=set(),
        db_keywords=["chair"],
        exclude_keywords=[],
        required_keywords=[],
    )

    container_alice = MagicMock(name="container_alice")
    container_bob = MagicMock(name="container_bob")
    mock_collect_containers.side_effect = [[container_alice, container_bob], []]
    mock_identity.return_value = {}
    mock_expand.return_value = 0

    # Candidate #0 (Alice) extracts cleanly and has no keyword/image match, so
    # it falls through to the final "no match" branch and gets marked seen.
    # Candidate #1 (Bob) returns a malformed tuple: unpacking it raises a bare
    # ValueError *before* `author`/`body`/etc. are reassigned this iteration,
    # which is exactly the scenario that leaked candidate #0's locals in the
    # old implementation.
    mock_extract.side_effect = [
        ("Alice", "1 hour ago", "just saying hello, nothing for sale here", MagicMock(), [], None),
        ("Bob", "2 hours ago", "malformed"),  # 3-tuple: triggers ValueError on unpack
    ]

    driver = MagicMock()
    posts_to_save = run_match_funnel(driver, conn, ctx, state)

    assert posts_to_save == []

    cur = conn.cursor()
    cur.execute(
        "SELECT author, skip_reason, process_log FROM post_processing_logs WHERE run_id = ? ORDER BY id",
        (ctx.run_id,),
    )
    rows = cur.fetchall()

    # One row for Alice's normal "no match" skip, one for Bob's exception.
    assert len(rows) == 2
    alice_row, bob_row = rows
    assert alice_row[0] == "Alice"

    # The exception row must reflect Bob's candidate (author=None, since the
    # crash happened before extraction finished this iteration) rather than
    # incorrectly inheriting Alice's author from the previous iteration.
    assert bob_row[0] is None
    assert "Exception" in bob_row[1]
    assert "ERROR: Exception occurred" in bob_row[2]
