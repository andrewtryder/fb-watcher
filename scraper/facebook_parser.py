# scraper/facebook_parser.py
import re
import urllib.parse
import time
import random
import datetime as dt
import sqlite3
from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
)
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from scraper.logging import log
from scraper.browser import UI_NOISE_TOKENS

POST_ID_RE = re.compile(r"(?:/posts/|/permalink/|/share/[a-z]/|story_fbid=)([a-zA-Z0-9_-]+)")

def extract_post_id(url: str | None) -> str | None:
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
                if seg.isdigit() or (len(seg) > 5 and re.match(r'^[a-zA-Z0-9_-]+$', seg)):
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
            r'/posts/([a-zA-Z0-9_-]+)',
            r'/permalink/([a-zA-Z0-9_-]+)',
            r'/photos/([a-zA-Z0-9_-]+)',
            r'/videos/([a-zA-Z0-9_-]+)',
            r'story_fbid=([a-zA-Z0-9_-]+)',
            r'fbid=([a-zA-Z0-9_-]+)',
            r'multi_permalinks=([a-zA-Z0-9_-]+)',
            r'[?&]v=([a-zA-Z0-9_-]+)',
            r'/share/[a-z]/([a-zA-Z0-9_-]+)',
        ]
        for pat in patterns:
            match = re.search(pat, url)
            if match:
                return match.group(1)
    except Exception as e:
        log(f"[url] Error extracting post ID from '{url}': {e}")
    return None

