"""Isolated unit tests for pure parsing, post identity, media filtering, and matching.

These tests run completely offline without launching Chrome or requiring Selenium drivers.
"""

from scraper.html_parser import (
    _extract_post_from_html_snapshot,
    clean_body,
    clean_time,
    is_valid_post_body_candidate,
    looks_like_timestamp_only,
)
from scraper.matching_rules import (
    check_keyword_filters,
    evaluate_text_match,
    find_matching_keyword,
    find_matching_keyword_in_labels,
)
from scraper.media_parser import (
    filter_display_media_urls,
    suppress_repeated_weak_media_urls,
)
from scraper.post_identity import (
    canonicalize_url,
    construct_group_post_url,
    expand_signature_aliases,
    extract_post_id,
    is_post_permalink,
    make_post_signature,
    normalize_media_url,
    urls_refer_to_same_post,
)


class TestPostIdentity:
    def test_extract_post_id_various_formats(self):
        assert extract_post_id("https://www.facebook.com/groups/123/posts/999888/") == "999888"
        assert extract_post_id("https://m.facebook.com/groups/123/permalink/555444/") == "555444"
        assert extract_post_id("https://facebook.com/story.php?story_fbid=112233&id=4455") == "112233"
        assert extract_post_id("https://facebook.com/groups/123/photos/667788/") == "667788"
        assert extract_post_id("https://facebook.com/share/p/889900/") == "889900"
        assert extract_post_id(None) is None
        assert extract_post_id("") is None
        assert extract_post_id("https://www.facebook.com/profile.php?id=4455") is None
        assert extract_post_id("https://www.facebook.com/groups/123/") is None
        assert not is_post_permalink("https://www.facebook.com/groups/123/")

    def test_canonicalize_url(self):
        url = "https://m.facebook.com/groups/freecycle/posts/12345/?ref=share&tracking=xyz#somehash"
        canon = canonicalize_url(url)
        assert canon == "https://www.facebook.com/groups/freecycle/posts/12345/"

        story_url = "https://m.facebook.com/story.php?tracking=abc&id=444&story_fbid=555&extra=zzz"
        canon_story = canonicalize_url(story_url)
        assert canon_story == "https://www.facebook.com/story.php?id=444&story_fbid=555"

    def test_construct_group_post_url(self):
        group_url = "https://m.facebook.com/groups/freecyclesandown/"
        res = construct_group_post_url(group_url, "998877")
        assert res == "https://www.facebook.com/groups/freecyclesandown/posts/998877/"
        assert construct_group_post_url(None, "123") is None
        assert construct_group_post_url("https://othersite.com/foo", "123") is None

    def test_urls_refer_to_same_post(self):
        a = "https://m.facebook.com/groups/g/posts/12345/?ref=share"
        b = "https://www.facebook.com/groups/g/permalink/12345/"
        other = "https://www.facebook.com/groups/g/posts/99999/"
        assert urls_refer_to_same_post(a, b) is True
        assert urls_refer_to_same_post(a, other) is False
        assert urls_refer_to_same_post(a, "https://www.facebook.com/groups/g/") is False
        assert urls_refer_to_same_post(a, "https://www.facebook.com/") is False

    def test_urls_refer_to_same_post_rejects_external_and_lookalike_hosts(self):
        fb = "https://www.facebook.com/groups/testgroup/posts/12345/"
        external = "https://example.com/groups/testgroup/posts/12345/"
        lookalike = "https://facebook.com.evil.com/groups/testgroup/posts/12345/"
        non_http = "ftp://www.facebook.com/groups/testgroup/posts/12345/"
        mbasic = "https://mbasic.facebook.com/groups/testgroup/posts/12345/"
        mobile = "https://m.facebook.com/groups/testgroup/permalink/12345/"

        assert extract_post_id(external) is None
        assert extract_post_id(lookalike) is None
        assert extract_post_id(non_http) is None

        assert urls_refer_to_same_post(fb, external) is False
        assert urls_refer_to_same_post(fb, lookalike) is False
        assert urls_refer_to_same_post(fb, non_http) is False
        assert urls_refer_to_same_post(fb, "not a url") is False
        assert urls_refer_to_same_post(fb, mbasic) is True
        assert urls_refer_to_same_post(fb, mobile) is True
        assert urls_refer_to_same_post(fb, None) is None

    def test_make_post_signature_and_aliases(self):
        sig = make_post_signature(
            author="Alice Smith",
            time_text="2 hours ago",
            body="Offering free wooden dining table and chairs in great shape.",
            fb_post_id="post101",
        )
        assert sig == "post101|alice smith|offering free wooden dining table and chairs in great shape."

        aliases = expand_signature_aliases(sig)
        assert sig in aliases
        assert "alice smith|offering free wooden dining table and chairs in great shape." in aliases

        # Image-only post signature
        img_sig = make_post_signature(
            author="Bob",
            time_text="just now",
            body="",
            image_urls=["https://scontent.xx.fbcdn.net/v/t39.30808-6/image.jpg?token=abc"],
        )
        assert "bob|image_only|" in img_sig


