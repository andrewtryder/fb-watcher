# tests/test_robustness_upgrades.py
from unittest.mock import MagicMock, patch
from selenium.common.exceptions import StaleElementReferenceException

from scraper.facebook_parser import (
    clean_time,
    normalize_fb_ui_text,
    looks_like_timestamp_only,
    is_valid_post_body_candidate,
    make_container_identity,
    container_matches_identity,
    refresh_container_after_dom_change,
    _extract_post_from_html_snapshot,
)


def test_normalize_fb_ui_text():
    assert normalize_fb_ui_text("21m\u200b") == "21m"
    assert normalize_fb_ui_text("21m\u200e") == "21m"
    assert normalize_fb_ui_text("Jane Doe \u00b7 21m") == "jane doe 21m"
    assert normalize_fb_ui_text("Jane Doe \u2022 1h") == "jane doe 1h"
    assert normalize_fb_ui_text("   Hello   World   ") == "hello world"


def test_clean_time_removes_facebook_icon_glyphs():
    assert clean_time("\u200e\u200e6d\u200e\U000f0c8b\U000f166b") == "6d"
    assert clean_time("\u200e\u200e3h\u200e\U000f0c8b\U000f166b") == "3h"


def test_clean_time_preserves_useful_timestamp_formats():
    assert clean_time("5h ago") == "5h ago"
    assert clean_time("21 mins ago") == "21 mins ago"
    assert clean_time("Yesterday at 4:30 PM") == "Yesterday at 4:30 PM"
    assert clean_time("Monday, June 29, 2026 at 10:00 AM") == "Monday, June 29, 2026 at 10:00 AM"


def test_looks_like_timestamp_only():
    assert looks_like_timestamp_only("21m") is True
    assert looks_like_timestamp_only("1h") is True
    assert looks_like_timestamp_only("16h") is True
    assert looks_like_timestamp_only("1d") is True
    assert looks_like_timestamp_only("2w") is True
    assert looks_like_timestamp_only("Yesterday at 4:30 PM") is True
    assert looks_like_timestamp_only("Just now") is True
    assert looks_like_timestamp_only("21 mins ago") is True
    assert looks_like_timestamp_only("1 hour ago") is True
    assert looks_like_timestamp_only("Monday at 3:00 PM") is True
    assert looks_like_timestamp_only("Monday, June 29, 2026 at 10:00 AM") is True
    
    # Non-timestamp values should be False
    assert looks_like_timestamp_only("Free hardwood firewood") is False
    assert looks_like_timestamp_only("Pending pickup") is False
    assert looks_like_timestamp_only("Taken") is False


def test_is_valid_post_body_candidate():
    # Valid posts
    assert is_valid_post_body_candidate("Free hardwood firewood") is True
    assert is_valid_post_body_candidate("Pending pickup") is True
    assert is_valid_post_body_candidate("ISO cardboard boxes") is True
    assert is_valid_post_body_candidate("Curb alert") is True
    assert is_valid_post_body_candidate("Taken") is True
    
    # Rejections
    assert is_valid_post_body_candidate("21m", fb_post_time="21m") is False
    assert is_valid_post_body_candidate("John Doe", author="John Doe") is False
    assert is_valid_post_body_candidate("write a comment") is False
    assert is_valid_post_body_candidate("like") is False
    assert is_valid_post_body_candidate("comment") is False
    assert is_valid_post_body_candidate("see more") is False
    
    # Very short strings that aren't on whitelist
    assert is_valid_post_body_candidate("abc") is False


def test_snapshot_timestamp_only_with_images_becomes_image_only():
    html = """
    <div role="article">
        <h2><strong>Jane Smith</strong></h2>
        <span class="f5">21m</span>
        <div data-ad-preview="message">21m</div>
        <img src="https://cdn.facebook.com/photos/item.jpg" width="600" height="400">
    </div>
    """
    author, fb_post_time, body, image_urls, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
    assert author == "Jane Smith"
    # Body becomes empty string because 21m is a timestamp/invalid body
    assert body == ""
    assert image_urls == ["https://cdn.facebook.com/photos/item.jpg"]


def test_snapshot_timestamp_only_without_images_is_invalid():
    html = """
    <div role="article">
        <h2><strong>Jane Smith</strong></h2>
        <span class="f5">21m</span>
        <div data-ad-preview="message">21m</div>
    </div>
    """
    # Should return body as "" and image_urls as empty
    author, fb_post_time, body, image_urls, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
    assert body == ""
    assert len(image_urls) == 0


