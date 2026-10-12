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

_FACEBOOK_HOSTS = frozenset({"facebook.com", "www.facebook.com", "m.facebook.com", "mbasic.facebook.com"})
_POST_PATH_MARKERS = ("/posts/", "/permalink/", "/share/")
# Pure numeric Facebook IDs may be short in fixtures; mixed IDs need a bit more entropy.
_RELIABLE_NUMERIC_POST_ID_RE = re.compile(r"^\d{1,64}$")
_RELIABLE_POST_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,64}$")


def _hostname(url_or_host: str | None) -> str | None:
    """Extract a lowercased hostname (no port/userinfo) from a URL or bare host."""
    if not url_or_host:
        return None
    raw = url_or_host.split("#", 1)[0].strip()
    if not raw:
        return None
    if "://" in raw or raw.startswith("//"):
        host = urllib.parse.urlparse(raw if "://" in raw else f"https:{raw}").netloc.lower()
    else:
        # Bare host or relative path
        if "/" in raw:
            return None
        host = raw.lower()
    if not host:
        return None
    if "@" in host:
        host = host.rsplit("@", 1)[-1]
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif ":" in host:
        host = host.rsplit(":", 1)[0]
    return host or None


def is_facebook_host(url: str | None) -> bool:
    """True when the URL host is a recognized Facebook domain (not a lookalike)."""
    host = _hostname(url)
    if not host:
        return False
    if host.startswith("www."):
        host = host[4:]
    if host in {"facebook.com", "m.facebook.com", "mbasic.facebook.com"}:
        return True
    # First-party subdomains only (e.g. l.facebook.com). Reject notfacebook.com.
    return host.endswith(".facebook.com") and host.count(".") >= 2


def absolutize_facebook_url(url: str | None) -> str | None:
    """Turn a relative Facebook path into an absolute www.facebook.com URL.

    Absolute non-Facebook URLs are rejected (returns None), so callers cannot
    accidentally rewrite lookalike domains into facebook.com hosts.
    """
    if not url:
        return None
    raw = url.split("#", 1)[0].strip()
    if not raw:
        return None
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urllib.parse.urlparse(raw)
    if not parsed.scheme and not parsed.netloc and raw.startswith("/"):
        return urllib.parse.urljoin("https://www.facebook.com", raw)
    if not parsed.netloc and (raw.startswith("facebook.com/") or raw == "facebook.com"):
        candidate = "https://" + raw
        return candidate if is_facebook_host(candidate) else None
    if parsed.scheme in ("http", "https") and is_facebook_host(raw):
        return raw
    return None


def is_group_homepage_url(url: str | None) -> bool:
    """True for bare group landing pages (no /posts/, /permalink/, etc.)."""
    absolute = absolutize_facebook_url(url)
    if not absolute or not is_facebook_host(absolute):
        return False
    parsed = urllib.parse.urlparse(absolute)
    segments = [s for s in parsed.path.split("/") if s]
    if len(segments) == 2 and segments[0] == "groups":
        return True
    if len(segments) == 3 and segments[0] == "groups" and segments[2] in {"", "about", "members", "media"}:
        return True
    return False


def is_facebook_home_url(url: str | None) -> bool:
    """True for Facebook root / home destinations (not a post or group page)."""
    absolute = absolutize_facebook_url(url)
    if not absolute or not is_facebook_host(absolute):
        return False
    parsed = urllib.parse.urlparse(absolute)
    segments = [s for s in parsed.path.split("/") if s]
    if not segments:
        return True
    if len(segments) == 1 and segments[0] in {"home.php", "index.php", "?", ""}:
        return True
    return False