def canonicalize_url(url: str | None) -> str | None:
    """
    Canonicalize Facebook URLs to strip mutable/tracking parameters.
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
    if not text:
        return ""
    # Collapse whitespace and lowercase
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

def make_post_signature(author: str, time_text: str, body: str, image_urls: list[str] = None, fb_post_id: str = None) -> str:
    """
    A stable-ish identity for a feed card, ignoring dynamic/relative time updates.
    The time_text parameter is kept for signature compatibility but ignored.
    For image-only posts, uses a hash of the first image URL path to avoid collisions.
    """
    a = normalize_for_signature(author)
    b = normalize_for_signature(body)[:160]  # first ~160 chars is enough
    if fb_post_id:
        return f"{fb_post_id}|{a}|{b}"
    if not b and image_urls:
        import hashlib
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

def clean_time(text: str | None) -> str:
    if not text:
        return ""
    cleaned = "".join(
        "" if _is_ignorable_time_char(ch) else ch
        for ch in text
    )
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


def _is_ignorable_time_char(ch: str) -> bool:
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
    return (
        0xE000 <= codepoint <= 0xF8FF
        or 0xF0000 <= codepoint <= 0xFFFFD
        or 0x100000 <= codepoint <= 0x10FFFD
    )

def clean_body(text: str | None) -> str:
    if not text:
        return ""
    # Collapse all whitespace to single spaces
    cleaned = re.sub(r"\s+", " ", text)
    return cleaned.strip()

def _element_fingerprint(element) -> str:
    try:
        return element.id
    except Exception:
        return ""


def _score_post_container(element) -> int:
    """Score a candidate post container. Higher = more likely to be the real post card."""
    score = 0
    try:
        attrs_js = element.parent.execute_script(
            """
            var el = arguments[0];
            var result = {};
            try { result.hasTrackingId = !!el.getAttribute('data-tracking-duration-id'); } catch(e) {}
            try { result.isArticle = el.getAttribute('role') === 'article'; } catch(e) {}
            try {
                var pagelet = el.getAttribute('data-pagelet') || '';
                result.isFeedUnit = pagelet.indexOf('FeedUnit_') === 0;
            } catch(e) {}
            try {
                var r = el.getBoundingClientRect();
                result.area = r.width * r.height;
            } catch(e) { result.area = 0; }
            return result;
            """,
            element
        )
        if attrs_js:
            if attrs_js.get("hasTrackingId"):
                score += 30
            if attrs_js.get("isArticle"):
                score += 20
            if attrs_js.get("isFeedUnit"):
                score += 25
            area = attrs_js.get("area", 0) or 0
            if area > 50000:
                score += 15
            elif area > 10000:
                score += 8
    except Exception:
        pass
    return score


def _element_contains_other(candidate, other) -> bool:
    """Return True if candidate DOM element contains other element."""
    try:
        return bool(candidate.parent.execute_script(
            "return arguments[0].contains(arguments[1]);",
            candidate, other
        ))
    except Exception:
        return False


def _get_element_bounding_rect(element) -> tuple[int, int, int, int] | None:
    """Return (left, top, width, height) rounded to nearest 5px, or None on failure."""
    try:
        rect = element.parent.execute_script(
            "var r = arguments[0].getBoundingClientRect();"
            "return [r.left, r.top, r.width, r.height];",
            element
        )
        if rect and len(rect) == 4:
            def _r(v): return round(v / 5) * 5
            return (_r(rect[0]), _r(rect[1]), _r(rect[2]), _r(rect[3]))
    except Exception:
        pass
    return None


def _dedupe_and_rank_post_containers(elements) -> list:
    """
    Deduplicate post container candidates using a layered fingerprint approach:
      1. Post ID from visible anchors
      2. Canonical permalink href
      3. Normalized text prefix + first image URL path
      4. Bounding rect (rounded to 5px)
      5. Selenium element ID fallback

    When two candidates share a fingerprint, the one with the higher
    _score_post_container() wins (prefers larger enclosing containers).
    """
    fingerprint_to_element: dict[str, tuple[int, object]] = {}  # fp -> (score, element)

    for el in elements:
        fps: list[str] = []

        # Layer 1: post ID from anchors
        try:
            anchors = el.find_elements(By.CSS_SELECTOR,
                "a[href*='story.php'], a[href*='/permalink/'], a[href*='/posts/'],"
                " a[href*='/groups/'], a[href*='/photos/'], a[href*='/videos/']")
            for a in anchors:
                href = a.get_attribute("href")
                if href:
                    pid = extract_post_id(href)
                    if pid:
                        fps.append(f"pid:{pid}")
                        break
        except Exception:
            pass

        # Layer 2: canonical permalink href
        if not fps:
            try:
                anchors = el.find_elements(By.CSS_SELECTOR, "a[href*='/permalink/']")[:1]
                for a in anchors:
                    href = canonicalize_url(a.get_attribute("href"))
                    if href:
                        fps.append(f"href:{href}")
            except Exception:
                pass

        # Layer 3: text prefix + image path
        if not fps:
            try:
                text_prefix = normalize_for_signature((el.text or ""))[:80]
                if text_prefix:
                    img_part = ""
                    try:
                        imgs = el.find_elements(By.TAG_NAME, "img")[:1]
                        if imgs:
                            src = imgs[0].get_attribute("src") or ""
                            img_part = normalize_image_url_for_signature(src)[-40:]
                    except Exception:
                        pass
                    fps.append(f"text:{text_prefix}|img:{img_part}")
            except Exception:
                pass

        # Layer 4: bounding rect
        if not fps:
            rect = _get_element_bounding_rect(el)
            if rect:
                fps.append(f"rect:{rect}")

        # Layer 5: Selenium element ID
        if not fps:
            eid = _element_fingerprint(el)
            if eid:
                fps.append(f"eid:{eid}")

        if not fps:
            # Cannot fingerprint — include anyway
            fps.append(f"idx:{id(el)}")

        score = _score_post_container(el)
        fp = fps[0]

        if fp not in fingerprint_to_element:
            fingerprint_to_element[fp] = (score, el)
        else:
            existing_score, existing_el = fingerprint_to_element[fp]
            if score > existing_score:
                log(f"[scrape] Dedupe: replacing lower-scored container for fp '{fp[:50]}' (score {existing_score}→{score})")
                fingerprint_to_element[fp] = (score, el)
            else:
                log(f"[scrape] Dedupe: dropping lower-scored duplicate (fp '{fp[:50]}', score {score} vs {existing_score})")

    # Sort by score descending to return highest-quality containers first
    sorted_items = sorted(fingerprint_to_element.values(), key=lambda t: t[0], reverse=True)
    return [el for _, el in sorted_items]


def _dedupe_elements(elements):
    """Simple Selenium-ID-only dedupe (kept for internal use in fallback paths)."""
    seen = set()
    deduped = []
    for el in elements:
        try:
            fp = _element_fingerprint(el)
            if fp and fp not in seen:
                seen.add(fp)
                deduped.append(el)
        except Exception:
            pass
    return deduped


def _find_post_ancestor(element):
    """Climb up from a text node or preview element to a likely enclosing post/card container."""
    try:
        ancestor = element.parent.execute_script(
            """
            var el = arguments[0];
            var depth = 0;
            while (el && depth < 12) {
                if (el.getAttribute('data-tracking-duration-id')) {
                    return el;
                }
                if (el.getAttribute('role') === 'article') {
                    return el;
                }
                var pagelet = el.getAttribute('data-pagelet');
                if (pagelet && pagelet.indexOf('FeedUnit_') === 0) {
                    return el;
                }
                if (el.tagName === 'BODY' || el.tagName === 'HTML') {
                    break;
                }
                el = el.parentElement;
                depth++;
            }
            return arguments[0];
            """,
            element
        )
        return ancestor
    except Exception as e:
        log(f"[scrape] Error climbing to ancestor: {e}")
        return element

def _collect_with_strategy(driver, name: str, by, query: str, climb: bool) -> list:
    """Run a single selector strategy and return resolved (possibly climbed) elements."""
    try:
        elements = driver.find_elements(by, query)
        raw_count = len(elements)
        if not elements:
            log(f"[scrape] {name}: 0 raw elements")
            return []
        log(f"[scrape] {name}: {raw_count} raw elements")
        if climb:
            resolved = [_find_post_ancestor(el) for el in elements]
        else:
            resolved = list(elements)
        log(f"[scrape] {name}: {len(resolved)} resolved elements")
        return resolved
    except Exception as e:
        log(f"[scrape] {name} failed: {e}")
        return []


def collect_post_containers(driver):
    """Collect and merge post containers from all selector strategies.

    All strategies run regardless of whether earlier ones succeed. Results
    are merged, deduplicated, and ranked so enclosing post cards beat nested
    child nodes.
    """
    log("[scrape] Collecting post containers from feed (merging all strategies)...")

    strategies = [
        (
            "Strategy 1 (Primary XPath)",
            By.XPATH,
            "//div[@data-tracking-duration-id and "
            ".//div[starts-with(@data-testid, 'post-profile-image')] and "
            ".//span[contains(@class,'f2') and contains(@class,'a')] and "
            ".//span[contains(@class,'f5')]]",
            False,
        ),
        ("Strategy 2 (div[role='article'])", By.CSS_SELECTOR, "div[role='article']", False),
        ("Strategy 3 (data-ad-preview='message')", By.CSS_SELECTOR, "div[data-ad-preview='message']", True),
        ("Strategy 4 (data-ad-rendering-role='story_message')", By.CSS_SELECTOR, "div[data-ad-rendering-role='story_message']", True),
        ("Strategy 5 (data-pagelet^='FeedUnit_')", By.CSS_SELECTOR, "div[data-pagelet^='FeedUnit_']", False),
        (
            "Strategy 6 (Combined CSS)",
            By.CSS_SELECTOR,
            "div[role='article'], div[data-ad-preview='message'], div[data-pagelet^='FeedUnit_']",
            True,
        ),
    ]

    all_elements = []
    for name, by, query, climb in strategies:
        results = _collect_with_strategy(driver, name, by, query, climb)
        all_elements.extend(results)

    if not all_elements:
        log("[scrape] All post container strategies found 0 candidates")
        return []

    log(f"[scrape] Total before dedupe: {len(all_elements)} candidates from all strategies")
    deduped = _dedupe_and_rank_post_containers(all_elements)
    log(f"[scrape] Final post containers after dedupe+rank: {len(deduped)}")
    return deduped

def expand_post_text(driver, container) -> int:
    """
    Find and click 'See more' / 'Show more' controls inside a specific post container.

    Improvements over prior version:
    - Climbs from matching text nodes to the nearest actionable ancestor
      (button, a, [role=button], [tabindex]) before clicking.
    - Dedupes targets by element fingerprint to avoid double-clicks.
    - Handles StaleElementReferenceException gracefully per element.
    - Returns the count of expansion controls clicked (int).
      Backward-compatible: callers that check truthiness still work.
    """
    _CLIMB_JS = """
    var el = arguments[0];
    var actionable = el.closest('button, a, [role="button"], [tabindex]');
    return actionable || el;
    """

    # Collect raw candidate elements (text matches)
    raw_candidates = []
    xpaths = [
        ".//div[@role='button'][contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'see more') or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'show more')]",
        ".//a[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'see more') or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'show more')]",
        ".//span[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'see more') or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'show more')]",
    ]
    for xpath in xpaths:
        try:
            raw_candidates.extend(container.find_elements(By.XPATH, xpath))
        except StaleElementReferenceException:
            log("[scrape] Post container went stale while searching for see-more; continuing")
            return 0
        except Exception as e:
            log(f"[scrape] Error searching see-more xpath: {e}")

    if not raw_candidates:
        return 0

    # Climb each candidate to an actionable ancestor; dedupe by element ID
    targets: list = []
    seen_ids: set = set()
    for candidate in raw_candidates:
        try:
            actionable = driver.execute_script(_CLIMB_JS, candidate)
            target = actionable if actionable is not None else candidate
            eid = _element_fingerprint(target)
            if eid and eid in seen_ids:
                continue
            if eid:
                seen_ids.add(eid)
            targets.append(target)
        except StaleElementReferenceException:
            log("[scrape] Candidate went stale during ancestor climb; skipping")
        except Exception as e:
            log(f"[scrape] Ancestor climb failed: {e}")
            targets.append(candidate)

    clicks = 0
    for btn in targets:
        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
            time.sleep(0.4)
        except StaleElementReferenceException:
            log("[scrape] See-more button went stale before scroll; skipping")
            continue
        except Exception:
            pass

        try:
            btn.click()
            clicks += 1
            log("[scrape] Clicked 'See more' expansion button via Selenium click")
            time.sleep(random.uniform(0.5, 1.0))
        except StaleElementReferenceException:
            log("[scrape] See-more button went stale during click; skipping")
        except Exception:
            try:
                driver.execute_script("arguments[0].click();", btn)
                clicks += 1
                log("[scrape] Clicked 'See more' expansion button via JS click fallback")
                time.sleep(random.uniform(0.5, 1.0))
            except StaleElementReferenceException:
                log("[scrape] See-more button went stale during JS click; skipping")
            except Exception as click_err:
                log(f"[scrape] See-more click failed: {click_err}")

    return clicks

# ---------------------------------------------------------------------------
# Freecycle terms used in body scoring (Part E)
# ---------------------------------------------------------------------------
_FREECYCLE_TERMS = [
    "offer", "offered", "wanted", "iso", "curb alert", "curbside",
    "pickup", "porch", "free", "available", "taken", "pending",
    "received", "found", "looking for",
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


def _score_body_text_candidate(node, author: str, fb_post_time: str = "") -> int:
    """
    Score a BeautifulSoup tag as a body text candidate.

    Returns -999 to reject outright, otherwise a positive/negative score.
    Higher score = more likely to be the actual post body.
    """
    txt = node.get_text().strip()
    lower = txt.lower()

    # Stricter validation check (timestamp-only, UI-only, author-matching, etc.)
    if not is_valid_post_body_candidate(txt, author=author, fb_post_time=fb_post_time):
        return -999

    if node.find_parent(["button", "a"]):
        return -999
    for noise in _UI_NOISE_BODY_REJECT:
        if noise in lower:
            return -999
    # Reject pure UI noise tokens shorter than 60 chars
    if any(tok in lower for tok in UI_NOISE_TOKENS) and len(txt) < 60:
        return -999

    score = 0

    # Structural rewards — check node itself AND its ancestor chain
    nodes_to_check = [node] + list(node.parents)
    for check_node in nodes_to_check:
        node_attrs = check_node.attrs if hasattr(check_node, 'attrs') else {}
        if node_attrs.get("data-ad-preview") == "message":
            score += 30
            break  # only count once
    for check_node in nodes_to_check:
        node_attrs = check_node.attrs if hasattr(check_node, 'attrs') else {}
        if node_attrs.get("data-ad-rendering-role") == "story_message":
            score += 30
            break
    for check_node in nodes_to_check:
        node_attrs = check_node.attrs if hasattr(check_node, 'attrs') else {}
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
    if re.search(r'/p[0-9]{2,3}x[0-9]{2,3}/', src):
        return True
    if any(token in src for token in ("/profilepic/", "profile_pic", "scontent") ) and re.search(r"[?&]stp=cp", src):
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
            str(v).lower() if not isinstance(v, list) else " ".join(str(x).lower() for x in v)
            for v in attrs.values()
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
            str(v).lower() if not isinstance(v, list) else " ".join(str(x).lower() for x in v)
            for v in attrs.values()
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
            import json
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
        if re.search(r'/p[0-9]{2,3}x[0-9]{2,3}/', lower):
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
    if not image_urls or not repeated_weak_norms:
        return image_urls
    return [url for url in image_urls if normalize_media_url(url) not in repeated_weak_norms]


def normalize_fb_ui_text(text: str | None) -> str:
    if not text:
        return ""
    # Remove zero-width space characters (\u200b, \u200e, \u200f, \ufeff, etc.)
    text = re.sub(r"[\u200b-\u200d\u200e\u200f\ufeff]", "", text)
    # Remove common separator icons/characters
    text = re.sub(r"[\u00b7\u2022\u2027\u25aa\u25cf\u2009]", " ", text)
    text = text.lower().strip()
    # Collapse whitespace
    text = " ".join(text.split())
    return text


def looks_like_timestamp_only(text: str | None) -> bool:
    if not text:
        return False
    cleaned = normalize_fb_ui_text(text)
    if not cleaned:
        return False

    # 1. Simple relative patterns like "21m", "1h", "16h", "1d", "2w", "10s", "1m"
    if re.match(r"^\d+[smhdw]$", cleaned):
        return True

    # 2. Words-based relative/absolute patterns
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
    if not text:
        return False

    cleaned = normalize_fb_ui_text(text)
    if not cleaned:
        return False

    # Normalize author and timestamp to compare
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
        "like", "comment", "share", "write a comment", "view previous comments",
        "view more comments", "top contributor", "rising contributor",
        "new contributor", "comment as", "like · reply", "reply", "see translation",
        "see more", "show more", "more", "active", "join group", "joined", "invite",
        "about", "discussion", "featured", "topics", "members", "events", "media",
        "files", "search this group", "reel", "reels", "video", "photos", "about this group",
        "public group", "private group", "visible", "invisible",
    }
    if cleaned in ui_noise_rejects:
        return False

    # 4. Short fragments (e.g. < 5 characters after cleaning)
    if len(cleaned) < 5:
        short_whitelist = {"taken", "done", "iso", "free", "curb", "avail"}
        if not any(w in cleaned for w in short_whitelist):
            return False

    return True


def make_container_identity(container) -> dict:
    identity = {
        "fb_post_id": None,
        "candidate_url": None,
        "author": None,
        "timestamp": None,
        "body_prefix": None,
        "bounding_rect": None,
        "element_id": None
    }
    try:
        identity["element_id"] = container.id
    except Exception:
        pass

    try:
        rect = container.rect
        identity["bounding_rect"] = rect
    except Exception:
        pass

    try:
        html = container.get_attribute("outerHTML")
        if html:
            soup = BeautifulSoup(html, "html.parser")
            # Extract author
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
            identity["author"] = author

            # Extract timestamp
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
            identity["timestamp"] = fb_post_time_raw

            # Extract body prefix
            body_raw = ""
            body_selectors = [
                "div[data-ad-rendering-role='story_message']",
                "div[data-ad-preview='message']",
                "div[data-ad-comet-preview='message']",
            ]
            for sel in body_selectors:
                found = soup.select_one(sel)
                if found:
                    body_raw = found.get_text().strip()
                    if body_raw:
                        break
            if not body_raw:
                # native-text divs
                for div in soup.find_all("div"):
                    classes = div.get("class", [])
                    if classes and any("native-text" in c for c in classes):
                        txt = div.get_text().strip()
                        if txt:
                            body_raw = txt
                            break
            if not body_raw:
                # dir=auto divs
                for div in soup.select("div[dir='auto']"):
                    txt = div.get_text().strip()
                    if txt:
                        body_raw = txt
                        break
            if body_raw:
                identity["body_prefix"] = body_raw[:50].strip()

            # Extract post ID and candidate URL
            fb_post_id = None
            candidate_url = None
            anchor_selectors = [
                "a[href*='/permalink/']",
                "a[href*='/posts/']",
                "a[href*='story.php']",
                "a[href*='/groups/']",
                "a[href*='/photos/']",
                "a[href*='/videos/']",
            ]
            for sel in anchor_selectors:
                for a in soup.select(sel):
                    href = a.get("href")
                    if href:
                        extracted_id = extract_post_id(href)
                        if extracted_id:
                            fb_post_id = extracted_id
                            canon = canonicalize_url(href)
                            if canon and any(marker in canon for marker in ("/posts/", "/permalink/", "story_fbid=", "/share/")):
                                candidate_url = canon
                            break
                if fb_post_id:
                    break
            identity["fb_post_id"] = fb_post_id
            identity["candidate_url"] = candidate_url
    except Exception as e:
        log(f"[identity] Error computing container identity: {e}")

    return identity


def container_matches_identity(container, identity: dict) -> bool:
    try:
        new_id = make_container_identity(container)
    except Exception:
        return False

    # 1. Same fb_post_id
    if identity.get("fb_post_id") and new_id.get("fb_post_id"):
        if identity["fb_post_id"] == new_id["fb_post_id"]:
            return True

    # 2. Same candidate_url (canonicalized)
    if identity.get("candidate_url") and new_id.get("candidate_url"):
        if identity["candidate_url"] == new_id["candidate_url"]:
            return True

    # 3. Same author + timestamp + body prefix
    if identity.get("author") and new_id.get("author"):
        norm_auth_orig = normalize_for_signature(identity["author"])
        norm_auth_new = normalize_for_signature(new_id["author"])
        if norm_auth_orig == norm_auth_new:
            if identity.get("body_prefix") and new_id.get("body_prefix"):
                norm_body_orig = normalize_for_signature(identity["body_prefix"])
                norm_body_new = normalize_for_signature(new_id["body_prefix"])
                if norm_body_orig[:20] == norm_body_new[:20]:
                    return True
            if not identity.get("body_prefix") and not new_id.get("body_prefix"):
                if identity.get("timestamp") and new_id.get("timestamp"):
                    if identity["timestamp"].strip() == new_id["timestamp"].strip():
                        return True

    # 4. Bounding rect fallback (approximate matching)
    if identity.get("bounding_rect") and new_id.get("bounding_rect"):
        orig_rect = identity["bounding_rect"]
        new_rect = new_id["bounding_rect"]
        try:
            dx = abs(orig_rect.get("x", 0) - new_rect.get("x", 0))
            dy = abs(orig_rect.get("y", 0) - new_rect.get("y", 0))
            dw = abs(orig_rect.get("width", 0) - new_rect.get("width", 0))
            dh = abs(orig_rect.get("height", 0) - new_rect.get("height", 0))
            if dx < 50 and dy < 150 and dw < 30 and dh < 100:
                return True
        except Exception:
            pass

    # 5. Element ID as last resort
    if identity.get("element_id") and new_id.get("element_id"):
        if identity["element_id"] == new_id["element_id"]:
            return True

    return False


def refresh_container_after_dom_change(driver, old_container, identity: dict):
    """
    Re-collect post containers and find the best match using the stable identity.
    If the same post cannot be confidently re-found, fall back safely:
      - try returning old_container if it is still valid (not stale)
      - otherwise return None
    """
    try:
        new_containers = collect_post_containers(driver)
        for cand in new_containers:
            if container_matches_identity(cand, identity):
                log("[scrape] Refreshed container successfully re-found by identity.")
                return cand
    except Exception as e:
        log(f"[scrape] Error collecting new containers during refresh: {e}")

    # Fallback to old_container if not stale
    try:
        _ = old_container.id
        log("[scrape] Could not re-find container by identity, but old container is still valid.")
        return old_container
    except Exception:
        pass

    log("[scrape] Refreshed container NOT found, and old container is stale.")
    return None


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
        if re.search(r'/p[0-9]{2,3}x[0-9]{2,3}/', src):
            return True
        if any(token in src for token in ("avatar", "profilepic", "profile_pic")):
            return True
    except Exception:
        pass
    return False


def check_keyword_filters(
    body: str,
    keywords: list[str],
    exclude_keywords: list[str] | None = None,
    required_keywords: list[str] | None = None,
) -> tuple[str | None, str | None]:
    """
    Apply include, exclude, and required keyword checks.

    Returns (matched_keyword, skip_reason).
    - If no keyword matches: (None, None)
    - If keyword matches but excluded: (None, "excluded: <term>")
    - If keyword matches but required absent: (None, "required not found")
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