class TestHtmlParser:
    def test_clean_time_normalization(self):
        assert clean_time("21m") == "21m"
        assert clean_time("3 h ago") == "3h ago"
        assert clean_time("yesterday at 4:15 PM") == "yesterday at 4:15 PM"
        assert clean_time("Just now") == "Just now"

    def test_clean_body_collapses_whitespace(self):
        raw = "  Free   couch   available\n\nfor   pickup  "
        assert clean_body(raw) == "Free couch available for pickup"

    def test_timestamp_only_detection(self):
        assert looks_like_timestamp_only("16h") is True
        assert looks_like_timestamp_only("2 days ago") is True
        assert looks_like_timestamp_only("yesterday at 10:00 AM") is True
        assert looks_like_timestamp_only("Free solid oak table") is False

    def test_is_valid_post_body_candidate(self):
        assert is_valid_post_body_candidate("Free couch available", author="Jane", fb_post_time="1h") is True
        assert is_valid_post_body_candidate("Jane", author="Jane", fb_post_time="1h") is False
        assert is_valid_post_body_candidate("1h", author="Jane", fb_post_time="1h") is False
        assert is_valid_post_body_candidate("Write a comment", author="Jane", fb_post_time="1h") is False
        assert is_valid_post_body_candidate("See more", author="Jane", fb_post_time="1h") is False

    def test_extract_post_from_html_snapshot(self):
        html = """
        <div role="article">
            <h2><a role="link"><strong>Sarah Connor</strong></a></h2>
            <abbr title="Yesterday at 2:30 PM">Yesterday</abbr>
            <div data-ad-preview="message">Giving away free metal desk in good condition.</div>
            <a href="https://m.facebook.com/groups/test/posts/443322/">View post</a>
        </div>
        """
        author, time_text, body, images, post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert author == "Sarah Connor"
        assert "Yesterday" in time_text
        assert "Giving away free metal desk" in body
        assert post_id == "443322"
        assert candidate_url == "https://www.facebook.com/groups/test/posts/443322/"


class TestMatchingRules:
    def test_find_matching_keyword_word_boundaries(self):
        assert find_matching_keyword("Solid oak table available", ["table"]) == "table"
        assert find_matching_keyword("Tabletop game night", ["table"]) is None
        assert find_matching_keyword("Coffee tables available", ["tables"]) == "tables"

    def test_find_matching_keyword_in_labels(self):
        labels = ["wood", "coffee table", "furniture"]
        assert find_matching_keyword_in_labels(labels, ["table"]) == "table"
        assert find_matching_keyword_in_labels(labels, ["chair"]) is None

    def test_check_keyword_filters_include_exclude_required(self):
        # Match without filters
        matched, reason = check_keyword_filters("Free wooden desk", ["desk"])
        assert matched == "desk"
        assert reason is None

        # Exclude filter triggers
        matched, reason = check_keyword_filters("Free wooden desk, already taken", ["desk"], exclude_keywords=["taken"])
        assert matched is None
        assert reason == "excluded: 'taken'"

        # Required filter missing
        matched, reason = check_keyword_filters("Selling modern desk for $50", ["desk"], required_keywords=["free"])
        assert matched is None
        assert reason == "required keyword not present"

        # Required filter present
        matched, reason = check_keyword_filters("Free modern desk available", ["desk"], required_keywords=["free"])
        assert matched == "desk"
        assert reason is None

    def test_evaluate_text_match_with_freecycle(self):
        result = evaluate_text_match(
            "Curb alert: free office chair out front on the porch, first come first served",
            ["chair"],
            exclude_keywords=["claimed"],
            required_keywords=[],
        )
        assert result.matched_keyword == "chair"
        assert result.skip_reason is None
        assert result.freecycle is not None
        assert result.freecycle["post_type"] in {"curb_alert", "offer"}


class TestMediaParser:
    def test_filter_display_media_urls(self):
        urls = [
            "https://scontent.xx.fbcdn.net/v/t39.30808-6/valid_photo.jpg?token=123",
            "https://static.xx.fbcdn.net/rsrc.php/v3/y1/r/icon.png",  # UI icon
            "https://scontent.xx.fbcdn.net/v/t39.30808-6/p50x50/avatar.jpg",  # Avatar thumbnail
        ]
        filtered = filter_display_media_urls(urls)
        assert len(filtered) == 1
        assert "valid_photo.jpg" in filtered[0]

    def test_suppress_repeated_weak_media_urls(self):
        repeated = {normalize_media_url("https://cdn.fb.com/generic_placeholder.jpg")}
        urls = [
            "https://cdn.fb.com/unique_post_photo.jpg",
            "https://cdn.fb.com/generic_placeholder.jpg",
        ]
        cleaned = suppress_repeated_weak_media_urls(urls, repeated)
        assert len(cleaned) == 1
        assert "unique_post_photo.jpg" in cleaned[0]
