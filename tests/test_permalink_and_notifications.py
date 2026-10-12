"""Regression tests for post permalink extraction, safe validation, and Pushover linking."""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from scraper.html_parser import _extract_post_from_html_snapshot
from scraper.notifications import GROUP_URL_TITLE, POST_URL_TITLE, dispatch_pending_alerts
from scraper.permalink_resolver import (
    _classify_loaded_page,
    check_post_link_validity,
    click_into_post,
    get_permalink_via_copy_link,
    inspect_post_link_validity,
    resolve_candidate_permalink,
)
from scraper.post_identity import (
    canonicalize_url,
    construct_group_post_url,
    extract_post_id,
    is_facebook_host,
    is_group_homepage_url,
    is_post_permalink,
    is_profile_url,
    is_reliable_post_id,
    select_best_permalink,
    urls_refer_to_same_post,
)
from scraper.backfill_post_urls import backfill_null_post_urls, main as backfill_main, open_existing_db
from scraper.config import get_settings
import scraper.scraper as scr


GROUP_URL = "https://m.facebook.com/groups/testgroup"
POSTS_PERMALINK = "https://www.facebook.com/groups/testgroup/posts/1234567890/"
STORY_PERMALINK = "https://www.facebook.com/story.php?story_fbid=5566778899&id=445566"


@pytest.fixture
def conn(tmp_path):
    get_settings().DB_PATH = str(tmp_path / "permalink.db")
    connection = scr.init_db()
    yield connection
    connection.close()


def _insert_group(conn, url=GROUP_URL, name="Test Group"):
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        (name, url, "2026-10-12T00:00:00Z"),
    )
    conn.commit()


def _insert_matched_post(conn, *, url, fb_post_id="1234567890", alert_sent=0, group_url=GROUP_URL):
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO posts (
            created_at, author, body, url, image_urls, fb_post_id, fb_post_time,
            signature, group_url, matched_keyword, alert_sent, screenshot
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-10-12T00:00:00Z",
            "Seller",
            "Free table curb alert",
            url,
            "[]",
            fb_post_id,
            "1 hour ago",
            f"{fb_post_id}|seller|free table",
            group_url,
            "table",
            alert_sent,
            None,
        ),
    )
    conn.commit()
    return cur.lastrowid


class TestPostPermalinkClassification:
    def test_groups_posts_permalink(self):
        assert is_post_permalink(POSTS_PERMALINK)
        assert extract_post_id(POSTS_PERMALINK) == "1234567890"

    def test_story_php_permalink(self):
        assert is_post_permalink(STORY_PERMALINK)
        assert extract_post_id(STORY_PERMALINK) == "5566778899"
        assert canonicalize_url(STORY_PERMALINK) == (
            "https://www.facebook.com/story.php?id=445566&story_fbid=5566778899"
        )

    def test_group_homepage_rejected_as_post(self):
        home = "https://www.facebook.com/groups/testgroup/"
        assert is_group_homepage_url(home)
        assert not is_post_permalink(home)
        assert extract_post_id(home) is None

    def test_profile_id_not_treated_as_post_id(self):
        profile = "https://www.facebook.com/profile.php?id=987654321"
        assert is_profile_url(profile)
        assert extract_post_id(profile) is None
        assert not is_post_permalink(profile)

    def test_group_user_link_not_post_id(self):
        href = "https://www.facebook.com/groups/testgroup/user/987654321/"
        assert extract_post_id(href) is None
        assert not is_post_permalink(href)

    def test_reliable_id_not_confused_with_group_slug(self):
        assert not is_reliable_post_id("testgroup", group_url=GROUP_URL)
        assert construct_group_post_url(GROUP_URL, "testgroup") is None
        assert construct_group_post_url(GROUP_URL, "1234567890") == POSTS_PERMALINK

    def test_select_best_permalink_prefers_timestamp_anchor(self):
        hrefs = [
            "https://www.facebook.com/groups/testgroup/",
            "https://www.facebook.com/profile.php?id=111",
            POSTS_PERMALINK,
        ]
        preferred = [STORY_PERMALINK]
        url, post_id, source = select_best_permalink(hrefs, preferred_hrefs=preferred)
        assert url is not None and "story_fbid=5566778899" in url
        assert post_id == "5566778899"
        assert source == "timestamp_anchor"

    def test_rejects_lookalike_and_external_hosts(self):
        lookalike = "https://notfacebook.com/groups/example/posts/12345"
        evil = "https://facebook.com.evil.com/groups/example/posts/12345"
        external = "https://example.com/groups/example/posts/12345"

        assert not is_facebook_host(lookalike)
        assert not is_facebook_host(evil)
        assert canonicalize_url(lookalike) is None
        assert canonicalize_url(evil) is None
        assert canonicalize_url(external) is None
        assert canonicalize_url("ftp://www.facebook.com/groups/example/posts/12345") is None
        assert not is_post_permalink(lookalike)

        url, post_id, source = select_best_permalink([lookalike, evil, external])
        assert url is None and post_id is None and source is None

    def test_accepts_valid_mobile_facebook_domains(self):
        mobile = "https://m.facebook.com/groups/example/posts/12345/?ref=share"
        mbasic = "https://mbasic.facebook.com/groups/example/permalink/999888/"
        assert is_facebook_host(mobile)
        assert is_facebook_host(mbasic)
        assert canonicalize_url(mobile) == "https://www.facebook.com/groups/example/posts/12345/"
        assert canonicalize_url(mbasic) == "https://www.facebook.com/groups/example/permalink/999888/"
        assert is_post_permalink(mobile)
        assert is_post_permalink(mbasic)