def _extract_post_from_html_snapshot(html: str):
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
                r'(\d+\s+(?:second|minute|hour|day|week)s?\s+ago|yesterday\s+at\s+[\d:apm ]+)',
                aria, re.IGNORECASE
            )
            if m:
                fb_post_time_raw = m.group(1)
                break
                
    fb_post_time = clean_time(fb_post_time_raw)

    # 3. Body text — scored candidates
    body_raw = ""
    body_candidates: list[tuple[int, str]] = []  # (score, text)

    # Priority selectors (high structural confidence)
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

    # native-text divs
    for div in soup.find_all("div"):
        classes = div.get("class", [])
        if classes and any("native-text" in c for c in classes):
            score = _score_body_text_candidate(div, author, fb_post_time)
            if score != -999:
                body_candidates.append((score, div.get_text().strip()))

    # dir=auto divs
    for div in soup.select("div[dir='auto']"):
        score = _score_body_text_candidate(div, author, fb_post_time)
        if score != -999:
            body_candidates.append((score, div.get_text().strip()))

    if body_candidates:
        # Sort by score desc, then by length desc as tiebreaker
        body_candidates.sort(key=lambda t: (t[0], len(t[1])), reverse=True)
        best_score, best_text = body_candidates[0]
        if best_score > 0 or best_text:
            body_raw = best_text

    body = clean_body(body_raw)
    if not is_valid_post_body_candidate(body, author=author, fb_post_time=fb_post_time):
        body = ""

    # 4. Image URLs — structurally selected post media only.
    image_urls = extract_media_urls_from_html_snapshot(html)

    # 5. Candidate post ID + candidate permalink URL (Part L)
    fb_post_id = None
    candidate_url: str | None = None
    anchor_selectors = [
        "a[href*='/permalink/']",
        "a[href*='/posts/']",
        "a[href*='story.php']",
        "a[href*='/groups/']",
        "a[href*='/photos/']",
        "a[href*='/videos/']",
    ]
    for sel in anchor_selectors:
        for a in soup.select(sel):
            href = a.get("href")
            if href:
                extracted_id = extract_post_id(href)
                if extracted_id:
                    fb_post_id = extracted_id
                    canon = canonicalize_url(href)
                    if canon and any(marker in canon for marker in ("/posts/", "/permalink/", "story_fbid=", "/share/")):
                        candidate_url = canon
                    break
        if fb_post_id:
            break

    return author, fb_post_time, body, image_urls, fb_post_id, candidate_url

