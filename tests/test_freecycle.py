# tests/test_freecycle.py
"""Tests for the Freecycle post classifier."""
import pytest
from scraper.freecycle import classify_freecycle_post


def test_offer_basic():
    result = classify_freecycle_post("Free couch available — free pickup in Plaistow")
    assert result["post_type"] == "offer"
    assert result["availability_status"] == "available"
    assert result["confidence"] in ("high", "medium")
    assert any("free" in t.lower() for t in result["matched_terms"])


def test_curb_alert():
    result = classify_freecycle_post("Curb alert! Old bookshelf set out front, take it before garbage day")
    assert result["post_type"] == "curb_alert"
    assert result["availability_status"] == "available"


def test_wanted_iso():
    result = classify_freecycle_post("ISO: looking for a toddler bed or crib in good condition")
    assert result["post_type"] == "wanted"
    assert result["availability_status"] == "unknown"


def test_wanted_keyword_alone():
    result = classify_freecycle_post("Wanted: wooden pallet or two")
    assert result["post_type"] == "wanted"


def test_taken_status():
    result = classify_freecycle_post("Offer: baby clothes (TAKEN)")
    assert result["post_type"] == "offer"
    assert result["availability_status"] == "taken"


def test_pending_status():
    result = classify_freecycle_post("Free bikes — pick up pending for the blue one, red still available")
    assert result["post_type"] == "offer"
    assert result["availability_status"] == "pending"


def test_received_status():
    result = classify_freecycle_post("Found a new home for the sofa — received by a neighbor!")
    # post_type may be unknown or offer, but availability should reflect received
    assert result["availability_status"] == "received"


def test_gone():
    result = classify_freecycle_post("Thanks everyone, this is now gone.")
    assert result["availability_status"] == "taken"


def test_unknown_text():
    result = classify_freecycle_post("Has anyone been to the new pizza place on Main St?")
    assert result["post_type"] == "unknown"
    assert result["availability_status"] == "unknown"
    assert result["confidence"] == "low"


def test_empty_text():
    result = classify_freecycle_post("")
    assert result["post_type"] == "unknown"
    assert result["confidence"] == "low"


def test_none_text():
    result = classify_freecycle_post(None)
    assert result["post_type"] == "unknown"


def test_matched_terms_deduplicated():
    result = classify_freecycle_post("free free free curb alert")
    # matched_terms should not contain duplicates
    assert len(result["matched_terms"]) == len(set(result["matched_terms"]))


def test_giving_away():
    result = classify_freecycle_post("Giving away a working treadmill, must pick up")
    assert result["post_type"] == "offer"
