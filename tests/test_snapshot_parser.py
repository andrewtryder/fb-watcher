# tests/test_snapshot_parser.py
"""
Tests for the improved HTML snapshot parser (Parts E, F, L).

These tests verify:
- Body text scoring prefers message containers over comments
- Author text and UI noise are rejected
- Avatar images are excluded from image_urls
- Preferred media images appear first
- Candidate permalink is extracted (Part L)
"""

from scraper.facebook_parser import (
    _extract_post_from_html_snapshot,
    _score_body_text_candidate,
    _is_avatar_image,
    filter_display_media_urls,
    repeated_weak_media_norms_from_html_snapshots,
    suppress_repeated_weak_media_urls,
)
from bs4 import BeautifulSoup


# ---------------------------------------------------------------------------
# Body scoring helpers
# ---------------------------------------------------------------------------


def make_node(html: str):
    soup = BeautifulSoup(html, "html.parser")
    return soup.find()


class TestScoreBodyTextCandidate:
    def test_message_container_rewarded(self):
        html = '<div data-ad-preview="message">Free pickup in Plaistow</div>'
        node = make_node(html)
        score = _score_body_text_candidate(node, author="")
        assert score >= 30  # structural reward

    def test_author_text_rejected(self):
        html = "<div>Jane Smith</div>"
        node = make_node(html)
        score = _score_body_text_candidate(node, author="Jane Smith")
        assert score == -999

    def test_ui_noise_rejected(self):
        html = "<span>Write a comment</span>"
        node = make_node(html)
        score = _score_body_text_candidate(node, author="")
        assert score == -999

    def test_button_child_rejected(self):
        html = "<button><span>See more</span></button>"
        soup = BeautifulSoup(html, "html.parser")
        span = soup.find("span")
        score = _score_body_text_candidate(span, author="")
        assert score == -999

    def test_freecycle_terms_rewarded(self):
        html = "<div>Offering free pickup on the porch</div>"
        node = make_node(html)
        score = _score_body_text_candidate(node, author="")
        # At least 3 freecycle terms: offer, free, pickup/porch
        assert score > 0

    def test_multiline_rewarded(self):
        html = "<div>Line one\nLine two\nLine three</div>"
        node = make_node(html)
        score = _score_body_text_candidate(node, author="")
        assert score >= 5

    def test_short_text_rejected(self):
        html = "<div>Hi</div>"
        node = make_node(html)
        score = _score_body_text_candidate(node, author="")
        assert score == -999

    def test_long_text_rewarded(self):
        html = "<div>This is a medium-length post body about giving away stuff.</div>"
        node = make_node(html)
        score = _score_body_text_candidate(node, author="")
        assert score >= 3  # length reward


class TestIsAvatarImage:
    def test_profile_picture_alt_excluded(self):
        html = '<img alt="Profile Picture" src="https://example.com/pic.jpg">'
        img = BeautifulSoup(html, "html.parser").find("img")
        assert _is_avatar_image(img) is True

    def test_avatar_data_perflog_excluded(self):
        html = '<img data-imgperflogname="AvatarPhoto" src="https://example.com/pic.jpg">'
        img = BeautifulSoup(html, "html.parser").find("img")
        assert _is_avatar_image(img) is True

    def test_profile_perflog_excluded(self):
        html = '<img data-imgperflogname="profilerPicture" src="https://example.com/pic.jpg">'
        img = BeautifulSoup(html, "html.parser").find("img")
        assert _is_avatar_image(img) is True

    def test_thumbnail_url_excluded(self):
        html = '<img src="https://scontent.cdninstagram.com/p50x50/abc.jpg">'
        img = BeautifulSoup(html, "html.parser").find("img")
        assert _is_avatar_image(img) is True

    def test_regular_image_not_excluded(self):
        html = '<img src="https://cdn.facebook.com/photos/large_pic.jpg" width="800">'
        img = BeautifulSoup(html, "html.parser").find("img")
        assert _is_avatar_image(img) is False


# ---------------------------------------------------------------------------
# Full snapshot extraction tests
# ---------------------------------------------------------------------------


class TestSnapshotBodyScoring:
    def test_body_scoring_prefers_message_over_comments(self):
        """Story message div should be scored higher than a sibling comment div."""
        html = """
        <div role="article">
            <h2><strong>Alice</strong></h2>
            <abbr title="June 29 at 9:00 AM">9h ago</abbr>
            <div data-ad-preview="message">Free stroller — great condition, porch pickup welcome!</div>
            <div dir="auto">Write a comment</div>
            <div dir="auto">This is a very long comment from another user that should not be selected as the post body even though it is longer</div>
        </div>
        """
        author, _, body, _, _, _ = _extract_post_from_html_snapshot(html)
        assert "stroller" in body
        assert "comment" not in body.lower()

    def test_body_scoring_freecycle_terms_rewarded(self):
        html = """
        <div role="article">
            <h2><strong>Bob</strong></h2>
            <div data-ad-rendering-role="story_message">Free pickup in Plaistow — offer available, porch preferred</div>
        </div>
        """
        _, _, body, _, _, _ = _extract_post_from_html_snapshot(html)
        assert "pickup" in body.lower() or "porch" in body.lower()

    def test_body_scoring_author_text_not_body(self):
        html = """
        <div role="article">
            <h2><strong>Carol Smith</strong></h2>
            <div dir="auto">Carol Smith</div>
            <div data-ad-preview="message">ISO: looking for a kids bike</div>
        </div>
        """
        author, _, body, _, _, _ = _extract_post_from_html_snapshot(html)
        assert author == "Carol Smith"
        # Body should not be author name
        assert body != "Carol Smith"
        assert "bike" in body.lower() or "iso" in body.lower()