def test_make_container_identity():
    mock_el = MagicMock()
    mock_el.id = "elem123"
    mock_el.rect = {"x": 10, "y": 20, "width": 300, "height": 400}
    mock_el.get_attribute.return_value = """
    <div role="article">
        <h2><strong>Jane Smith</strong></h2>
        <span class="f5">21m</span>
        <div data-ad-preview="message">Free bike frame available!</div>
        <a href="/groups/123/posts/77777/">permalink</a>
    </div>
    """
    identity = make_container_identity(mock_el)
    assert identity["element_id"] == "elem123"
    assert identity["fb_post_id"] == "77777"
    assert identity["author"] == "Jane Smith"
    assert identity["body_prefix"] == "Free bike frame available!"
    assert identity["bounding_rect"] == {"x": 10, "y": 20, "width": 300, "height": 400}


def test_container_matches_identity():
    identity = {
        "element_id": "elem123",
        "fb_post_id": "77777",
        "candidate_url": "https://www.facebook.com/groups/123/posts/77777",
        "author": "Jane Smith",
        "timestamp": "21m",
        "body_prefix": "Free bike frame available!",
        "bounding_rect": {"x": 10, "y": 20, "width": 300, "height": 400}
    }
    
    # 1. Match by fb_post_id
    mock_el1 = MagicMock()
    mock_el1.id = "elem999"
    mock_el1.rect = {"x": 100, "y": 200, "width": 300, "height": 400}
    mock_el1.get_attribute.return_value = '<a href="/posts/77777/">link</a>'
    assert container_matches_identity(mock_el1, identity) is True

    # 2. Match by author + body prefix
    mock_el2 = MagicMock()
    mock_el2.id = "elem999"
    mock_el2.rect = {"x": 100, "y": 200, "width": 300, "height": 400}
    mock_el2.get_attribute.return_value = """
    <div>
        <h2><strong>Jane Smith</strong></h2>
        <div data-ad-preview="message">Free bike frame available!</div>
    </div>
    """
    assert container_matches_identity(mock_el2, identity) is True

    # 3. Match by bounding rect
    mock_el3 = MagicMock()
    mock_el3.id = "elem999"
    mock_el3.rect = {"x": 12, "y": 25, "width": 302, "height": 398}
    mock_el3.get_attribute.return_value = '<div>Empty</div>'
    assert container_matches_identity(mock_el3, identity) is True

    # 4. No match
    mock_el4 = MagicMock()
    mock_el4.id = "elem999"
    mock_el4.rect = {"x": 500, "y": 600, "width": 100, "height": 100}
    mock_el4.get_attribute.return_value = """
    <div>
        <h2><strong>Bob Smith</strong></h2>
        <div data-ad-preview="message">Different post</div>
    </div>
    """
    assert container_matches_identity(mock_el4, identity) is False


@patch("scraper.facebook_parser.collect_post_containers")
def test_refresh_container_after_dom_change(mock_collect):
    old_container = MagicMock()
    old_container.id = "elem123"
    
    identity = {
        "element_id": "elem123",
        "fb_post_id": "77777",
        "author": "Jane Smith",
    }
    
    # Target refreshed container matches identity
    refreshed_match = MagicMock()
    refreshed_match.id = "elem777"
    refreshed_match.rect = {"x": 10, "y": 20, "width": 300, "height": 400}
    refreshed_match.get_attribute.return_value = '<a href="/posts/77777/">link</a>'
    
    mock_collect.return_value = [refreshed_match]
    
    result = refresh_container_after_dom_change(None, old_container, identity)
    assert result == refreshed_match


@patch("scraper.facebook_parser.collect_post_containers")
def test_refresh_container_fallback_when_not_found(mock_collect):
    old_container = MagicMock()
    old_container.id = "elem123"
    
    identity = {
        "element_id": "elem123",
        "fb_post_id": "77777",
    }
    
    # Re-collected container is totally different
    other_container = MagicMock()
    other_container.id = "elem999"
    other_container.rect = {"x": 500, "y": 600, "width": 100, "height": 100}
    other_container.get_attribute.return_value = '<div>No match</div>'
    
    mock_collect.return_value = [other_container]
    
    # Old container is still valid (not stale)
    result = refresh_container_after_dom_change(None, old_container, identity)
    assert result == old_container


@patch("scraper.facebook_parser.collect_post_containers")
def test_refresh_container_fails_when_old_is_stale(mock_collect):
    old_container = MagicMock()
    # Accessing id on old_container raises StaleElementReferenceException
    type(old_container).id = property(MagicMock(side_effect=StaleElementReferenceException("Stale")))
    
    identity = {
        "element_id": "elem123",
        "fb_post_id": "77777",
    }
    
    mock_collect.return_value = []
    
    result = refresh_container_after_dom_change(None, old_container, identity)
    assert result is None


