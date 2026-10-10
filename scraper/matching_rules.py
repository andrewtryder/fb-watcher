# scraper/matching_rules.py
"""Deterministic fingerprinting, keyword filtering, and matching rules."""

from __future__ import annotations

import hashlib
import json
import re

from scraper.freecycle import classify_freecycle_post
from scraper.html_parser import normalize_fb_ui_text
from scraper.scrape_types import TextMatchResult


def _normalize_terms(terms: list[str] | tuple[str, ...] | None) -> list[str]:
    normalized = {str(term).strip().lower() for term in (terms or []) if str(term).strip()}
    return sorted(normalized)


def build_matching_rules_payload(
    include_keywords: list[str] | None,
    exclude_keywords: list[str] | None,
    required_keywords: list[str] | None,
    *,
    vision_on_text_miss: bool,
) -> dict:
    return {
        "include_keywords": _normalize_terms(include_keywords),
        "exclude_keywords": _normalize_terms(exclude_keywords),
        "required_keywords": _normalize_terms(required_keywords),
        "vision_on_text_miss": bool(vision_on_text_miss),
    }


def matching_rules_fingerprint(
    include_keywords: list[str] | None,
    exclude_keywords: list[str] | None,
    required_keywords: list[str] | None,
    *,
    vision_on_text_miss: bool,
) -> str:
    payload = build_matching_rules_payload(
        include_keywords,
        exclude_keywords,
        required_keywords,
        vision_on_text_miss=vision_on_text_miss,
    )
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def find_matching_keyword(text: str | None, keywords: list[str] | None) -> str | None:
    """Find the first matching keyword as an exact word boundary in text."""
    if not text or not keywords:
        return None
    lower_text = text.lower()
    for word in keywords:
        w_clean = word.lower().strip()
        if not w_clean:
            continue
        pattern = r"\b" + re.escape(w_clean) + r"\b"
        if re.search(pattern, lower_text):
            return word
    return None


def find_matching_keyword_in_labels(labels: list[str] | None, keywords: list[str] | None) -> str | None:
    """Find if any keyword is a substring in any of the provided vision labels."""
    if not labels or not keywords:
        return None
    for label in labels:
        label_lower = label.lower()
        for kw in keywords:
            kw_lower = kw.lower().strip()
            if not kw_lower:
                continue
            if kw_lower in label_lower:
                return kw
    return None


def check_keyword_filters(
    body: str | None,
    keywords: list[str] | None,
    exclude_keywords: list[str] | None = None,
    required_keywords: list[str] | None = None,
) -> tuple[str | None, str | None]:
    """Apply include, exclude, and required keyword checks.

    Returns (matched_keyword, skip_reason).
    - If no keyword matches: (None, None)
    - If keyword matches but excluded: (None, "excluded: '<term>'")
    - If keyword matches but required absent: (None, "required keyword not present")
    - If keyword matches and passes all filters: (matched_keyword, None)
    """
    normalized_body = normalize_fb_ui_text(body)
    matched = find_matching_keyword(normalized_body, keywords)
    if not matched:
        return None, None

    # Check exclude keywords
    if exclude_keywords:
        for excl in exclude_keywords:
            excl_clean = excl.strip().lower()
            if not excl_clean:
                continue
            pattern = r"\b" + re.escape(excl_clean) + r"\b"
            if re.search(pattern, normalized_body):
                return None, f"excluded: '{excl_clean}'"

    # Check required keywords
    if required_keywords:
        found_required = False
        for req in required_keywords:
            req_clean = req.strip().lower()
            if not req_clean:
                continue
            pattern = r"\b" + re.escape(req_clean) + r"\b"
            if re.search(pattern, normalized_body):
                found_required = True
                break
        if not found_required:
            return None, "required keyword not present"

    return matched, None


def evaluate_text_match(
    body: str | None,
    db_keywords: list[str],
    exclude_keywords: list[str],
    required_keywords: list[str],
) -> TextMatchResult:
    """Run keyword filtering and Freecycle classification against candidate post body."""
    matched_keyword, skip_reason = check_keyword_filters(
        body,
        db_keywords,
        exclude_keywords=exclude_keywords,
        required_keywords=required_keywords,
    )
    freecycle = None
    freecycle_error = None
    if body:
        try:
            freecycle = classify_freecycle_post(body)
        except Exception as fc_err:
            freecycle_error = fc_err
    return TextMatchResult(
        matched_keyword=matched_keyword,
        skip_reason=skip_reason,
        freecycle=freecycle,
        freecycle_error=freecycle_error,
    )


__all__ = [
    "build_matching_rules_payload",
    "matching_rules_fingerprint",
    "find_matching_keyword",
    "find_matching_keyword_in_labels",
    "check_keyword_filters",
    "evaluate_text_match",
]