def urls_refer_to_same_post(requested_url: str | None, final_url: str | None) -> bool | None:
    """Compare two Facebook URLs for post identity.

    Both sides must resolve to trusted HTTP(S) Facebook origins (or relative
    Facebook paths) before IDs are compared. External hosts, lookalikes, and
    unsupported schemes never count as the same verified Facebook post.

    Returns:
        ``True`` when both identify the same post (canonical equality or same post ID).
        ``False`` when the destination is external, a known different post, group home,
        or FB home.
        ``None`` when identity cannot be established from the available URLs.
    """
    if not requested_url or not final_url:
        return None

    # Origin gate: reject absolute non-Facebook / unsupported-scheme destinations
    # before any post-ID comparison.
    req_trusted = absolutize_facebook_url(requested_url)
    final_trusted = absolutize_facebook_url(final_url)
    if not req_trusted or not final_trusted:
        return False
    if not is_facebook_host(req_trusted) or not is_facebook_host(final_trusted):
        return False

    if is_group_homepage_url(final_trusted) or is_facebook_home_url(final_trusted):
        return False
    if is_profile_url(final_trusted) and not is_post_permalink(final_trusted):
        return False

    req_canon = canonicalize_url(req_trusted)
    final_canon = canonicalize_url(final_trusted)
    if req_canon and final_canon and req_canon == final_canon:
        return True

    req_id = extract_post_id(req_trusted)
    final_id = extract_post_id(final_trusted)
    if req_id and final_id:
        return req_id == final_id

    # Both look like posts but we lack comparable IDs (e.g. opaque share tokens).
    if is_post_permalink(req_trusted) and is_post_permalink(final_trusted):
        return None
    return False


def is_profile_url(url: str | None) -> bool:
    """True for profile/user identity URLs that must never be treated as posts."""
    absolute = absolutize_facebook_url(url)
    if not absolute or not is_facebook_host(absolute):
        return False
    parsed = urllib.parse.urlparse(absolute)
    path = parsed.path.lower()
    segments = [s for s in path.split("/") if s]
    if path.startswith("/profile.php"):
        return True
    if path.startswith("/people/"):
        return True
    if len(segments) >= 2 and segments[0] == "groups" and segments[2:3] == ["user"]:
        return True
    if len(segments) == 1 and segments[0] not in {"watch", "photo.php", "story.php", "permalink.php", "share"}:
        # Bare vanity profile path without post markers.
        query = urllib.parse.parse_qs(parsed.query)
        if "story_fbid" not in query and "fbid" not in query and "multi_permalinks" not in query:
            return "id" in query
    return False


def is_post_permalink(url: str | None) -> bool:
    """True when URL is a trustworthy Facebook post/story/permalink shape."""
    absolute = absolutize_facebook_url(url)
    if not absolute or not is_facebook_host(absolute):
        return False
    if is_group_homepage_url(absolute) or is_profile_url(absolute):
        return False

    parsed = urllib.parse.urlparse(absolute)
    path = parsed.path
    query = urllib.parse.parse_qs(parsed.query)
    segments = [s for s in path.split("/") if s]

    if "story.php" in path and (query.get("story_fbid") or query.get("multi_permalinks")):
        return True
    if any(marker in path for marker in _POST_PATH_MARKERS):
        return extract_post_id(absolute) is not None
    if len(segments) >= 4 and segments[0] == "groups" and segments[2] in ("posts", "permalink"):
        return bool(segments[3])
    if path.startswith("/photo.php") and query.get("fbid"):
        return True
    if len(segments) >= 4 and segments[0] == "groups" and segments[2] in ("photos", "videos"):
        return bool(segments[3]) and segments[3] not in {"albums", "viewer"}
    return False


def is_reliable_post_id(post_id: str | None, *, group_url: str | None = None) -> bool:
    """True when a post ID looks usable and is not confused with a group/profile id."""
    if not post_id:
        return False
    if not (_RELIABLE_NUMERIC_POST_ID_RE.match(post_id) or _RELIABLE_POST_ID_RE.match(post_id)):
        return False
    # Reject obvious non-IDs
    lowered = post_id.lower()
    if lowered in {"posts", "permalink", "photo", "photos", "videos", "watch", "share", "groups", "user"}:
        return False
    if group_url:
        try:
            parts = [p for p in urllib.parse.urlparse(group_url).path.split("/") if p]
            if len(parts) >= 2 and parts[0] == "groups" and parts[1] == post_id:
                return False
        except Exception:
            pass
    return True


