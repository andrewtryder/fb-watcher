# scraper/html_parser.py
"""Pure HTML and text parsing for Facebook post cards.

Performs snapshot-level DOM analysis, author extraction, timestamp cleaning,
body candidate scoring, and text sanitization using BeautifulSoup only.
Contains NO Selenium dependencies.
"""

from __future__ import annotations

import re
from bs4 import BeautifulSoup

from scraper.browser import UI_NOISE_TOKENS
from scraper.media_parser import extract_media_urls_from_html_snapshot
from scraper.post_identity import select_best_permalink

_FREECYCLE_TERMS = [
    "offer",
    "offered",
    "wanted",
    "iso",
    "curb alert",
    "curbside",
    "pickup",
    "porch",
    "free",
    "available",
    "taken",
    "pending",
    "received",
    "found",
    "looking for",
]

_UI_NOISE_BODY_REJECT = [
    "write a comment",
    "view previous comments",
    "view more comments",
    "top contributor",
    "rising contributor",
    "new contributor",
    "comment as",
    "like · reply",
    "reply",
    "see translation",
]


def _is_ignorable_time_char(ch: str) -> bool:
    """Return True if a character is invisible / zero-width formatting in FB timestamps."""
    codepoint = ord(ch)
    if codepoint in {
        0x200B,  # zero-width space
        0x200C,  # zero-width non-joiner
        0x200D,  # zero-width joiner
        0x200E,  # left-to-right mark
        0x200F,  # right-to-left mark
        0xFEFF,  # byte-order mark / zero-width no-break space
    }:
        return True
    return 0xE000 <= codepoint <= 0xF8FF or 0xF0000 <= codepoint <= 0xFFFFD or 0x100000 <= codepoint <= 0x10FFFD


def clean_time(text: str | None) -> str:
    """Normalize relative or absolute post timestamps from Facebook."""
    if not text:
        return ""
    cleaned = "".join("" if _is_ignorable_time_char(ch) else ch for ch in text)
    cleaned = re.sub(r"[\u00b7\u2022\u2027\u25aa\u25cf\u2009]", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""

    compact_ago = re.search(r"\b(\d+)\s*([smhdw])\s+ago\b", cleaned, re.IGNORECASE)
    if compact_ago:
        return f"{compact_ago.group(1)}{compact_ago.group(2).lower()} ago"

    compact = re.search(r"\b(\d+)\s*([smhdw])\b", cleaned, re.IGNORECASE)
    if compact:
        return f"{compact.group(1)}{compact.group(2).lower()}"

    relative = re.search(
        r"\b\d+\s+(?:sec|secs|second|seconds|min|mins|minute|minutes|hr|hrs|hour|hours|day|days|wk|wks|week|weeks)\s+ago\b",
        cleaned,
        re.IGNORECASE,
    )
    if relative:
        return relative.group(0)

    named_time = re.search(
        r"\b(?:just now|today\s+at\s+.+|yesterday\s+at\s+.+|"
        r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)[a-z]*(?:,\s+.+)?\s+at\s+.+|"
        r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d+(?:,\s+\d+)?\s+at\s+.+)\b",
        cleaned,
        re.IGNORECASE,
    )
    if named_time:
        return named_time.group(0).strip()

    return cleaned


def clean_body(text: str | None) -> str:
    """Collapse all whitespace sequences in a post body to single spaces."""
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", text)
    return cleaned.strip()


def normalize_fb_ui_text(text: str | None) -> str:
    """Normalize FB UI text by stripping invisible zero-width chars and bullet separators."""
    if not text:
        return ""
    text = re.sub(r"[\u200b-\u200d\u200e\u200f\ufeff]", "", text)
    text = re.sub(r"[\u00b7\u2022\u2027\u25aa\u25cf\u2009]", " ", text)
    text = text.lower().strip()
    return " ".join(text.split())


def looks_like_timestamp_only(text: str | None) -> bool:
    """Return True if text consists exclusively of timestamp or relative time strings."""
    if not text:
        return False
    cleaned = normalize_fb_ui_text(text)
    if not cleaned:
        return False

    if re.match(r"^\d+[smhdw]$", cleaned):
        return True

    patterns = [
        r"^\d+\s+(?:sec|second|min|minute|hr|hour|day|wk|week)s?\s+ago$",
        r"^yesterday\s+at\s+.*$",
        r"^today\s+at\s+.*$",
        r"^just\s+now$",
        r"^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d+\s+at\s+.*$",
        r"^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)[a-z]*\s+at\s+.*$",
        r"^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)[a-z]*,\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d+,\s+\d+\s+at\s+.*$",
    ]
    for pat in patterns:
        if re.match(pat, cleaned):
            return True

    return False


