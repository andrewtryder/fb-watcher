"""Unit tests for the small, independently-testable functions that
`run_match_funnel()` (scraper/scrape_phases.py) delegates to: candidate
extraction, dedup checks, and text-match evaluation."""

from unittest.mock import MagicMock, patch

import pytest
from selenium.common.exceptions import StaleElementReferenceException

from scraper.scrape_phases import (
    FunnelState,
    ScrapeContext,
    check_duplicate_signature,
    evaluate_text_match,
    extract_candidate,
    is_duplicate_fb_post_id,
    run_match_funnel,
    scroll_and_prepare_feed,
)
from scraper.scrape_types import ScrapedCandidate


def _make_state(**overrides) -> FunnelState:
    defaults = dict(
        existing_signatures=set(),
        existing_fb_post_ids=set(),
        expired_seen_signatures=set(),
        seen_signatures_this_cycle=set(),
        seen_fb_post_ids_this_cycle=set(),
        db_keywords=[],
        exclude_keywords=[],
        required_keywords=[],
    )
    defaults.update(overrides)
    return FunnelState(**defaults)


def test_scroll_uses_scan_target_candidates():
    ctx = MagicMock()
    ctx.group_name = "Test Group"
    ctx.group_url = "https://m.facebook.com/groups/test"
    ctx.settings.scan_target_candidates = 25
    ctx.settings.max_new_posts_per_cycle = 5

    with (
        patch("scraper.scrape_phases.scr.scroll_feed", return_value={"final_candidate_count": 25}) as mock_scroll,
        patch("scraper.scrape_phases.scr.install_copy_link_hook"),
    ):
        scroll_and_prepare_feed(MagicMock(), ctx)

    assert mock_scroll.call_args.kwargs["target_candidates"] == 25


def test_match_limit_does_not_limit_candidate_inspection():
    conn = MagicMock()
    ctx = ScrapeContext(
        conn=conn,
        group_id=1,
        group_name="Test Group",
        group_url="https://m.facebook.com/groups/test",
        settings=MagicMock(max_matches_per_cycle=5, max_new_posts_per_cycle=25, vision_on_text_miss=False),
        run_id="run-1",
    )
    state = _make_state(db_keywords=["table"], rules_fingerprint="rules-a")
    containers = [MagicMock(name=f"container_{i}") for i in range(25)]

    with (
        patch("scraper.scrape_phases.scr.collect_post_containers", side_effect=[containers, containers]),
        patch("scraper.scrape_phases.extract_candidate") as mock_extract,
        patch("scraper.scrape_phases.scr.make_post_signature", side_effect=lambda *args: args[2]),
        patch("scraper.scrape_phases.scr.record_seen_post"),
        patch("scraper.scrape_phases._log_decision"),
    ):
        mock_extract.side_effect = [
            ScrapedCandidate(
                author="Seller",
                fb_post_time=f"{idx} minutes ago",
                body=f"no match {idx}",
                image_urls=[],
                fb_post_id=f"post-{idx}",
                element=container,
            )
            for idx, container in enumerate(containers)
        ]

        matches = run_match_funnel(MagicMock(), conn, ctx, state)

    assert matches == []
    assert mock_extract.call_count == 25


# --- is_duplicate_fb_post_id -------------------------------------------------


def test_is_duplicate_fb_post_id_false_when_new():
    state = _make_state()
    assert is_duplicate_fb_post_id("123", state) is False


def test_is_duplicate_fb_post_id_true_when_in_db():
    state = _make_state(existing_fb_post_ids={"123"})
    assert is_duplicate_fb_post_id("123", state) is True


def test_is_duplicate_fb_post_id_true_when_seen_this_cycle():
    state = _make_state(seen_fb_post_ids_this_cycle={"123"})
    assert is_duplicate_fb_post_id("123", state) is True


def test_is_duplicate_fb_post_id_false_when_none():
    state = _make_state(existing_fb_post_ids={"123"})
    assert is_duplicate_fb_post_id(None, state) is False


# --- check_duplicate_signature ----------------------------------------------


def test_check_duplicate_signature_new_signature_returns_none():
    state = _make_state()
    metrics = {"skipped_seen": 0}
    assert check_duplicate_signature("sig-1", state, metrics) is None
    assert metrics["skipped_seen"] == 0


def test_check_duplicate_signature_in_db_increments_skipped_seen():
    state = _make_state(existing_signatures={"sig-1"})
    metrics = {"skipped_seen": 0}
    assert check_duplicate_signature("sig-1", state, metrics) == "Duplicate Signature"
    assert metrics["skipped_seen"] == 1


def test_check_duplicate_signature_seen_this_cycle_does_not_increment_skipped_seen():
    state = _make_state(seen_signatures_this_cycle={"sig-1"})
    metrics = {"skipped_seen": 0}
    assert check_duplicate_signature("sig-1", state, metrics) == "Duplicate in cycle"
    assert metrics["skipped_seen"] == 0


# --- evaluate_text_match ------------------------------------------------------


def test_evaluate_text_match_no_keywords_matched():
    result = evaluate_text_match("just saying hello", ["treadmill"], [], [])
    assert result.matched_keyword is None
    assert result.skip_reason is None


def test_evaluate_text_match_matched_keyword():
    result = evaluate_text_match("free treadmill available", ["treadmill"], [], [])
    assert result.matched_keyword == "treadmill"
    assert result.skip_reason is None