def extract_post_id(url: str | None) -> str | None:
    """Extract a Facebook post/story/photo ID from a URL.

    Never invents an ID. Only trusts relative Facebook paths and absolute
    HTTP(S) Facebook hosts — never extracts identities from external,
    lookalike, or non-HTTP URLs that merely reuse a ``/posts/<id>`` path.
    """
    if not url:
        return None
    try:
        absolute = absolutize_facebook_url(url)
        if not absolute or not is_facebook_host(absolute):
            return None
        if is_group_homepage_url(absolute) or is_profile_url(absolute):
            return None

        parsed = urllib.parse.urlparse(absolute)
        path = parsed.path
        query = parsed.query
        segments = [s for s in path.split("/") if s]

        # /groups/<group_id>/posts/<post_id> or /groups/<group_id>/permalink/<post_id>
        if len(segments) >= 4 and segments[0] == "groups":
            if segments[2] in ("posts", "permalink"):
                candidate = segments[3]
                return candidate if is_reliable_post_id(candidate) else None
            if segments[2] in ("photos", "videos"):
                for seg in reversed(segments[3:]):
                    if is_reliable_post_id(seg) and seg not in {"albums", "viewer"}:
                        return seg
                return None
            # /groups/<id>/user/<profile> is not a post
            if segments[2] == "user":
                return None

        # /posts/<post_id> or /permalink/<post_id>
        if len(segments) >= 2 and segments[0] in ("posts", "permalink"):
            return segments[1] if is_reliable_post_id(segments[1]) else None

        # /photos/<id> or /videos/<id> (non-group)
        if len(segments) >= 2 and segments[0] in ("photos", "videos"):
            for seg in reversed(segments[1:]):
                if is_reliable_post_id(seg):
                    return seg

        # /share/p/<id>
        if len(segments) >= 3 and segments[0] == "share":
            return segments[2] if is_reliable_post_id(segments[2]) else None

        query_params = urllib.parse.parse_qs(query)

        # Prefer explicit post identifiers. Do not treat bare ``id`` as a post ID
        # unless this is a story.php URL (where ``id`` is the owner, not the post).
        for key in ("story_fbid", "multi_permalinks", "fbid", "v"):
            if key in query_params:
                val = query_params[key][0]
                if val and is_reliable_post_id(val):
                    return val

        if "story.php" in path and "story_fbid" not in query_params and "multi_permalinks" not in query_params:
            return None

        # Fallback: regex only for known post path markers
        patterns = [
            r"/posts/([a-zA-Z0-9_-]+)",
            r"/permalink/([a-zA-Z0-9_-]+)",
            r"/share/[a-z]+/([a-zA-Z0-9_-]+)",
            r"story_fbid=([a-zA-Z0-9_-]+)",
            r"multi_permalinks=([a-zA-Z0-9_-]+)",
            r"fbid=([a-zA-Z0-9_-]+)",
            r"[?&]v=([a-zA-Z0-9_-]+)",
        ]
        for pat in patterns:
            match = re.search(pat, absolute)
            if match and is_reliable_post_id(match.group(1)):
                return match.group(1)
    except Exception as e:
        log(f"[url] Error extracting post ID from '{url}': {e}")
    return None


