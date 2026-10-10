# scraper/media_parser.py
"""Image and media extraction, classification, and filtering for Facebook posts.

Provides functions to identify story photos, filter out avatars/icons/emojis,
and suppress repeated cross-card media.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from bs4 import BeautifulSoup

from scraper.post_identity import normalize_media_url


def _is_avatar_image(img_tag) -> bool:
    """Return True if a BeautifulSoup img tag looks like a profile avatar."""
    alt = (img_tag.get("alt") or "").lower()
    if "profile picture" in alt or "avatar" in alt:
        return True
    data_perflog = (img_tag.get("data-imgperflogname") or "").lower()
    if "profile" in data_perflog or "avatar" in data_perflog:
        return True
    src = (img_tag.get("src") or "").lower()
    # Thumbnail-size CDN pattern: p50x50, p40x40, etc.
    if re.search(r"/p[0-9]{2,3}x[0-9]{2,3}/", src):
        return True
    if any(token in src for token in ("/profilepic/", "profile_pic", "scontent")) and re.search(r"[?&]stp=cp", src):
        return True
    return False


def _anchor_points_to_profile(anchor) -> bool:
    href = (anchor.get("href") or "").lower()
    if not href:
        return False
    try:
        parsed = urllib.parse.urlparse(href)
        path = parsed.path.lower()
        query = urllib.parse.parse_qs(parsed.query)
    except Exception:
        path = href
        query = {}
    return (
        "profile.php" in href
        or "/user/" in path
        or "/people/" in path
        or ("id" in query and "story_fbid" not in query and "/groups/" not in path)
    )


def _is_facebook_ui_image_url(src: str) -> bool:
    lower = (src or "").lower()
    return (
        not lower
        or "emoji.php" in lower
        or lower.startswith("data:image/svg+xml")
        or "/rsrc.php/" in lower
        or "static.xx.fbcdn.net/rsrc" in lower
        or "/reactions/" in lower
        or "/stickers/" in lower
        or "badge" in lower
        or "icon" in lower
    )


def _has_story_photo_evidence(img_tag) -> bool:
    data_perflog = (img_tag.get("data-imgperflogname") or "").lower()
    if "mediagridphoto" in data_perflog or "storyphoto" in data_perflog:
        return True
    for node in [img_tag, *list(img_tag.parents)]:
        attrs = node.attrs if hasattr(node, "attrs") else {}
        attr_text = " ".join(
            str(v).lower() if not isinstance(v, list) else " ".join(str(x).lower() for x in v) for v in attrs.values()
        )
        if any(token in attr_text for token in ("mediagridphoto", "storyphoto", "media_grid", "photo_image")):
            return True
        if node.name == "a":
            href = (node.get("href") or "").lower()
            if any(token in href for token in ("/photo/", "/photos/", "photo.php", "fbid=")):
                return True
    return False


def _img_inside_story_area(img_tag) -> bool:
    if _has_story_photo_evidence(img_tag):
        return True
    src = (img_tag.get("src") or "").lower()
    if any(token in src for token in ("/photos/", "photo.php", "fbid=")):
        return True
    try:
        w = int(img_tag.get("width", "0"))
        h = int(img_tag.get("height", "0"))
    except ValueError:
        w = h = 0
    if w >= 300 and h >= 200 and not _is_avatar_image(img_tag):
        return True
    for node in img_tag.parents:
        attrs = node.attrs if hasattr(node, "attrs") else {}
        if attrs.get("data-ad-rendering-role") == "story_message":
            return True
        attr_text = " ".join(
            str(v).lower() if not isinstance(v, list) else " ".join(str(x).lower() for x in v) for v in attrs.values()
        )
        if any(token in attr_text for token in ("story", "media", "photo", "feed_subtitle")):
            return True
    return False


def _candidate_media_from_soup(soup: BeautifulSoup) -> list[tuple[str, bool]]:
    candidates: list[tuple[str, bool]] = []
    for img in soup.find_all("img"):
        src = img.get("src")
        if not src or _is_facebook_ui_image_url(src):
            continue
        if _is_avatar_image(img):
            continue
        if any(_anchor_points_to_profile(parent) for parent in img.parents if getattr(parent, "name", None) == "a"):
            continue
        strong = _has_story_photo_evidence(img)
        if not strong and not _img_inside_story_area(img):
            continue
        try:
            w = int(img.get("width", "0"))
            h = int(img.get("height", "0"))
        except ValueError:
            w = h = 0
        if not strong and w and h and (w < 80 or h < 80):
            continue
        candidates.append((src, strong))
    return candidates


def filter_display_media_urls(image_urls, author: str | None = None, *, limit: int = 10) -> list[str]:
    """Filter stored media URLs for display without mutating existing rows."""
    if not image_urls:
        return []
    if isinstance(image_urls, str):
        try:
            parsed = json.loads(image_urls)
            image_urls = parsed if isinstance(parsed, list) else []
        except Exception:
            image_urls = []

    author_lower = (author or "").strip().lower()
    filtered: list[str] = []
    seen: set[str] = set()
    for raw in image_urls:
        if not isinstance(raw, str):
            continue
        lower = raw.lower()
        norm = normalize_media_url(raw)
        if not norm or norm in seen:
            continue
        if _is_facebook_ui_image_url(raw):
            continue
        if re.search(r"/p[0-9]{2,3}x[0-9]{2,3}/", lower):
            continue
        if any(token in lower for token in ("avatar", "profilepic", "profile_pic", "/profile/")):
            continue
        if author_lower and author_lower in lower:
            continue
        seen.add(norm)
        filtered.append(raw)
        if len(filtered) >= limit:
            break
    return filtered


def extract_media_urls_from_html_snapshot(html: str, *, limit: int = 10) -> list[str]:
    """Extract structurally selected post media URLs from an HTML snapshot."""
    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    ordered: list[str] = []
    candidates = _candidate_media_from_soup(soup)
    candidates.sort(key=lambda item: (not item[1], normalize_media_url(item[0])))
    for src, _strong in candidates:
        norm = normalize_media_url(src)
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(src)
        if len(ordered) >= limit:
            break
    return ordered


def suppress_repeated_media_urls(card_media: list[tuple[list[str], set[str]]]) -> list[list[str]]:
    """Drop media URLs repeated across cards unless that URL had strong story-photo evidence."""
    counts: dict[str, int] = {}
    for urls, _strong in card_media:
        for url in {normalize_media_url(u) for u in urls if u}:
            counts[url] = counts.get(url, 0) + 1

    cleaned: list[list[str]] = []
    for urls, strong_norms in card_media:
        out: list[str] = []
        seen: set[str] = set()
        for url in urls:
            norm = normalize_media_url(url)
            if not norm or norm in seen:
                continue
            if counts.get(norm, 0) > 1 and norm not in strong_norms:
                continue
            seen.add(norm)
            out.append(url)
            if len(out) >= 10:
                break
        cleaned.append(out)
    return cleaned


def repeated_weak_media_norms_from_html_snapshots(html_snapshots: list[str]) -> set[str]:
    """Identify normalized media URLs that appear across multiple snapshots without strong evidence."""
    counts: dict[str, int] = {}
    strong_norms: set[str] = set()
    for html in html_snapshots:
        soup = BeautifulSoup(html, "html.parser")
        seen_in_card: set[str] = set()
        for url, strong in _candidate_media_from_soup(soup):
            norm = normalize_media_url(url)
            if not norm:
                continue
            if strong:
                strong_norms.add(norm)
            seen_in_card.add(norm)
        for norm in seen_in_card:
            counts[norm] = counts.get(norm, 0) + 1
    return {norm for norm, count in counts.items() if count > 1 and norm not in strong_norms}


def suppress_repeated_weak_media_urls(image_urls: list[str], repeated_weak_norms: set[str]) -> list[str]:
    """Filter out repeated weak media URLs from a post's image list."""
    if not image_urls or not repeated_weak_norms:
        return image_urls
    return [url for url in image_urls if normalize_media_url(url) not in repeated_weak_norms]


def _is_avatar_img_element(img_elem) -> bool:
    """Return True if a Selenium img WebElement looks like a profile avatar."""
    try:
        alt = (img_elem.get_attribute("alt") or "").lower()
        if "profile picture" in alt or "avatar" in alt:
            return True
        data_perflog = (img_elem.get_attribute("data-imgperflogname") or "").lower()
        if "profile" in data_perflog or "avatar" in data_perflog:
            return True
        src = (img_elem.get_attribute("src") or "").lower()
        if re.search(r"/p[0-9]{2,3}x[0-9]{2,3}/", src):
            return True
        if any(token in src for token in ("avatar", "profilepic", "profile_pic")):
            return True
    except Exception:
        pass
    return False


__all__ = [
    "_is_avatar_image",
    "_anchor_points_to_profile",
    "_is_facebook_ui_image_url",
    "_has_story_photo_evidence",
    "_img_inside_story_area",
    "_candidate_media_from_soup",
    "filter_display_media_urls",
    "extract_media_urls_from_html_snapshot",
    "suppress_repeated_media_urls",
    "repeated_weak_media_norms_from_html_snapshots",
    "suppress_repeated_weak_media_urls",
    "_is_avatar_img_element",
]