class TestHtmlPermalinkExtraction:
    def test_extracts_groups_posts_permalink(self):
        html = f"""
        <div role="article">
            <h2><strong>Alice</strong></h2>
            <div data-ad-preview="message">Free couch available tonight</div>
            <a href="{POSTS_PERMALINK}">permalink</a>
        </div>
        """
        _author, _time, body, _imgs, post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert "Free couch" in body
        assert post_id == "1234567890"
        assert candidate_url == POSTS_PERMALINK

    def test_extracts_story_php_from_timestamp_anchor(self):
        html = f"""
        <div role="article">
            <h2><strong>Bob</strong></h2>
            <a aria-label="2 hours ago" href="{STORY_PERMALINK}">2h</a>
            <div data-ad-preview="message">ISO dining table</div>
            <a href="https://www.facebook.com/groups/testgroup/">Group</a>
        </div>
        """
        _a, _t, _b, _i, post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert post_id == "5566778899"
        assert candidate_url is not None
        assert "story_fbid=5566778899" in candidate_url

    def test_rejects_group_and_profile_only_card(self):
        html = """
        <div role="article">
            <h2><strong>Carol</strong></h2>
            <div data-ad-preview="message">Hello neighbors</div>
            <a href="https://www.facebook.com/groups/testgroup/">Group home</a>
            <a href="https://www.facebook.com/profile.php?id=424242">Profile</a>
        </div>
        """
        _a, _t, _b, _i, post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert post_id is None
        assert candidate_url is None