class TestSnapshotAvatarFiltering:
    def test_avatar_image_excluded(self):
        html = """
        <div role="article">
            <h2><strong>Dave</strong></h2>
            <img alt="Profile Picture" src="https://facebook.com/avatar.jpg" width="40" height="40">
            <img src="https://cdn.facebook.com/photos/post.jpg" width="600" height="400">
        </div>
        """
        _, _, _, image_urls, _, _ = _extract_post_from_html_snapshot(html)
        assert all("avatar" not in url.lower() for url in image_urls)
        assert any("post.jpg" in url for url in image_urls)

    def test_media_image_preferred_first(self):
        html = """
        <div role="article">
            <h2><strong>Eve</strong></h2>
            <img src="https://cdn.facebook.com/regular.jpg" width="600" height="400">
            <img data-imgperflogname="MediaGridPhoto" src="https://cdn.facebook.com/media_grid.jpg" width="600" height="400">
        </div>
        """
        _, _, _, image_urls, _, _ = _extract_post_from_html_snapshot(html)
        # MediaGridPhoto image should come first
        assert len(image_urls) >= 1
        assert "media_grid.jpg" in image_urls[0]

    def test_profile_link_image_excluded_without_dimensions(self):
        html = """
        <div role="article">
            <h2><strong>Pat</strong></h2>
            <a href="/profile.php?id=123"><img alt="Pat's profile picture" src="https://cdn.facebook.com/profilepic/pat.jpg"></a>
            <div data-ad-preview="message">Free lamp</div>
            <img data-imgperflogname="StoryPhoto" src="https://cdn.facebook.com/photos/lamp.jpg">
        </div>
        """
        _, _, _, image_urls, _, _ = _extract_post_from_html_snapshot(html)
        assert "https://cdn.facebook.com/profilepic/pat.jpg" not in image_urls
        assert "https://cdn.facebook.com/photos/lamp.jpg" in image_urls

    def test_emoji_and_ui_assets_rejected(self):
        html = """
        <div role="article">
            <h2><strong>Lee</strong></h2>
            <div data-ad-preview="message">ISO table</div>
            <img src="https://www.facebook.com/emoji.php/v9/foo">
            <img src="https://static.xx.fbcdn.net/rsrc.php/icon.png">
            <img data-imgperflogname="MediaGridPhoto" src="https://cdn.facebook.com/photos/table.jpg">
        </div>
        """
        _, _, _, image_urls, _, _ = _extract_post_from_html_snapshot(html)
        assert image_urls == ["https://cdn.facebook.com/photos/table.jpg"]

    def test_multiple_story_photos_retained(self):
        html = """
        <div role="article">
            <h2><strong>Mo</strong></h2>
            <div data-ad-preview="message">Moving boxes</div>
            <img data-imgperflogname="MediaGridPhoto" src="https://cdn.facebook.com/photos/box1.jpg">
            <img data-imgperflogname="StoryPhoto" src="https://cdn.facebook.com/photos/box2.jpg">
        </div>
        """
        _, _, _, image_urls, _, _ = _extract_post_from_html_snapshot(html)
        assert image_urls == [
            "https://cdn.facebook.com/photos/box1.jpg",
            "https://cdn.facebook.com/photos/box2.jpg",
        ]

    def test_existing_polluted_rows_filtered_for_display(self):
        urls = [
            "https://cdn.facebook.com/avatar/p50x50.jpg",
            "https://static.xx.fbcdn.net/rsrc.php/icon.png",
            "https://cdn.facebook.com/photos/real.jpg",
        ]
        assert filter_display_media_urls(urls, author="Sam") == ["https://cdn.facebook.com/photos/real.jpg"]

    def test_repeated_weak_media_suppressed_across_cards(self):
        repeated = "https://cdn.facebook.com/images/shared-ui.jpg"
        html_cards = [
            f'<div role="article"><img src="{repeated}" width="600" height="400"></div>',
            f'<div role="article"><img src="{repeated}" width="600" height="400"></div>',
            '<div role="article"><img data-imgperflogname="StoryPhoto" src="https://cdn.facebook.com/photos/real.jpg"></div>',
        ]
        repeated_norms = repeated_weak_media_norms_from_html_snapshots(html_cards)
        assert suppress_repeated_weak_media_urls(
            [repeated, "https://cdn.facebook.com/photos/real.jpg"],
            repeated_norms,
        ) == ["https://cdn.facebook.com/photos/real.jpg"]


class TestSnapshotCandidatePermalink:
    def test_permalink_anchor_extracted(self):
        html = """
        <div role="article">
            <h2><strong>Frank</strong></h2>
            <div data-ad-preview="message">Offering free furniture</div>
            <a href="/groups/123/permalink/456789/">View post</a>
        </div>
        """
        _, _, _, _, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert fb_post_id == "456789"
        assert candidate_url is not None
        assert "456789" in candidate_url

    def test_posts_anchor_extracted(self):
        html = """
        <div role="article">
            <h2><strong>Grace</strong></h2>
            <div data-ad-preview="message">ISO: treadmill</div>
            <a href="/groups/abc/posts/999888/">View post</a>
        </div>
        """
        _, _, _, _, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert fb_post_id == "999888"
        assert candidate_url is not None

    def test_no_permalink_anchor_returns_none(self):
        html = """
        <div role="article">
            <h2><strong>Henry</strong></h2>
            <div data-ad-preview="message">Nice post body here</div>
        </div>
        """
        _, _, _, _, fb_post_id, candidate_url = _extract_post_from_html_snapshot(html)
        assert fb_post_id is None
        assert candidate_url is None