# Integration / Lifecycle tests for stale-safety and Honeybadger quietness in jobs.py
@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.make_container_identity")
@patch("scraper.scraper.expand_post_text")
@patch("scraper.scraper.refresh_container_after_dom_change")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.notify_exception")
def test_stale_after_see_more_refreshes_container(
    mock_notify,
    mock_extract_post,
    mock_refresh,
    mock_expand,
    mock_make_identity,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
):
    from unittest.mock import ANY
    mock_check_session.return_value = (True, "OK")
    
    old_container = MagicMock()
    refreshed_container = MagicMock()
    mock_collect_containers.side_effect = [
        [old_container],
        [],
    ]
    
    mock_make_identity.return_value = {"element_id": "123"}
    # Simulated expand click
    mock_expand.return_value = 1
    mock_refresh.return_value = refreshed_container
    
    mock_extract_post.return_value = ("Alice", "1 hour ago", "Free stroller available", None, [], "111", None)
    
    # Run scrape_once
    conn = MagicMock()
    settings = MagicMock()
    settings.max_new_posts_per_cycle = 1
    settings.unmatched_recheck_hours = 24
    settings.vision_on_text_miss = False
    
    from scraper.jobs import scrape_once
    scrape_once(MagicMock(), conn, 1, "Group", "url", settings=settings)
    
    # Assert container refreshed and extract called on the refreshed one
    mock_refresh.assert_called_once_with(ANY, old_container, {"element_id": "123"})
    mock_extract_post.assert_called_once_with(refreshed_container)
    
    # Assert Honeybadger was not called
    mock_notify.assert_not_called()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.make_container_identity")
@patch("scraper.scraper.expand_post_text")
@patch("scraper.scraper.refresh_container_after_dom_change")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.notify_exception")
def test_stale_after_see_more_skip_if_refresh_fails(
    mock_notify,
    mock_extract_post,
    mock_refresh,
    mock_expand,
    mock_make_identity,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
):
    mock_check_session.return_value = (True, "OK")
    
    old_container = MagicMock()
    # Accessing attribute on old_container raises StaleElementReferenceException
    mock_extract_post.side_effect = StaleElementReferenceException("Stale")
    
    mock_collect_containers.side_effect = [
        [old_container],
        [],
    ]
    
    mock_make_identity.return_value = {"element_id": "123"}
    mock_expand.return_value = 1
    # Refresh failed to find container
    mock_refresh.return_value = None
    
    # Run scrape_once
    conn = MagicMock()
    settings = MagicMock()
    settings.max_new_posts_per_cycle = 1
    settings.unmatched_recheck_hours = 24
    settings.vision_on_text_miss = False
    
    from scraper.jobs import scrape_once
    scrape_once(MagicMock(), conn, 1, "Group", "url", settings=settings)
    
    # Verification: candidate skipped safely without raising
    mock_notify.assert_not_called()


@patch("scraper.scraper.ensure_on_group_feed")
@patch("scraper.scraper.check_session_status")
@patch("scraper.scraper.scroll_feed")
@patch("scraper.scraper.install_copy_link_hook")
@patch("scraper.scraper.collect_post_containers")
@patch("scraper.scraper.make_container_identity")
@patch("scraper.scraper.expand_post_text")
@patch("scraper.scraper.extract_post_from_container")
@patch("scraper.scraper.notify_exception")
def test_candidate_stale_does_not_abort_group_scrape(
    mock_notify,
    mock_extract_post,
    mock_expand,
    mock_make_identity,
    mock_collect_containers,
    mock_install_hook,
    mock_scroll_feed,
    mock_check_session,
    mock_ensure_feed,
):
    mock_check_session.return_value = (True, "OK")
    
    stale_container = MagicMock()
    valid_container = MagicMock()
    mock_collect_containers.side_effect = [
        [stale_container, valid_container],
        [],
    ]
    
    mock_make_identity.return_value = {"element_id": "123"}
    mock_expand.return_value = 0

    # First container raises stale on extraction
    mock_extract_post.side_effect = [
        StaleElementReferenceException("Stale"),
        ("Bob", "2 hours ago", "Free desk", None, [], "222", None)
    ]
    
    # Run scrape_once
    conn = MagicMock()
    settings = MagicMock()
    settings.max_new_posts_per_cycle = 2
    settings.unmatched_recheck_hours = 24
    settings.vision_on_text_miss = False
    
    from scraper.jobs import scrape_once
    scrape_once(MagicMock(), conn, 1, "Group", "url", settings=settings)
    
    # Verify second container was still processed (stale first container did not abort)
    assert mock_extract_post.call_count == 2
    mock_notify.assert_not_called()
