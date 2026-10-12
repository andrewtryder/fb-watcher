# scraper/facebook_parser.py
"""Selenium-based Facebook DOM container discovery, ranking, and extraction.

Coordinates post card DOM element identification, ranking, 'See more' text
expansion, and card extraction. Delegates pure HTML parsing to `html_parser`,
image/media filtering to `media_parser`, identity/signatures to `post_identity`,
matching to `matching_rules`, and permalinks to `permalink_resolver`.
"""

from __future__ import annotations

import random
import re
import time
from bs4 import BeautifulSoup

from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
)
from selenium.webdriver.common.by import By

from scraper.browser import UI_NOISE_TOKENS
from scraper.html_parser import (
    _FREECYCLE_TERMS,
    _UI_NOISE_BODY_REJECT,
    _extract_post_from_html_snapshot,
    _is_ignorable_time_char,
    _score_body_text_candidate,
    clean_body,
    clean_time,
    is_valid_post_body_candidate,
    looks_like_timestamp_only,
    normalize_fb_ui_text,
)
from scraper.logging import log
from scraper.matching_rules import (
    check_keyword_filters,
    find_matching_keyword,
    find_matching_keyword_in_labels,
)
from scraper.media_parser import (
    _anchor_points_to_profile,
    _candidate_media_from_soup,
    _has_story_photo_evidence,
    _img_inside_story_area,
    _is_avatar_image,
    _is_avatar_img_element,
    _is_facebook_ui_image_url,
    extract_media_urls_from_html_snapshot,
    filter_display_media_urls,
    repeated_weak_media_norms_from_html_snapshots,
    suppress_repeated_media_urls,
    suppress_repeated_weak_media_urls,
)
from scraper.permalink_resolver import (
    check_post_link_validity,
    click_into_post,
    get_permalink_via_copy_link,
    install_copy_link_hook,
    resolve_candidate_permalink,
    verify_matched_links_validity,
)
from scraper.post_identity import (
    POST_ID_RE,
    canonicalize_url,
    construct_group_post_url,
    expand_signature_aliases,
    extract_post_id,
    is_post_permalink,
    is_reliable_post_id,
    make_post_signature,
    normalize_for_signature,
    normalize_image_url_for_signature,
    normalize_media_url,
    select_best_permalink,
)


def _element_fingerprint(element) -> str:
    """Best-effort unique fingerprint for a Selenium WebElement in DOM."""
    try:
        return element.id
    except Exception:
        return ""