def extract_post_from_container(container):
    try:
        html = container.get_attribute("outerHTML")
        if html:
            snapshot_data = _extract_post_from_html_snapshot(html)
            if snapshot_data:
                author, fb_post_time, body, image_urls, fb_post_id, candidate_url = snapshot_data
                if author:
                    if body or image_urls:
                        log(f"[scrape] Successfully extracted post from HTML snapshot: author='{author}'")
                        return author, fb_post_time, body, None, image_urls, fb_post_id, candidate_url
                    else:
                        log("[scrape] HTML snapshot post has no valid body and no images; skipping.")
                        return None
    except Exception as e:
        log(f"[scrape] HTML snapshot parsing failed, falling back to Selenium: {e}")

    # Fallback to pure Selenium-based extraction
    result = _extract_post_from_container_selenium(container)
    if result is not None and len(result) == 6:
        # Add candidate_url=None if Selenium path returns old 6-tuple
        return result + (None,)
    return result

def _extract_post_from_container_selenium(container):
    try:
        author_span = container.find_element(By.CSS_SELECTOR, "span.f2.a")
        author = (author_span.text or "").strip()
    except NoSuchElementException:
        return None

    if not author:
        return None

    fb_post_time_raw = ""
    try:
        time_divs = container.find_elements(
            By.XPATH,
            ".//div[@aria-label and ("
            "contains(@aria-label,' ago') or "
            "contains(@aria-label,' hour') or "
            "contains(@aria-label,' minute') or "
            "contains(@aria-label,' day') or "
            "contains(@aria-label,' week') or "
            "contains(translate(@aria-label,'YESTERDAY','yesterday'),'yesterday')"
            ")]"
        )
    except Exception:
        time_divs = []

    for div in time_divs:
        aria = (div.get_attribute("aria-label") or "").strip()
        if not aria:
            continue
        m = re.search(
            r'(\d+\s+(?:second|minute|hour|day|week)s?\s+ago|yesterday\s+at\s+[\d:apm ]+)',
            aria, re.IGNORECASE
        )
        if m:
            fb_post_time_raw = m.group(1)
            break

    if not fb_post_time_raw:
        try:
            time_spans = container.find_elements(By.CSS_SELECTOR, "span.f5")
        except NoSuchElementException:
            time_spans = []

        for span in time_spans:
            txt = (span.text or "").strip()
            if not txt:
                continue
            lower = txt.lower()
            if any(ch in txt for ch in "hmdw") or "yesterday" in lower or " at " in lower:
                if not any(tok in lower for tok in UI_NOISE_TOKENS):
                    fb_post_time_raw = txt
                    break

    fb_post_time = clean_time(fb_post_time_raw)

    body_raw = ""
    body_el = None
    best_len = 0

    try:
        text_blocks = container.find_elements(
            By.XPATH, ".//div[contains(@class,'native-text')]"
        )
    except NoSuchElementException:
        text_blocks = []

    for el in text_blocks:
        try:
            txt = (el.text or "").strip()
        except Exception:
            continue
        if not txt:
            continue
        lower = txt.lower()
        if txt == author:
            continue
        if any(tok in lower for tok in UI_NOISE_TOKENS) and len(txt) < 60:
            continue
        if len(txt) > best_len:
            best_len = len(txt)
            body_raw = txt
            body_el = el

    body = clean_body(body_raw)
    if not is_valid_post_body_candidate(body, author=author, fb_post_time=fb_post_time):
        body = ""

    image_urls: list[str] = []
    try:
        img_elems = container.find_elements(By.TAG_NAME, "img")
    except NoSuchElementException:
        img_elems = []

    for img in img_elems:
        src = img.get_attribute("src") or ""
        if not src:
            continue
        lower_src = src.lower()
        if _is_facebook_ui_image_url(src):
            continue
        if _is_avatar_img_element(img):
            continue

        try:
            w = int(img.get_attribute("width") or "0")
            h = int(img.get_attribute("height") or "0")
        except ValueError:
            w = h = 0

        if w and h and (w < 80 or h < 80):
            continue

        data_perflog = (img.get_attribute("data-imgperflogname") or "").lower()
        if not any(token in data_perflog for token in ("mediagridphoto", "storyphoto")) and not any(
            token in lower_src for token in ("/photos/", "photo.php", "fbid=")
        ):
            continue

        if src not in image_urls:
            image_urls.append(src)

    fb_post_id = None
    try:
        anchors = container.find_elements(By.CSS_SELECTOR, "a[href*='story.php'], a[href*='/permalink/']")
        for a in anchors:
            href = a.get_attribute("href")
            if href:
                extracted_id = extract_post_id(href)
                if extracted_id:
                    fb_post_id = extracted_id
                    break
    except Exception:
        pass

    if not body and not image_urls:
        return None

    return author, fb_post_time, body, body_el, image_urls, fb_post_id

