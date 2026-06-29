# scraper/freecycle.py
"""
Freecycle / buy-nothing post classification.

`classify_freecycle_post(text)` returns a dict with:
  - post_type: "offer" | "wanted" | "curb_alert" | "unknown"
  - availability_status: "available" | "taken" | "pending" | "received" | "unknown"
  - confidence: "high" | "medium" | "low"
  - matched_terms: list of matched terms that contributed
"""
import re
from typing import Any

# ---------------------------------------------------------------------------
# Term tables
# ---------------------------------------------------------------------------

_OFFER_TERMS = [
    r"\boffer(?:ing|ed)?\b",
    r"\bfree\b",
    r"\bgiving\s+away\b",
    r"\bfor\s+free\b",
    r"\bup\s+for\s+grabs\b",
]

_CURB_ALERT_TERMS = [
    r"\bcurb\s+alert\b",
    r"\bcurbside\b",
    r"\bset\s+out\s+front\b",
    r"\bout\s+front\b",
    r"\bon\s+the\s+curb\b",
    r"\bporch\s+pick\s*up\b",
    r"\bporch\s+pick\b",
]

_WANTED_TERMS = [
    r"\bwanted\b",
    r"\biso\b",           # In Search Of
    r"\blooking\s+for\b",
    r"\bseeking\b",
    r"\bin\s+search\s+of\b",
    r"\bneed(?:ed|ing)?\b",
]

_TAKEN_TERMS = [
    r"\btaken\b",
    r"\bgone\b",
    r"\bclaimed\b",
    r"\bno\s+longer\s+available\b",
    r"\balready\s+claimed\b",
    r"\balready\s+gone\b",
]

_PENDING_TERMS = [
    r"\bpending\b",
    r"\bpick\s*up\s+pending\b",
    r"\bawaiting\s+pick\s*up\b",
    r"\bpending\s+pick\s*up\b",
]

_RECEIVED_TERMS = [
    r"\breceived\b",
    r"\bfound\s+a\s+home\b",
    r"\bpicked\s+up\b",
    r"\bdone\b",
    r"\bclosed\b",
]


def _match_terms(text: str, patterns: list[str]) -> list[str]:
    matches = []
    for pattern in patterns:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            matches.append(m.group(0).strip())
    return matches


def classify_freecycle_post(text: str) -> dict[str, Any]:
    """
    Classify a Freecycle / buy-nothing post.

    Returns:
        {
          "post_type": "offer" | "curb_alert" | "wanted" | "unknown",
          "availability_status": "available" | "taken" | "pending" | "received" | "unknown",
          "confidence": "high" | "medium" | "low",
          "matched_terms": [...]
        }
    """
    if not text or not text.strip():
        return {
            "post_type": "unknown",
            "availability_status": "unknown",
            "confidence": "low",
            "matched_terms": [],
        }

    matched_terms: list[str] = []
    post_type = "unknown"
    availability_status = "unknown"

    # --- Post type classification ---
    curb_matches = _match_terms(text, _CURB_ALERT_TERMS)
    offer_matches = _match_terms(text, _OFFER_TERMS)
    wanted_matches = _match_terms(text, _WANTED_TERMS)

    if curb_matches:
        post_type = "curb_alert"
        matched_terms.extend(curb_matches)
        # Curb alerts are also offers
        matched_terms.extend(offer_matches)
    elif offer_matches:
        post_type = "offer"
        matched_terms.extend(offer_matches)
    elif wanted_matches:
        post_type = "wanted"
        matched_terms.extend(wanted_matches)

    # --- Availability status ---
    taken_matches = _match_terms(text, _TAKEN_TERMS)
    pending_matches = _match_terms(text, _PENDING_TERMS)
    received_matches = _match_terms(text, _RECEIVED_TERMS)

    if taken_matches:
        availability_status = "taken"
        matched_terms.extend(taken_matches)
    elif received_matches:
        availability_status = "received"
        matched_terms.extend(received_matches)
    elif pending_matches:
        availability_status = "pending"
        matched_terms.extend(pending_matches)
    elif post_type in ("offer", "curb_alert"):
        availability_status = "available"

    # --- Confidence ---
    total_matches = len(set(matched_terms))
    if post_type != "unknown" and availability_status != "unknown":
        confidence = "high" if total_matches >= 2 else "medium"
    elif post_type != "unknown" or availability_status != "unknown":
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "post_type": post_type,
        "availability_status": availability_status,
        "confidence": confidence,
        "matched_terms": list(dict.fromkeys(matched_terms)),  # dedupe, preserve order
    }