def _score_post_container(element) -> int:
    """Score a candidate post container. Higher = more likely to be the real post card."""
    score = 0
    try:
        parent = getattr(element, "parent", None)
        if parent and hasattr(parent, "execute_script"):
            attrs_js = parent.execute_script(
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
                element,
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
        parent = getattr(candidate, "parent", None)
        if parent and hasattr(parent, "execute_script"):
            return bool(parent.execute_script("return arguments[0].contains(arguments[1]);", candidate, other))
    except Exception:
        pass
    return False


def _get_element_bounding_rect(element) -> tuple[int, int, int, int] | None:
    """Return (left, top, width, height) rounded to nearest 5px, or None on failure."""
    try:
        parent = getattr(element, "parent", None)
        if parent and hasattr(parent, "execute_script"):
            rect = parent.execute_script(
                "var r = arguments[0].getBoundingClientRect();return [r.left, r.top, r.width, r.height];",
                element,
            )
            if rect and len(rect) == 4:

                def _r(v):
                    return round(v / 5) * 5

                return (_r(rect[0]), _r(rect[1]), _r(rect[2]), _r(rect[3]))
    except Exception:
        pass
    return None


def _dedupe_and_rank_post_containers(elements) -> list:
    """Deduplicate post container candidates using a layered fingerprint approach."""
    fingerprint_to_element: dict[str, tuple[int, object]] = {}

    for el in elements:
        fps: list[str] = []

        # Layer 1: post ID from anchors
        try:
            anchors = el.find_elements(
                By.CSS_SELECTOR,
                "a[href*='story.php'], a[href*='/permalink/'], a[href*='/posts/'],"
                " a[href*='/groups/'], a[href*='/photos/'], a[href*='/videos/']",
            )
            for a in anchors:
                href = a.get_attribute("href")
                if href and is_post_permalink(href):
                    pid = extract_post_id(href)
                    if pid and is_reliable_post_id(pid):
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
            fps.append(f"idx:{id(el)}")

        score = _score_post_container(el)
        fp = fps[0]

        if fp not in fingerprint_to_element:
            fingerprint_to_element[fp] = (score, el)
        else:
            existing_score, existing_el = fingerprint_to_element[fp]
            if score > existing_score:
                log(
                    f"[scrape] Dedupe: replacing lower-scored container for fp '{fp[:50]}' (score {existing_score}→{score})"
                )
                fingerprint_to_element[fp] = (score, el)
            else:
                log(
                    f"[scrape] Dedupe: dropping lower-scored duplicate (fp '{fp[:50]}', score {score} vs {existing_score})"
                )

    sorted_items = sorted(fingerprint_to_element.values(), key=lambda t: t[0], reverse=True)
    return [el for _, el in sorted_items]


def _dedupe_elements(elements):
    """Simple Selenium-ID-only dedupe."""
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
        parent = getattr(element, "parent", None)
        if parent and hasattr(parent, "execute_script"):
            ancestor = parent.execute_script(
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
                element,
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
    """Collect and merge post containers from all selector strategies."""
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
        (
            "Strategy 4 (data-ad-rendering-role='story_message')",
            By.CSS_SELECTOR,
            "div[data-ad-rendering-role='story_message']",
            True,
        ),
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
    """Find and click 'See more' / 'Show more' controls inside a specific post container."""
    _CLIMB_JS = """
    var el = arguments[0];
    var actionable = el.closest('button, a, [role="button"], [tabindex]');
    return actionable || el;
    """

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


def make_container_identity(container) -> dict:
    """Compute stable dictionary identity for a post container."""
    identity = {
        "fb_post_id": None,
        "candidate_url": None,
        "author": None,
        "timestamp": None,
        "body_prefix": None,
        "bounding_rect": None,
        "element_id": None,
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
                for div in soup.find_all("div"):
                    classes = div.get("class", [])
                    if classes and any("native-text" in c for c in classes):
                        txt = div.get_text().strip()
                        if txt:
                            body_raw = txt
                            break
            if not body_raw:
                for div in soup.select("div[dir='auto']"):
                    txt = div.get_text().strip()
                    if txt:
                        body_raw = txt
                        break
            if body_raw:
                identity["body_prefix"] = body_raw[:50].strip()

            hrefs: list[str] = []
            preferred: list[str] = []
            for a in soup.select(
                "a[href*='/permalink/'], a[href*='/posts/'], a[href*='story.php'], "
                "a[href*='/share/'], a[href*='photo.php'], a[href*='/photos/'], a[href*='/videos/']"
            ):
                href = a.get("href")
                if not href:
                    continue
                hrefs.append(href)
                aria = (a.get("aria-label") or "").lower()
                text = (a.get_text() or "").lower()
                if a.find("abbr") or "ago" in aria or "ago" in text or "yesterday" in aria:
                    preferred.append(href)
            candidate_url, fb_post_id, _source = select_best_permalink(hrefs, preferred_hrefs=preferred)
            identity["fb_post_id"] = fb_post_id
            identity["candidate_url"] = candidate_url
    except Exception as e:
        log(f"[identity] Error computing container identity: {e}")

    return identity


def container_matches_identity(container, identity: dict) -> bool:
    """Check if candidate container matches recorded identity dictionary."""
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
    """Re-collect post containers and find the best match using the stable identity."""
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


def extract_post_from_container(container):
    """Extract post fields from a container element.

    Tries HTML snapshot parsing first, falling back to Selenium DOM extraction.
    Returns:
        (author, fb_post_time, body, body_el, image_urls, fb_post_id, candidate_url)
        or None if extraction fails or content is missing.
    """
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
    return result


def _extract_post_from_container_selenium(container):
    """Fallback Selenium extraction traversing live WebElement tree."""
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
            ")]",
        )
    except Exception:
        time_divs = []

    for div in time_divs:
        aria = (div.get_attribute("aria-label") or "").strip()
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
        text_blocks = container.find_elements(By.XPATH, ".//div[contains(@class,'native-text')]")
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
    candidate_url = None
    try:
        anchors = container.find_elements(
            By.CSS_SELECTOR,
            "a[href*='story.php'], a[href*='/permalink/'], a[href*='/posts/'], a[href*='/share/']",
        )
        hrefs = []
        preferred = []
        for a in anchors:
            href = a.get_attribute("href")
            if not href:
                continue
            hrefs.append(href)
            aria = (a.get_attribute("aria-label") or "").lower()
            text = (a.text or "").lower()
            if "ago" in aria or "ago" in text or "yesterday" in aria:
                preferred.append(href)
        candidate_url, fb_post_id, _source = select_best_permalink(hrefs, preferred_hrefs=preferred)
    except Exception:
        pass

    if not body and not image_urls:
        return None

    return author, fb_post_time, body, body_el, image_urls, fb_post_id, candidate_url


__all__ = [
    # Re-exported from post_identity
    "POST_ID_RE",
    "extract_post_id",
    "canonicalize_url",
    "construct_group_post_url",
    "is_post_permalink",
    "is_reliable_post_id",
    "select_best_permalink",
    "normalize_for_signature",
    "normalize_image_url_for_signature",
    "normalize_media_url",
    "make_post_signature",
    "expand_signature_aliases",
    # Re-exported from media_parser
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
    # Re-exported from html_parser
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
    # Re-exported from matching_rules
    "find_matching_keyword",
    "find_matching_keyword_in_labels",
    "check_keyword_filters",
    # Re-exported from permalink_resolver
    "install_copy_link_hook",
    "get_permalink_via_copy_link",
    "click_into_post",
    "check_post_link_validity",
    "verify_matched_links_validity",
    "resolve_candidate_permalink",
    # Core Selenium container operations
    "_element_fingerprint",
    "_score_post_container",
    "_element_contains_other",
    "_get_element_bounding_rect",
    "_dedupe_and_rank_post_containers",
    "_dedupe_elements",
    "_find_post_ancestor",
    "_collect_with_strategy",
    "collect_post_containers",
    "expand_post_text",
    "make_container_identity",
    "container_matches_identity",
    "refresh_container_after_dom_change",
    "extract_post_from_container",
    "_extract_post_from_container_selenium",
]