def install_copy_link_hook(driver):
    js_hook = """
    if (!window.__copy_link_interceptor) {
        window.__last_copied_text = null;
        window.__copy_link_interceptor = true;
        
        // Intercept Navigator Clipboard API calls
        if (navigator.clipboard && navigator.clipboard.writeText) {
            var origWriteText = navigator.clipboard.writeText;
            navigator.clipboard.writeText = function(text) {
                window.__last_copied_text = text;
                return origWriteText.apply(this, arguments);
            };
        }
        
        // Intercept legacy document.execCommand('copy') calls
        var origExec = document.execCommand;
        document.execCommand = function(command, showUI, value) {
            if (command && command.toLowerCase() === 'copy') {
                // Try to find active/selected text
                var activeEl = document.activeElement;
                if (activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA')) {
                    window.__last_copied_text = activeEl.value;
                } else {
                    var sel = window.getSelection();
                    if (sel) { window.__last_copied_text = sel.toString(); }
                }
            }
            return origExec.apply(this, arguments);
        };
        console.log("Clipboard hooks successfully installed");
    }
    """
    try:
        driver.execute_script(js_hook)
    except Exception as e:
        log(f"[driver] Error installing clipboard hook: {e}")

def get_permalink_via_copy_link(driver, card_element, timeout: int = 10):
    try:
        # Reset last copied text
        driver.execute_script("window.__last_copied_text = null;")
    except Exception as e:
        log(f"[nav] Failed to reset copied text hook: {e}")
        return None, None

    try:
        # Scroll to card
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", card_element)
        time.sleep(1)
        
        more_btn = card_element.find_element(
            By.XPATH,
            ".//div[@aria-label='More options' or @aria-label='Actions' or @aria-label='More'] | .//span[@aria-label='More']"
        )
        driver.execute_script("arguments[0].click();", more_btn)
        time.sleep(random.uniform(2, 4))
    except Exception as e:
        log(f"[nav] Failed finding/clicking actions menu for card_element: {e}")
        return None, None

    # Locate 'Copy link' in the active menu/dialog container (Part G)
    try:
        copy_btn = None

        # Find the most recently opened menu/modal container
        menu_container = None
        menu_selectors = [
            "[role='menu']",
            "[role='dialog']",
            "[aria-modal='true']",
            "[data-testid='contextual_layer']",
        ]
        for menu_sel in menu_selectors:
            menus = driver.find_elements(By.CSS_SELECTOR, menu_sel)
            visible = [m for m in menus if m.is_displayed()]
            if visible:
                # Last visible one is the most recently opened
                menu_container = visible[-1]
                log(f"[nav] Copy link: found menu container ({menu_sel})")
                break

        if menu_container:
            # Search within the menu container only
            for sel in ["span", "div", "a", "button"]:
                elems = menu_container.find_elements(By.CSS_SELECTOR, sel)
                for el in elems:
                    txt = (el.text or "").strip().lower()
                    if txt == "copy link" or txt == "copy link to post":
                        copy_btn = el
                        break
                if copy_btn:
                    break

            if not copy_btn:
                # XPATH within container
                try:
                    copy_btn = menu_container.find_element(
                        By.XPATH,
                        ".//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='copy link']"
                    )
                except Exception:
                    pass

        if not copy_btn:
            # Fallback to page-wide search (with warning)
            log("[nav] Copy link: no menu container found, falling back to page-wide search")
            for sel in ["span", "div", "a", "button"]:
                elems = driver.find_elements(By.CSS_SELECTOR, sel)
                for el in elems:
                    try:
                        if not el.is_displayed():
                            continue
                    except Exception:
                        continue
                    txt = (el.text or "").strip().lower()
                    if "copy link" in txt:
                        copy_btn = el
                        break
                if copy_btn:
                    break

            if not copy_btn:
                copy_btn = driver.find_element(
                    By.XPATH,
                    "//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='copy link']"
                )

        log(f"[nav] Clicking 'Copy link' button ('{copy_btn.text}')")
        driver.execute_script("arguments[0].click();", copy_btn)
        time.sleep(2)
    except Exception as e:
        log(f"[nav] Failed finding/clicking 'Copy link': {e}")
        # Dismiss menu by clicking card
        try:
            driver.execute_script("arguments[0].click();", card_element)
        except Exception:
            pass
        return None, None

    # Retrieve copied text
    start_time = time.time()
    copied_url = None
    while time.time() - start_time < timeout:
        try:
            val = driver.execute_script("return window.__last_copied_text;")
            if val:
                copied_url = val.strip()
                break
        except Exception:
            pass
        time.sleep(0.5)

    if not copied_url:
        log("[nav] Timeout waiting for 'Copy link' hook to capture URL")
        return None, None

    log(f"[nav] Intercepted link via clipboard hook: {copied_url}")
    fb_post_id = extract_post_id(copied_url)
    canonical = canonicalize_url(copied_url)
    return canonical, fb_post_id

