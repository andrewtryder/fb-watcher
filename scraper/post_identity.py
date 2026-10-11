# scraper/post_identity.py
"""Post identity, URL canonicalization, and signature normalization.

This module provides focused functions for extracting Facebook post IDs,
canonicalizing URLs, constructing permalinks, and generating stable signatures
for post deduplication. It is completely independent of Selenium.
"""

from __future__ import annotations

import hashlib
import re
import urllib.parse

from scraper.logging import log

POST_ID_RE = re.compile(r"(?:/posts/|/permalink/|/share/[a-z]/|story_fbid=)([a-zA-Z0-9_-]+)")


def extract_post_id(url: str | None) -> str | None:
    """Extract a Facebook post/story/photo ID from a URL."""
    if not url:
        return None
    try:
        # Strip tracking hash if present
        url = url.split("#", 1)[0].strip()
        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        query = parsed.query

        # 1. Check path segments
        segments = [s for s in path.split("/") if s]

        # Check /groups/<group_id>/posts/<post_id> or /groups/<group_id>/permalink/<post_id>
        if len(segments) >= 4 and segments[0] == "groups":
            if segments[2] in ("posts", "permalink"):
                return segments[3]

        # Check /posts/<post_id> or /permalink/<post_id>
        if len(segments) >= 2 and segments[0] in ("posts", "permalink"):
            return segments[1]

        # Check /photos/<post_id> or /videos/<post_id>
        if len(segments) >= 2 and segments[0] in ("photos", "videos"):
            for seg in reversed(segments[1:]):
                if seg.isdigit() or (len(seg) > 5 and re.match(r"^[a-zA-Z0-9_-]+$", seg)):
                    return seg

        # 2. Check query params
        query_params = urllib.parse.parse_qs(query)
        query_keys = ["story_fbid", "fbid", "multi_permalinks", "v", "id"]
        for key in query_keys:
            if key in query_params:
                val = query_params[key][0]
                if val:
                    return val

        # 3. Fallback: regex search on the entire URL
        patterns = [
            r"/posts/([a-zA-Z0-9_-]+)",
            r"/permalink/([a-zA-Z0-9_-]+)",
            r"/photos/([a-zA-Z0-9_-]+)",
            r"/videos/([a-zA-Z0-9_-]+)",
            r"story_fbid=([a-zA-Z0-9_-]+)",
            r"fbid=([a-zA-Z0-9_-]+)",
            r"multi_permalinks=([a-zA-Z0-9_-]+)",
            r"[?&]v=([a-zA-Z0-9_-]+)",
            r"/share/[a-z]/([a-zA-Z0-9_-]+)",
        ]
        for pat in patterns:
            match = re.search(pat, url)
            if match:
                return match.group(1)
    except Exception as e:
        log(f"[url] Error extracting post ID from '{url}': {e}")
    return None


def canonicalize_url(url: str | None) -> str | None:
    """Canonicalize Facebook URLs to strip mutable/tracking parameters.

    - Normalizes hostname to 'www.facebook.com' for consistent DB de-duplication.
    - Keeps only 'story_fbid', 'id', 'fbid' (sorted) for story.php URLs.
    - Strips all query parameters for permalinks, share URLs, posts, etc.
    """
    if not url:
        return None
    url = url.split("#", 1)[0].strip()
    try:
        parsed = urllib.parse.urlparse(url)
        netloc = parsed.netloc.lower()
        if "facebook.com" in netloc:
            parsed = parsed._replace(netloc="www.facebook.com")

        if "story.php" in parsed.path:
            query_params = urllib.parse.parse_qsl(parsed.query)
            keep_params = []
            for k, v in query_params:
                if k in ("story_fbid", "id", "fbid"):
                    keep_params.append((k, v))
            new_query = urllib.parse.urlencode(sorted(keep_params))
            parsed = parsed._replace(query=new_query)
        else:
            parsed = parsed._replace(query="")
        return urllib.parse.urlunparse(parsed)
    except Exception as e:
        log(f"[url] Failed to canonicalize URL '{url}': {e}")
        return url


def construct_group_post_url(group_url: str | None, fb_post_id: str | None) -> str | None:
    """Construct a canonical group post URL given a group URL and a post ID."""
    if not group_url or not fb_post_id:
        return None
    try:
        parsed = urllib.parse.urlparse(group_url)
    except ValueError:
        return None
    if parsed.netloc.lower() not in {"facebook.com", "www.facebook.com", "m.facebook.com"}:
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or parts[0] != "groups":
        return None
    group_slug = urllib.parse.quote(urllib.parse.unquote(parts[1]), safe="")
    post_id = urllib.parse.quote(str(fb_post_id), safe="")
    return f"https://www.facebook.com/groups/{group_slug}/posts/{post_id}/"


def normalize_for_signature(text: str | None) -> str:
    """Collapse whitespace and lowercase text for post signatures."""
    if not text:
        return ""
    return " ".join(text.lower().split())


def normalize_image_url_for_signature(url: str) -> str:
    """Strip query params so expiring CDN tokens don't change the signature."""
    if not url:
        return ""
    try:
        return urllib.parse.urlparse(url).path.rstrip("/")
    except Exception:
        return url.split("?", 1)[0]


def normalize_media_url(url: str | None) -> str:
    """Normalize a media URL for display filtering and cross-card comparison."""
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url.strip())
        host = parsed.netloc.lower()
        path = urllib.parse.unquote(parsed.path).rstrip("/")
        query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        keep = [(k, v) for k, v in query if k in {"stp", "dst-jpg_s", "ccb"}]
        return urllib.parse.urlunparse(("", host, path, "", urllib.parse.urlencode(sorted(keep)), ""))
    except Exception:
        return url.split("?", 1)[0].strip().lower()


def make_post_signature(
    author: str,
    time_text: str,
    body: str,
    image_urls: list[str] | None = None,
    fb_post_id: str | None = None,
) -> str:
    """Generate a stable identity for a feed card.

    Ignores dynamic/relative time updates.
    The time_text parameter is kept for signature compatibility but ignored.
    For image-only posts, uses a hash of the first image URL path to avoid collisions.
    """
    a = normalize_for_signature(author)
    b = normalize_for_signature(body)[:160]  # first ~160 chars is enough
    if fb_post_id:
        return f"{fb_post_id}|{a}|{b}"
    if not b and image_urls:
        stable_url = normalize_image_url_for_signature(image_urls[0])
        img_sig = hashlib.md5(stable_url.encode("utf-8", errors="ignore")).hexdigest()[:16]
        return f"{a}|image_only|{img_sig}"
    return f"{a}|{b}"


def expand_signature_aliases(signature: str) -> set[str]:
    """Return signature plus dedupe aliases (e.g. fb_post_id|author|body -> author|body)."""
    if not signature:
        return set()
    aliases = {signature}
    parts = signature.split("|", 2)
    if len(parts) == 3 and parts[1] != "image_only":
        aliases.add(f"{parts[1]}|{parts[2]}")
    return aliases


__all__ = [
    "POST_ID_RE",
    "extract_post_id",
    "canonicalize_url",
    "construct_group_post_url",
    "normalize_for_signature",
    "normalize_image_url_for_signature",
    "normalize_media_url",
    "make_post_signature",
    "expand_signature_aliases",
]
