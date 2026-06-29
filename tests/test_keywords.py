# tests/test_keywords.py
"""Tests for check_keyword_filters (Part K): negative and required keyword filtering."""
import pytest
from scraper.facebook_parser import check_keyword_filters


KEYWORDS = ["treadmill", "free bike", "stroller"]


def test_basic_match_no_filters():
    matched, skip_reason = check_keyword_filters("Selling my old treadmill", KEYWORDS)
    assert matched == "treadmill"
    assert skip_reason is None


def test_no_match_returns_none():
    matched, skip_reason = check_keyword_filters("Looking for pizza", KEYWORDS)
    assert matched is None
    assert skip_reason is None


def test_exclude_keyword_suppresses_match():
    matched, skip_reason = check_keyword_filters(
        "Treadmill for sale — sold already",
        KEYWORDS,
        exclude_keywords=["sold"],
    )
    assert matched is None
    assert skip_reason is not None
    assert "sold" in skip_reason


def test_exclude_keyword_case_insensitive():
    matched, skip_reason = check_keyword_filters(
        "Treadmill for sale — SOLD",
        KEYWORDS,
        exclude_keywords=["sold"],
    )
    assert matched is None
    assert skip_reason is not None


def test_exclude_keyword_not_present_allows_match():
    matched, skip_reason = check_keyword_filters(
        "Free treadmill in good condition",
        KEYWORDS,
        exclude_keywords=["broken", "parts only"],
    )
    assert matched == "treadmill"
    assert skip_reason is None


def test_required_keyword_present_allows_match():
    matched, skip_reason = check_keyword_filters(
        "Free stroller — great condition, porch pickup",
        KEYWORDS,
        required_keywords=["porch"],
    )
    assert matched == "stroller"
    assert skip_reason is None


def test_required_keyword_absent_suppresses_match():
    matched, skip_reason = check_keyword_filters(
        "Selling stroller, cash only",
        KEYWORDS,
        required_keywords=["free", "pickup"],
    )
    assert matched is None
    assert skip_reason is not None
    assert "required" in skip_reason.lower()


def test_both_exclude_and_required_exclude_wins():
    """If exclude keyword matches, it should block before checking required."""
    matched, skip_reason = check_keyword_filters(
        "Free treadmill — sold, porch pickup",
        KEYWORDS,
        exclude_keywords=["sold"],
        required_keywords=["porch"],
    )
    assert matched is None
    assert skip_reason is not None
    assert "sold" in skip_reason


def test_empty_exclude_and_required_behave_like_no_filters():
    matched, skip_reason = check_keyword_filters(
        "Treadmill available",
        KEYWORDS,
        exclude_keywords=[],
        required_keywords=[],
    )
    assert matched == "treadmill"
    assert skip_reason is None


def test_none_exclude_and_required_behave_like_no_filters():
    matched, skip_reason = check_keyword_filters(
        "Stroller for free",
        KEYWORDS,
        exclude_keywords=None,
        required_keywords=None,
    )
    assert matched is not None
    assert skip_reason is None


def test_empty_body_no_match():
    matched, skip_reason = check_keyword_filters("", KEYWORDS)
    assert matched is None
    assert skip_reason is None