def is_valid_post_body_candidate(text: str | None, *, author: str = "", fb_post_time: str = "") -> bool:
    """Validate whether candidate text qualifies as actual post body content."""
    if not text:
        return False

    cleaned = normalize_fb_ui_text(text)
    if not cleaned:
        return False

    norm_author = normalize_fb_ui_text(author)
    norm_time = normalize_fb_ui_text(fb_post_time)

    # 1. Reject if equals normalized author or timestamp
    if cleaned == norm_author or cleaned == norm_time:
        return False

    # 2. Reject if looks like timestamp only
    if looks_like_timestamp_only(text):
        return False

    # 3. Reject UI-only fragments
    ui_noise_rejects = {
        "like",
        "comment",
        "share",
        "write a comment",
        "view previous comments",
        "view more comments",
        "top contributor",
        "rising contributor",
        "new contributor",
        "comment as",
        "like · reply",
        "reply",
        "see translation",
        "see more",
        "show more",
        "more",
        "active",
        "join group",
        "joined",
        "invite",
        "about",
        "discussion",
        "featured",
        "topics",
        "members",
        "events",
        "media",
        "files",
        "search this group",
        "reel",
        "reels",
        "video",
        "photos",
        "about this group",
        "public group",
        "private group",
        "visible",
        "invisible",
    }
    if cleaned in ui_noise_rejects:
        return False

    # 4. Short fragments (e.g. < 5 characters after cleaning)
    if len(cleaned) < 5:
        short_whitelist = {"taken", "done", "iso", "free", "curb", "avail"}
        if not any(w in cleaned for w in short_whitelist):
            return False

    return True


def _score_body_text_candidate(node, author: str, fb_post_time: str = "") -> int:
    """Score a BeautifulSoup tag as a body text candidate.

    Returns -999 to reject outright, otherwise a positive/negative score.
    Higher score = more likely to be the actual post body.
    """
    txt = node.get_text().strip()
    lower = txt.lower()

    if not is_valid_post_body_candidate(txt, author=author, fb_post_time=fb_post_time):
        return -999

    if node.find_parent(["button", "a"]):
        return -999
    for noise in _UI_NOISE_BODY_REJECT:
        if noise in lower:
            return -999
    if any(tok in lower for tok in UI_NOISE_TOKENS) and len(txt) < 60:
        return -999

    score = 0

    # Structural rewards — check node itself AND its ancestor chain
    nodes_to_check = [node] + list(node.parents)
    for check_node in nodes_to_check:
        node_attrs = check_node.attrs if hasattr(check_node, "attrs") else {}
        if node_attrs.get("data-ad-preview") == "message":
            score += 30
            break
    for check_node in nodes_to_check:
        node_attrs = check_node.attrs if hasattr(check_node, "attrs") else {}
        if node_attrs.get("data-ad-rendering-role") == "story_message":
            score += 30
            break
    for check_node in nodes_to_check:
        node_attrs = check_node.attrs if hasattr(check_node, "attrs") else {}
        if node_attrs.get("data-ad-comet-preview") == "message":
            score += 25
            break

    # Freecycle term rewards
    freecycle_hits = sum(1 for term in _FREECYCLE_TERMS if term in lower)
    score += min(freecycle_hits * 5, 20)

    # Multiline reward
    if "\n" in txt:
        score += 5

    # Length reward
    if len(txt) > 30:
        score += 3

    return score