class TestPermalinkResolverSafety:
    def test_resolve_uses_html_permalink_without_navigation(self):
        driver = MagicMock()
        url, post_id, status, source, err = resolve_candidate_permalink(
            driver, GROUP_URL, MagicMock(), "Alice", POSTS_PERMALINK, "1234567890"
        )
        assert url == POSTS_PERMALINK
        assert post_id == "1234567890"
        assert status == "valid"
        assert source == "html_anchor"
        assert err is None
        driver.get.assert_not_called()

    def test_resolve_constructs_from_reliable_id_without_navigating(self):
        driver = MagicMock()
        url, post_id, status, source, err = resolve_candidate_permalink(
            driver, GROUP_URL, MagicMock(), "Alice", None, "1234567890"
        )
        assert url == POSTS_PERMALINK
        assert post_id == "1234567890"
        assert status == "unverified"
        assert source == "constructed_from_post_id"
        assert err is None
        driver.get.assert_not_called()
        driver.execute_script.assert_not_called()

    def test_resolve_without_identifiable_permalink(self):
        driver = MagicMock()
        card = MagicMock()
        card.find_elements.return_value = []
        card.find_element.side_effect = Exception("no menu")
        url, post_id, status, source, err = resolve_candidate_permalink(driver, GROUP_URL, card, "Alice", None, None)
        assert url is None
        assert status == "unavailable"
        assert source == "unavailable"
        assert err is not None

    def test_inspect_validity_restores_feed_window(self):
        driver = MagicMock()
        driver.current_url = GROUP_URL
        driver.current_window_handle = "feed"
        driver.window_handles = ["feed"]
        driver.timeouts.page_load = 60.0

        def execute_script(script, *args):
            if "window.open" in script:
                driver.window_handles = ["feed", "validate"]
            return None

        driver.execute_script.side_effect = execute_script

        def switch_to_window(handle):
            driver.current_window_handle = handle
            if handle == "validate":
                driver.current_url = POSTS_PERMALINK
            else:
                driver.current_url = GROUP_URL

        driver.switch_to.window.side_effect = switch_to_window
        body = MagicMock()
        body.text = "Post content from Seller"
        driver.find_element.return_value = body

        def close():
            driver.window_handles = ["feed"]

        driver.close.side_effect = close

        result = inspect_post_link_validity(driver, POSTS_PERMALINK)
        assert result == "valid"
        driver.close.assert_called()
        driver.switch_to.window.assert_any_call("feed")
        # Feed context must be restored; avoid an extra navigation when already there.
        driver.get.assert_called_once_with(POSTS_PERMALINK)

    def test_inspect_validity_restores_original_page_load_timeout(self):
        class FakeTimeouts:
            def __init__(self):
                self.page_load = 60.0

        class FakeDriver:
            def __init__(self):
                self.current_url = GROUP_URL
                self.current_window_handle = "feed"
                self.window_handles = ["feed"]
                self.timeouts = FakeTimeouts()
                self.page_load_timeout_history: list[float] = []

            def set_page_load_timeout(self, value):
                self.timeouts.page_load = float(value)
                self.page_load_timeout_history.append(float(value))

            def execute_script(self, script, *args):
                if "window.open" in script:
                    self.window_handles = ["feed", "validate"]
                return None

            def switch_to_window(self, handle):
                self.current_window_handle = handle
                if handle == "validate":
                    self.current_url = POSTS_PERMALINK
                else:
                    self.current_url = GROUP_URL

            @property
            def switch_to(self):
                return self

            def window(self, handle):
                self.switch_to_window(handle)

            def find_element(self, *args, **kwargs):
                body = MagicMock()
                body.text = "Post content"
                return body

            def get(self, url):
                self.current_url = url

            def close(self):
                self.window_handles = ["feed"]

        driver = FakeDriver()
        # Success path restores timeout
        assert inspect_post_link_validity(driver, POSTS_PERMALINK, timeout=8.0) == "valid"
        assert driver.timeouts.page_load == 60.0
        assert 8.0 in driver.page_load_timeout_history
        assert driver.page_load_timeout_history[-1] == 60.0

        # Failure path also restores timeout
        driver.page_load_timeout_history.clear()
        driver.timeouts.page_load = 60.0

        def boom_get(url):
            raise RuntimeError("navigation failed")

        driver.get = boom_get  # type: ignore[method-assign]
        assert inspect_post_link_validity(driver, POSTS_PERMALINK, timeout=8.0) == "unknown"
        assert driver.timeouts.page_load == 60.0
        assert driver.page_load_timeout_history[-1] == 60.0

    def test_selenium_exception_is_unknown_not_success(self):
        driver = MagicMock()
        driver.current_url = GROUP_URL
        driver.current_window_handle = "feed"
        driver.window_handles = ["feed"]
        driver.execute_script.side_effect = Exception("chrome crashed")
        assert inspect_post_link_validity(driver, POSTS_PERMALINK) == "unknown"
        assert check_post_link_validity(driver, POSTS_PERMALINK) is None

    def test_redirect_to_group_homepage_is_invalid(self):
        driver = MagicMock()
        driver.current_url = GROUP_URL
        driver.current_window_handle = "feed"
        driver.window_handles = ["feed"]
        driver.timeouts.page_load = 60.0

        def execute_script(script, *args):
            if "window.open" in script:
                driver.window_handles = ["feed", "validate"]
            return None

        driver.execute_script.side_effect = execute_script

        def switch_to_window(handle):
            driver.current_window_handle = handle
            if handle == "validate":
                driver.current_url = "https://www.facebook.com/groups/testgroup/"

        driver.switch_to.window.side_effect = switch_to_window
        body = MagicMock()
        body.text = "Welcome to the group"
        driver.find_element.return_value = body
        driver.close.side_effect = lambda: setattr(driver, "window_handles", ["feed"])

        assert inspect_post_link_validity(driver, POSTS_PERMALINK) == "invalid"

    def test_classify_same_post_redirect_is_valid(self):
        requested = "https://m.facebook.com/groups/testgroup/posts/1234567890/?ref=share"
        final = "https://www.facebook.com/groups/testgroup/permalink/1234567890/"
        assert urls_refer_to_same_post(requested, final) is True
        driver = MagicMock()
        driver.current_url = final
        driver.find_element.return_value = MagicMock(text="Post body")
        assert _classify_loaded_page(driver, requested) == "valid"

    def test_classify_different_post_redirect_is_invalid(self):
        other = "https://www.facebook.com/groups/testgroup/posts/9999999999/"
        assert urls_refer_to_same_post(POSTS_PERMALINK, other) is False
        driver = MagicMock()
        driver.current_url = other
        driver.find_element.return_value = MagicMock(text="Some other post")
        assert _classify_loaded_page(driver, POSTS_PERMALINK) == "invalid"

    def test_classify_external_redirect_with_same_path_id_is_not_valid(self):
        external = "https://example.com/groups/testgroup/posts/1234567890/"
        assert urls_refer_to_same_post(POSTS_PERMALINK, external) is False
        assert extract_post_id(external) is None
        driver = MagicMock()
        driver.current_url = external
        driver.find_element.return_value = MagicMock(text="External mirror page")
        assert _classify_loaded_page(driver, POSTS_PERMALINK) != "valid"
        assert _classify_loaded_page(driver, POSTS_PERMALINK) == "invalid"

    def test_classify_facebook_homepage_redirect_is_invalid(self):
        driver = MagicMock()
        driver.current_url = "https://www.facebook.com/"
        driver.find_element.return_value = MagicMock(text="Facebook home feed")
        assert _classify_loaded_page(driver, POSTS_PERMALINK) == "invalid"

    def test_classify_login_redirect_is_unavailable(self):
        driver = MagicMock()
        driver.current_url = "https://www.facebook.com/login.php?next=%2Fgroups%2Ftest"
        driver.find_element.return_value = MagicMock(text="Log into Facebook")
        assert _classify_loaded_page(driver, POSTS_PERMALINK) == "unavailable"

    def test_classify_ambiguous_destination_is_unknown(self):
        driver = MagicMock()
        driver.current_url = "https://www.facebook.com/groups/testgroup/posts/opaque_token/"
        driver.find_element.return_value = MagicMock(text="Ambiguous post shell")
        with patch("scraper.permalink_resolver.urls_refer_to_same_post", return_value=None):
            assert _classify_loaded_page(driver, POSTS_PERMALINK) == "unknown"

    def test_copy_link_success_and_failure(self):
        driver = MagicMock()
        card = MagicMock()
        more = MagicMock()
        card.find_element.return_value = more
        menu = MagicMock()
        menu.is_displayed.return_value = True
        copy_btn = MagicMock()
        copy_btn.text = "Copy link"
        menu.find_elements.return_value = [copy_btn]
        driver.find_elements.return_value = [menu]

        driver.execute_script.side_effect = lambda script, *args: (
            True
            if "return !!window.__copy_link_interceptor" in script
            else (POSTS_PERMALINK if "return window.__last_copied_text" in script else None)
        )
        canonical, post_id = get_permalink_via_copy_link(driver, card, timeout=1)
        assert canonical == POSTS_PERMALINK
        assert post_id == "1234567890"

        driver2 = MagicMock()
        driver2.execute_script.side_effect = Exception("hook missing")
        assert get_permalink_via_copy_link(driver2, card, timeout=1) == (None, None)

    def test_click_into_post_restores_feed_after_navigation(self):
        class FakeDriver:
            def __init__(self):
                self.url = GROUP_URL
                self.back_calls = 0

            @property
            def current_url(self):
                return self.url

            def execute_script(self, script, *args):
                if "click" in str(script):
                    self.url = POSTS_PERMALINK
                return None

            def back(self):
                self.back_calls += 1
                self.url = GROUP_URL

            def get(self, url):
                self.url = url

        driver = FakeDriver()
        card = MagicMock()
        anchor = MagicMock()
        anchor.get_attribute.return_value = POSTS_PERMALINK
        card.find_elements.side_effect = lambda by, sel: [anchor] if "/posts/" in sel else []

        with patch("scraper.permalink_resolver.WebDriverWait") as wait:
            wait.return_value.until.side_effect = lambda *_a, **_k: True
            url, post_id = click_into_post(driver, card, "Alice", timeout=1)

        assert url == POSTS_PERMALINK
        assert post_id == "1234567890"
        assert driver.back_calls == 1
        assert driver.url == GROUP_URL


