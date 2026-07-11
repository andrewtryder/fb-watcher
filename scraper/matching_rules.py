"""Deterministic fingerprinting for match-affecting configuration."""
from __future__ import annotations

import hashlib
import json


def _normalize_terms(terms: list[str] | tuple[str, ...] | None) -> list[str]:
    normalized = {
        str(term).strip().lower()
        for term in (terms or [])
        if str(term).strip()
    }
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