def click_into_post(driver, card_element, author: str, *, timeout: int = 10):
    try:
        start_url = driver.current_url
    except Exception:
        return None, None

    try:
        selectors = [
            "a[href*='story.php']",
            "a[href*='/permalink/']",
            "a[href*='/posts/']",
            "a[href*='/groups/'][href*='/posts/']",
            "a[href*='/photos/']",
            "a[href*='/videos/']",
            "a[href*='fbid=']"
        ]
        anchors = []
        for sel in selectors:
            try:
                anchors.extend(card_element.find_elements(By.CSS_SELECTOR, sel))
            except Exception:
                pass
    except StaleElementReferenceException:
        log("[nav] Card element went stale before we could find anchors; skipping")
        anchors = []

    # Deduplicate keeping original order
    seen_hrefs = set()
    unique_anchors = []
    for a in anchors:
        try:
            href = a.get_attribute("href")
            if href and href not in seen_hrefs:
                seen_hrefs.add(href)
                unique_anchors.append(a)
        except Exception:
            pass

    if unique_anchors:
        link_el = unique_anchors[0]
        try:
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", link_el)
        except Exception:
            pass

        try:
            driver.execute_script("arguments[0].click();", link_el)
        except StaleElementReferenceException:
            log("[nav] Link element became stale during click; skipping anchor path")
        except Exception as e:
            log(f"[nav] Error clicking story/permalink link: {e}")
        else:
            try:
                WebDriverWait(driver, timeout).until(EC.url_changes(start_url))
            except Exception:
                try:
                    current = driver.current_url
                except Exception:
                    current = None
                log(f"[nav] URL did not change after clicking link; start='{start_url}', current='{current}'")
            else:
                try:
                    current_raw = driver.current_url
                    current = canonicalize_url(current_raw)
                except Exception:
                    current_raw = current = None

                fb_post_id = extract_post_id(current_raw or "") if current_raw else None
                log(f"[nav] URL after click: raw='{current_raw}', canonical='{current}', fb_post_id={fb_post_id}")

                try:
                    driver.back()
                    time.sleep(2)
                except Exception as e:
                    log(f"[nav] Failed to navigate back to feed after anchor click: {e}")
                return current, fb_post_id

    log("[nav] No usable story/permalink anchor inside card; trying Copy link fallback")
    return get_permalink_via_copy_link(driver, card_element, timeout=timeout)