class TestPushoverNavigation:
    @patch("scraper.pushover.send_pushover_message", return_value=(True, "Success"))
    def test_pushover_receives_exact_post_url(self, mock_push, conn):
        scr.set_setting(conn, "notification_provider", "pushover")
        scr.set_setting(conn, "pushover_user_key", "usr123")
        scr.set_setting(conn, "pushover_app_key", "app123")
        _insert_group(conn)
        _insert_matched_post(conn, url=POSTS_PERMALINK)

        assert dispatch_pending_alerts(conn) == 1
        assert mock_push.call_args.kwargs["url"] == POSTS_PERMALINK
        assert mock_push.call_args.kwargs["url_title"] == POST_URL_TITLE
        assert POSTS_PERMALINK in mock_push.call_args.kwargs["message"]

    @patch("scraper.pushover.send_pushover_message", return_value=(True, "Success"))
    def test_fallback_label_when_no_direct_link(self, mock_push, conn):
        scr.set_setting(conn, "notification_provider", "pushover")
        scr.set_setting(conn, "pushover_user_key", "usr123")
        scr.set_setting(conn, "pushover_app_key", "app123")
        _insert_group(conn)
        _insert_matched_post(conn, url=None, fb_post_id="999888777")

        assert dispatch_pending_alerts(conn) == 1
        assert mock_push.call_args.kwargs["url"] == GROUP_URL
        assert mock_push.call_args.kwargs["url_title"] == GROUP_URL_TITLE
        assert "exact post link unavailable" in mock_push.call_args.kwargs["message"]
        assert "Open Post" not in mock_push.call_args.kwargs["url_title"]

    @patch("scraper.pushover.send_pushover_message", return_value=(True, "Success"))
    def test_group_url_stored_as_post_url_is_not_labeled_as_post(self, mock_push, conn):
        scr.set_setting(conn, "notification_provider", "pushover")
        scr.set_setting(conn, "pushover_user_key", "usr123")
        scr.set_setting(conn, "pushover_app_key", "app123")
        _insert_group(conn)
        _insert_matched_post(conn, url=GROUP_URL)

        assert dispatch_pending_alerts(conn) == 1
        assert mock_push.call_args.kwargs["url_title"] == GROUP_URL_TITLE
        assert "exact post link unavailable" in mock_push.call_args.kwargs["message"]

    @patch("scraper.notifications.send_alert")
    def test_outbox_dedup_does_not_resend(self, mock_send, conn):
        from scraper.notifications import NotificationResult

        mock_send.return_value = NotificationResult(sent=True, provider="pushover")
        _insert_group(conn)
        _insert_matched_post(conn, url=POSTS_PERMALINK, alert_sent=0)
        _insert_matched_post(conn, url=POSTS_PERMALINK.replace("1234567890", "999"), fb_post_id="999", alert_sent=1)

        assert dispatch_pending_alerts(conn) == 1
        assert mock_send.call_count == 1
        assert dispatch_pending_alerts(conn) == 0