def canonicalize_url(url: str | None) -> str | None:
    """Canonicalize Facebook URLs to strip mutable/tracking parameters.

    - Absolutizes relative Facebook paths.
    - Rejects non-Facebook / lookalike hosts before any host rewriting.
    - Normalizes hostname to 'www.facebook.com' for consistent DB de-duplication.
    - Keeps only 'story_fbid', 'id', 'fbid' (sorted) for story.php URLs.
    - Strips all query parameters for permalinks, share URLs, posts, etc.
    """
    if not url:
        return None
    absolute = absolutize_facebook_url(url)
    if not absolute or not is_facebook_host(absolute):
        return None
    try:
        parsed = urllib.parse.urlparse(absolute)
        # Hostname equality / suffix check only — never substring ``"facebook.com" in netloc``.
        parsed = parsed._replace(netloc="www.facebook.com")

        if "story.php" in parsed.path:
            query_params = urllib.parse.parse_qsl(parsed.query)
            keep_params = []
            for k, v in query_params:
                if k in ("story_fbid", "id", "fbid", "multi_permalinks"):
                    keep_params.append((k, v))
            new_query = urllib.parse.urlencode(sorted(keep_params))
            parsed = parsed._replace(query=new_query)
        elif parsed.path.startswith("/photo.php"):
            query_params = urllib.parse.parse_qsl(parsed.query)
            keep_params = [(k, v) for k, v in query_params if k in ("fbid", "set")]
            parsed = parsed._replace(query=urllib.parse.urlencode(sorted(keep_params)))
        else:
            parsed = parsed._replace(query="")
        return urllib.parse.urlunparse(parsed)
    except Exception as e:
        log(f"[url] Failed to canonicalize URL '{url}': {e}")
        return absolute


def construct_group_post_url(group_url: str | None, fb_post_id: str | None) -> str | None:
    """Construct a canonical group post URL given a group URL and a post ID.

    Requires a reliable post ID and a recognizable group identity. Never invents
    identifiers or substitutes a group/profile ID for a post ID.
    """
    if not group_url or not is_reliable_post_id(fb_post_id, group_url=group_url):
        return None
    try:
        parsed = urllib.parse.urlparse(absolutize_facebook_url(group_url) or group_url)
    except ValueError:
        return None
    if parsed.netloc.lower() not in _FACEBOOK_HOSTS:
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or parts[0] != "groups":
        return None
    group_slug = urllib.parse.quote(urllib.parse.unquote(parts[1]), safe="")
    if group_slug == str(fb_post_id):
        return None
    post_id = urllib.parse.quote(str(fb_post_id), safe="")
    return f"https://www.facebook.com/groups/{group_slug}/posts/{post_id}/"


def select_best_permalink(
    hrefs: list[str],
    *,
    preferred_hrefs: list[str] | None = None,
    group_url: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Pick the best post permalink and post ID from candidate hrefs.

    Returns:
        (canonical_url, fb_post_id, source) where source is
        ``timestamp_anchor``, ``html_anchor``, or None.
    """
    ordered: list[tuple[str, str]] = []
    for href in preferred_hrefs or []:
        ordered.append((href, "timestamp_anchor"))
    for href in hrefs:
        ordered.append((href, "html_anchor"))

    seen: set[str] = set()
    for href, source in ordered:
        if not href or href in seen:
            continue
        seen.add(href)
        # Validate the original host before canonicalization rewrites it.
        if href.startswith("//") or "://" in href:
            if not is_facebook_host(href):
                continue
        elif href.startswith("/"):
            pass  # relative Facebook path; absolutized below
        elif href.startswith("facebook.com/") or href == "facebook.com":
            if not is_facebook_host("https://" + href):
                continue
        else:
            continue
        canon = canonicalize_url(href)
        if not canon or not is_post_permalink(canon):
            continue
        post_id = extract_post_id(canon)
        if not is_reliable_post_id(post_id, group_url=group_url):
            continue
        return canon, post_id, source
    return None, None, None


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
    "is_facebook_host",
    "absolutize_facebook_url",
    "is_group_homepage_url",
    "is_facebook_home_url",
    "is_profile_url",
    "is_post_permalink",
    "is_reliable_post_id",
    "extract_post_id",
    "canonicalize_url",
    "construct_group_post_url",
    "select_best_permalink",
    "urls_refer_to_same_post",
    "normalize_for_signature",
    "normalize_image_url_for_signature",
    "normalize_media_url",
    "make_post_signature",
    "expand_signature_aliases",
]