@pytest.mark.parametrize(
    ("body", "keywords", "expected"),
    [
        ("Free table", ["table", "tables"], "table"),
        ("Two tables available", ["table", "tables"], "tables"),
        ("Free: table!", ["table"], "table"),
        ("FREE TABLE", ["table"], "table"),
        ("ta\u200bble available", ["table"], "table"),
        ("tabletop game", ["table"], None),
        ("chairs only", ["table", "tables"], None),
    ],
)
def test_evaluate_text_match_normalizes_exact_keywords(body, keywords, expected):
    result = evaluate_text_match(body, keywords, [], [])
    assert result.matched_keyword == expected


def test_matching_rules_fingerprint_changes_for_filters():
    from scraper.matching_rules import matching_rules_fingerprint

    base = matching_rules_fingerprint(["table"], [], [], vision_on_text_miss=True)
    with_exclude = matching_rules_fingerprint(["table"], ["sold"], [], vision_on_text_miss=True)
    with_required = matching_rules_fingerprint(["table"], [], ["free"], vision_on_text_miss=True)
    same_sorted = matching_rules_fingerprint([" table "], [], [], vision_on_text_miss=True)

    assert base == same_sorted
    assert base != with_exclude
    assert base != with_required


def test_evaluate_text_match_excluded_keyword():
    result = evaluate_text_match("treadmill wanted please", ["treadmill"], ["wanted"], [])
    assert result.matched_keyword is None
    assert "excluded" in result.skip_reason


def test_evaluate_text_match_freecycle_classification_populated():
    result = evaluate_text_match("Free treadmill, still available, first come first served", ["treadmill"], [], [])
    assert result.freecycle is not None
    assert result.freecycle["post_type"] in {"offer", "unknown", "curb_alert", "wanted"}
    assert result.freecycle_error is None


def test_evaluate_text_match_freecycle_error_is_captured_not_raised():
    boom = ValueError("boom")
    with patch("scraper.scrape_phases.classify_freecycle_post", side_effect=boom):
        result = evaluate_text_match("free treadmill", ["treadmill"], [], [])
    assert result.matched_keyword == "treadmill"
    assert result.freecycle is None
    assert result.freecycle_error is boom


def test_evaluate_text_match_empty_body_skips_freecycle():
    result = evaluate_text_match("", ["treadmill"], [], [])
    assert result.freecycle is None
    assert result.freecycle_error is None


# --- extract_candidate --------------------------------------------------------


@patch("scraper.scrape_phases.scr.extract_post_from_container")
@patch("scraper.scrape_phases.scr.expand_post_text", return_value=0)
@patch("scraper.scrape_phases.scr.make_container_identity", return_value={})
def test_extract_candidate_happy_path_six_tuple(mock_identity, mock_expand, mock_extract):
    container = MagicMock(name="container")
    mock_extract.return_value = ("Alice", "1 hour ago", "free chair", MagicMock(), ["img1"], "111")

    candidate = extract_candidate(MagicMock(), container, 0, {"extract_success": 0})

    assert isinstance(candidate, ScrapedCandidate)
    assert candidate.author == "Alice"
    assert candidate.fb_post_time == "1 hour ago"
    assert candidate.body == "free chair"
    assert candidate.image_urls == ["img1"]
    assert candidate.fb_post_id == "111"
    assert candidate.candidate_url is None
    assert candidate.element is container


@patch("scraper.scrape_phases.scr.extract_post_from_container")
@patch("scraper.scrape_phases.scr.expand_post_text", return_value=0)
@patch("scraper.scrape_phases.scr.make_container_identity", return_value={})
def test_extract_candidate_seven_tuple_includes_candidate_url(mock_identity, mock_expand, mock_extract):
    container = MagicMock(name="container")
    mock_extract.return_value = (
        "Bob",
        "2 hours ago",
        "free couch",
        MagicMock(),
        [],
        "222",
        "https://m.facebook.com/groups/test/permalink/222",
    )

    candidate = extract_candidate(MagicMock(), container, 0, {"extract_success": 0})

    assert candidate.candidate_url == "https://m.facebook.com/groups/test/permalink/222"


@patch("scraper.scrape_phases.scr.make_container_identity", side_effect=StaleElementReferenceException())
def test_extract_candidate_stale_identity_returns_none_and_increments_metric(mock_identity):
    metrics = {"extract_stale_skips": 0}
    candidate = extract_candidate(MagicMock(), MagicMock(), 0, metrics)
    assert candidate is None
    assert metrics["extract_stale_skips"] == 1


@patch("scraper.scrape_phases.scr.extract_post_from_container", return_value=None)
@patch("scraper.scrape_phases.scr.expand_post_text", return_value=0)
@patch("scraper.scrape_phases.scr.make_container_identity", return_value={})
def test_extract_candidate_no_content_returns_none(mock_identity, mock_expand, mock_extract):
    container = MagicMock()
    container.get_attribute.return_value = ""
    metrics = {"extract_no_content_skips": 0}

    candidate = extract_candidate(MagicMock(), container, 0, metrics)

    assert candidate is None
    assert metrics["extract_no_content_skips"] == 1


@patch("scraper.scrape_phases.scr.extract_post_from_container")
@patch("scraper.scrape_phases.scr.expand_post_text", return_value=0)
@patch("scraper.scrape_phases.scr.make_container_identity", return_value={})
def test_extract_candidate_malformed_tuple_raises_instead_of_swallowing(mock_identity, mock_expand, mock_extract):
    """A malformed extraction result must raise (not return None), so the
    caller's per-candidate exception handler can attribute the failure to
    *this* candidate rather than silently skipping it as if nothing
    happened (see the stale-locals regression test in test_scrape_lifecycle.py)."""
    mock_extract.return_value = ("Bob", "2 hours ago", "malformed")  # 3-tuple

    try:
        extract_candidate(MagicMock(), MagicMock(), 0, {"extract_success": 0})
        assert False, "expected a ValueError from the failed unpack"
    except ValueError:
        pass