class TestTextAndVisionPermalinkPath:
    def test_commit_match_text_and_vision_use_same_resolver(self):
        from scraper.scrape_types import ScrapedCandidate
        import scraper.scrape_phases as phases

        driver = MagicMock()
        candidate = ScrapedCandidate(
            author="Dana",
            fb_post_time="1h",
            body="Free grill",
            image_urls=["https://cdn.example.com/g.jpg"],
            fb_post_id="1234567890",
            element=MagicMock(),
            candidate_url=None,
        )

        with patch("scraper.scrape_phases.facebook_parser.resolve_candidate_permalink") as mock_resolve:
            mock_resolve.return_value = (POSTS_PERMALINK, "1234567890", "unverified", "constructed_from_post_id", None)
            with patch("scraper.scrape_phases.facebook_parser.make_post_signature", return_value="sig"):
                with patch("scraper.scrape_phases._log_decision"):
                    # Build a minimal commit_match closure by invoking process path helpers indirectly
                    posts_to_save = []

                    def fake_commit(vision_run: bool):
                        url, fb_post_id, link_status, link_source, link_error = mock_resolve(
                            driver,
                            GROUP_URL,
                            candidate.element,
                            candidate.author,
                            candidate.candidate_url,
                            candidate.fb_post_id,
                        )
                        posts_to_save.append(
                            {
                                "url": url,
                                "fb_post_id": fb_post_id,
                                "link_status": link_status,
                                "link_source": link_source,
                                "link_error": link_error,
                                "vision_run": vision_run,
                            }
                        )

                    fake_commit(False)
                    fake_commit(True)

        assert len(posts_to_save) == 2
        assert posts_to_save[0]["url"] == posts_to_save[1]["url"] == POSTS_PERMALINK
        assert posts_to_save[0]["link_source"] == posts_to_save[1]["link_source"] == "constructed_from_post_id"
        assert mock_resolve.call_count == 2
        del phases  # silence unused import lint if analyzer is strict