def _extract_post_from_html_snapshot(html: str) -> tuple[str, str, str, list[str], str | None, str | None]:
    """Extract post fields from an HTML snapshot string.

    Returns:
        (author, fb_post_time, body, image_urls, fb_post_id, candidate_url)
    """
    soup = BeautifulSoup(html, "html.parser")

    # 1. Author
    author = ""
    author_selectors = [
        "h2 a[role='link'] strong",
        "h2 strong",
        "h3 strong",
        "a[href*='/user/'] span",
        "a[href*='/profile.php'] span",
        "span.f2.a",
    ]
    for sel in author_selectors:
        found = soup.select_one(sel)
        if found:
            author = found.get_text().strip()
            if author:
                break

    # 2. Timestamp/time text
    fb_post_time_raw = ""
    abbr = soup.find("abbr")
    if abbr and abbr.get("title"):
        fb_post_time_raw = abbr.get("title").strip()

    if not fb_post_time_raw:
        for span in soup.select("span.f5"):
            txt = span.get_text().strip()
            lower = txt.lower()
            if any(ch in txt for ch in "hmdw") or "yesterday" in lower or " at " in lower:
                if not any(tok in lower for tok in UI_NOISE_TOKENS):
                    fb_post_time_raw = txt
                    break

    if not fb_post_time_raw:
        for element in soup.find_all(attrs={"aria-label": True}):
            aria = element["aria-label"].strip()
            if not aria:
                continue
            m = re.search(
                r"(\d+\s+(?:second|minute|hour|day|week)s?\s+ago|yesterday\s+at\s+[\d:apm ]+)",
                aria,
                re.IGNORECASE,
            )
            if m:
                fb_post_time_raw = m.group(1)
                break

    fb_post_time = clean_time(fb_post_time_raw)

    # 3. Body text — scored candidates
    body_raw = ""
    body_candidates: list[tuple[int, str]] = []

    body_selectors = [
        "div[data-ad-rendering-role='story_message']",
        "div[data-ad-preview='message']",
        "div[data-ad-comet-preview='message']",
    ]
    for sel in body_selectors:
        for node in soup.select(sel):
            txt = node.get_text().strip()
            if not txt:
                continue
            score = _score_body_text_candidate(node, author, fb_post_time)
            if score != -999:
                body_candidates.append((score, txt))

    for div in soup.find_all("div"):
        classes = div.get("class", [])
        if classes and any("native-text" in c for c in classes):
            score = _score_body_text_candidate(div, author, fb_post_time)
            if score != -999:
                body_candidates.append((score, div.get_text().strip()))

    for div in soup.select("div[dir='auto']"):
        score = _score_body_text_candidate(div, author, fb_post_time)
        if score != -999:
            body_candidates.append((score, div.get_text().strip()))

    if body_candidates:
        body_candidates.sort(key=lambda t: (t[0], len(t[1])), reverse=True)
        best_score, best_text = body_candidates[0]
        if best_score > 0 or best_text:
            body_raw = best_text

    body = clean_body(body_raw)
    if not is_valid_post_body_candidate(body, author=author, fb_post_time=fb_post_time):
        body = ""

    # 4. Image URLs — structurally selected post media only.
    image_urls = extract_media_urls_from_html_snapshot(html)

    # 5. Candidate post ID + candidate permalink URL
    # Prefer timestamp/time anchors that identify the post, then other post-shaped links.
    # Reject group homepages, profile links, and other non-post identities.
    timestamp_hrefs: list[str] = []
    all_hrefs: list[str] = []
    anchor_selectors = [
        "a[href*='/permalink/']",
        "a[href*='/posts/']",
        "a[href*='story.php']",
        "a[href*='/share/']",
        "a[href*='photo.php']",
        "a[href*='/photos/']",
        "a[href*='/videos/']",
    ]
    for sel in anchor_selectors:
        for a in soup.select(sel):
            href = a.get("href")
            if not href:
                continue
            all_hrefs.append(href)
            anchor_text = (a.get_text() or "").strip().lower()
            aria = (a.get("aria-label") or "").strip().lower()
            has_time_child = bool(
                a.find("abbr") or a.find(attrs={"aria-label": re.compile(r"ago|yesterday|minute|hour|day|week", re.I)})
            )
            looks_like_time = bool(
                re.search(r"\b\d+\s*[smhdw]\b", anchor_text)
                or "ago" in anchor_text
                or "yesterday" in anchor_text
                or re.search(r"ago|yesterday|minute|hour|day|week", aria)
                or has_time_child
            )
            if looks_like_time:
                timestamp_hrefs.append(href)

    candidate_url, fb_post_id, _source = select_best_permalink(
        all_hrefs,
        preferred_hrefs=timestamp_hrefs,
    )

    return author, fb_post_time, body, image_urls, fb_post_id, candidate_url


__all__ = [
    "_FREECYCLE_TERMS",
    "_UI_NOISE_BODY_REJECT",
    "_is_ignorable_time_char",
    "clean_time",
    "clean_body",
    "normalize_fb_ui_text",
    "looks_like_timestamp_only",
    "is_valid_post_body_candidate",
    "_score_body_text_candidate",
    "_extract_post_from_html_snapshot",
]