def find_matching_keyword(text: str, keywords: list[str]) -> str | None:
    if not text or not keywords:
        return None
    lower_text = normalize_fb_ui_text(text)
    for word in keywords:
        w_clean = word.strip().lower()
        if not w_clean:
            continue
        # Use regex boundary matching
        pattern = r"\b" + re.escape(w_clean) + r"\b"
        if re.search(pattern, lower_text):
            return word
    return None

def find_matching_keyword_in_labels(labels: list[str], keywords: list[str]) -> str | None:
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


def check_post_link_validity(driver, url: str) -> bool:
    try:
        driver.get(url)
        time.sleep(3.0)
        body_text = ""
        try:
            body_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:
            pass
        
        unavailable_phrases = [
            "content isn't available",
            "link you followed may have expired",
            "page isn't available",
            "attachment unavailable",
            "content not found",
            "link may be broken",
            "page not found"
        ]
        for phrase in unavailable_phrases:
            if phrase in body_text:
                return False
        return True
    except Exception as e:
        log(f"[validity] Error checking validity for {url}: {e}")
        return True

def verify_matched_links_validity(driver, conn):
    log("[validity] Checking validity of recently matched post links...")
    cur = conn.cursor()
    forty_eight_hours_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=48)).isoformat()
    try:
        cur.execute(
            """
            SELECT id, url, author FROM posts 
            WHERE matched_keyword IS NOT NULL 
              AND (link_valid IS NULL OR link_valid = 1)
              AND created_at > ?
            ORDER BY created_at DESC
            LIMIT 5
            """,
            (forty_eight_hours_ago,)
        )
        posts_to_check = cur.fetchall()
        if not posts_to_check:
            log("[validity] No recent matched posts to verify.")
            return
            
        for row in posts_to_check:
            post_id, url, author = row
            if not url:
                continue
            log(f"[validity] Checking link for post #{post_id} by {author}...")
            is_valid = check_post_link_validity(driver, url)
            
            if not is_valid:
                log(f"[validity]   Post #{post_id} link is INVALID (deleted or unavailable)")
                cur.execute("UPDATE posts SET link_valid = 0 WHERE id = ?", (post_id,))
            else:
                log(f"[validity]   Post #{post_id} link is still valid")
                cur.execute("UPDATE posts SET link_valid = 1 WHERE id = ?", (post_id,))
            conn.commit()
    except sqlite3.Error as e:
        log(f"[validity] Database error during link validity check: {e}")