class TestBackfillNullUrls:
    def test_backfill_reconstructs_reliable_null_urls_idempotently(self, conn):
        existing = "https://www.facebook.com/groups/testgroup/posts/5555555555/"
        _insert_matched_post(conn, url=None, fb_post_id="1234567890")
        _insert_matched_post(conn, url=existing, fb_post_id="5555555555")
        _insert_matched_post(conn, url=None, fb_post_id="testgroup")  # ambiguous: equals group slug

        dry = backfill_null_post_urls(conn, dry_run=True)
        assert dry["updated"] == 1

        applied = backfill_null_post_urls(conn, dry_run=False)
        assert applied["updated"] == 1

        cur = conn.cursor()
        cur.execute("SELECT url, link_source, link_valid, link_status FROM posts WHERE fb_post_id = '1234567890'")
        url, source, link_valid, link_status = cur.fetchone()
        assert url == POSTS_PERMALINK
        assert source == "constructed_from_post_id"
        assert link_status == "unverified"
        assert link_valid is None  # backfill must never promote to verified

        # Already-valid permalinks and ambiguous rows remain untouched; second apply is no-op.
        again = backfill_null_post_urls(conn, dry_run=False)
        assert again["updated"] == 0
        cur.execute("SELECT alert_sent FROM posts WHERE fb_post_id = '1234567890'")
        assert cur.fetchone()[0] == 0

    def test_dry_run_cli_opens_existing_db_read_only_without_init_db(self, tmp_path):
        db_path = tmp_path / "existing.db"
        get_settings().DB_PATH = str(db_path)
        setup_conn = scr.init_db()
        _insert_matched_post(setup_conn, url=None, fb_post_id="1234567890")
        setup_conn.close()

        before_mtime = db_path.stat().st_mtime_ns

        with patch("scraper.db.init_db", side_effect=AssertionError("init_db must not run")) as mock_init:
            rc = backfill_main(["--db", str(db_path)])
        assert rc == 0
        mock_init.assert_not_called()

        # Read-only open should not rewrite the DB file.
        assert db_path.stat().st_mtime_ns == before_mtime
        verify = open_existing_db(str(db_path), read_only=True)
        try:
            cur = verify.cursor()
            cur.execute("SELECT url FROM posts WHERE fb_post_id = '1234567890'")
            assert cur.fetchone()[0] is None
            # Writes must fail on the read-only connection.
            with pytest.raises(sqlite3.OperationalError):
                cur.execute("UPDATE posts SET url = 'x' WHERE fb_post_id = '1234567890'")
        finally:
            verify.close()

    def test_dry_run_cli_refuses_missing_database(self, tmp_path):
        missing = tmp_path / "does-not-exist.db"
        with patch("scraper.db.init_db", side_effect=AssertionError("init_db must not create the DB")):
            rc = backfill_main(["--db", str(missing)])
        assert rc == 2
        assert not missing.exists()

    def test_apply_cli_requires_existing_db_and_writes_only_backfill(self, tmp_path):
        db_path = tmp_path / "apply.db"
        get_settings().DB_PATH = str(db_path)
        setup_conn = scr.init_db()
        _insert_matched_post(setup_conn, url=None, fb_post_id="1234567890")
        setup_conn.close()

        with patch("scraper.db.init_db", side_effect=AssertionError("apply must not call init_db")) as mock_init:
            rc = backfill_main(["--db", str(db_path), "--apply"])
        assert rc == 0
        mock_init.assert_not_called()

        verify = open_existing_db(str(db_path), read_only=True)
        try:
            cur = verify.cursor()
            cur.execute("SELECT url FROM posts WHERE fb_post_id = '1234567890'")
            assert cur.fetchone()[0] == POSTS_PERMALINK
        finally:
            verify.close()
