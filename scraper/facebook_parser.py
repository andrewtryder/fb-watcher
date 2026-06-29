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
from scraper.browser import UI_NOISE_TOKENS, dump_screenshot_for_debug, dump_dom_via_js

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
    cleaned = text.strip()
    return cleaned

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

def _dedupe_elements(elements):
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

def collect_post_containers(driver):
    log("[scrape] Collecting post containers from feed (no scrolling)...")
    
    # Strategy 1: Primary Mobile Selector
    try:
        primary_containers = driver.find_elements(
            By.XPATH,
            "//div[@data-tracking-duration-id and "
            ".//div[starts-with(@data-testid, 'post-profile-image')] and "
            ".//span[contains(@class,'f2') and contains(@class,'a')] and "
            ".//span[contains(@class,'f5')]]"
        )
        if primary_containers:
            log(f"[scrape] Strategy 1 (Primary XPath) found {len(primary_containers)} candidates")
            return _dedupe_elements(primary_containers)
    except Exception as e:
        log(f"[scrape] Strategy 1 failed: {e}")

    # Fallback strategies
    fallbacks = [
        ("Strategy 2 (div[role='article'])", By.CSS_SELECTOR, "div[role='article']", False),
        ("Strategy 3 (div[data-ad-preview='message'])", By.CSS_SELECTOR, "div[data-ad-preview='message']", True),
        ("Strategy 4 (div[data-ad-rendering-role='story_message'])", By.CSS_SELECTOR, "div[data-ad-rendering-role='story_message']", True),
        ("Strategy 5 (div[data-pagelet^='FeedUnit_'])", By.CSS_SELECTOR, "div[data-pagelet^='FeedUnit_']", False),
        ("Strategy 6 (Combined CSS)", By.CSS_SELECTOR, "div[role='article'], div[data-ad-preview='message'], div[data-pagelet^='FeedUnit_']", True),
    ]

    for name, by, query, climb in fallbacks:
        try:
            elements = driver.find_elements(by, query)
            if elements:
                log(f"[scrape] {name} found {len(elements)} raw elements")
                resolved = []
                for el in elements:
                    if climb:
                        resolved.append(_find_post_ancestor(el))
                    else:
                        resolved.append(el)
                deduped = _dedupe_elements(resolved)
                if deduped:
                    log(f"[scrape] {name} resolved to {len(deduped)} deduplicated post containers")
                    return deduped
        except Exception as e:
            log(f"[scrape] {name} failed: {e}")

    log("[scrape] All post container strategies found 0 candidates")
    return []

def expand_post_text(driver, container) -> bool:
    """
    Find and click 'See more' or 'Show more' controls inside a specific post container.
    Returns True if at least one expansion click was attempted/succeeded.
    """
    xpaths = [
        ".//div[@role='button'][contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'see more') or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'show more')]",
        ".//a[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'see more') or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'show more')]",
        ".//span[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'see more') or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'show more')]"
    ]
    
    clicked_any = False
    for xpath in xpaths:
        try:
            buttons = container.find_elements(By.XPATH, xpath)
            for btn in buttons:
                # Scroll the button into view
                try:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
                    time.sleep(0.5)
                except Exception as scroll_err:
                    log(f"[scrape] Scroll for see-more failed: {scroll_err}")
                
                # Try clicking using normal Selenium click
                try:
                    btn.click()
                    clicked_any = True
                    log("[scrape] Clicked 'See more' expansion button via Selenium click")
                    time.sleep(random.uniform(0.5, 1.0))
                except Exception:
                    # Fallback to JS click
                    try:
                        driver.execute_script("arguments[0].click();", btn)
                        clicked_any = True
                        log("[scrape] Clicked 'See more' expansion button via JS click fallback")
                        time.sleep(random.uniform(0.5, 1.0))
                    except Exception as click_err:
                        log(f"[scrape] See-more click failed: {click_err}")
        except Exception as e:
            log(f"[scrape] Error finding see-more buttons with path '{xpath}': {e}")
            
    return clicked_any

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

    # 3. Body text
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
        native_texts = []
        for div in soup.find_all("div"):
            classes = div.get("class", [])
            if classes and any("native-text" in c for c in classes):
                txt = div.get_text().strip()
                if txt and txt != author:
                    lower = txt.lower()
                    if any(tok in lower for tok in UI_NOISE_TOKENS) and len(txt) < 60:
                        continue
                    native_texts.append(txt)
        if native_texts:
            body_raw = max(native_texts, key=len)

    if not body_raw:
        auto_dirs = []
        for div in soup.select("div[dir='auto']"):
            if div.find_parent(["button", "a"]):
                continue
            txt = div.get_text().strip()
            if txt and txt != author:
                lower = txt.lower()
                if any(tok in lower for tok in UI_NOISE_TOKENS) and len(txt) < 60:
                    continue
                auto_dirs.append(txt)
        if auto_dirs:
            body_raw = max(auto_dirs, key=len)

    body = clean_body(body_raw)

    # 4. Image URLs
    image_urls = []
    for img in soup.find_all("img"):
        src = img.get("src")
        if not src:
            continue
        lower_src = src.lower()
        if "emoji.php" in lower_src:
            continue
        if lower_src.startswith("data:image/svg+xml"):
            continue
        if "/rsrc.php/" in lower_src:
            continue
        try:
            w = int(img.get("width", "0"))
            h = int(img.get("height", "0"))
        except ValueError:
            w = h = 0
            
        if w and h and (w < 80 or h < 80):
            continue
            
        if src not in image_urls:
            image_urls.append(src)

    # 5. Candidate post ID
    fb_post_id = None
    anchor_selectors = [
        "a[href*='story.php']",
        "a[href*='/permalink/']",
        "a[href*='/posts/']",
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
                    break
        if fb_post_id:
            break

    return author, fb_post_time, body, image_urls, fb_post_id

def extract_post_from_container(container):
    try:
        html = container.get_attribute("outerHTML")
        if html:
            snapshot_data = _extract_post_from_html_snapshot(html)
            if snapshot_data:
                author, fb_post_time, body, image_urls, fb_post_id = snapshot_data
                if author and (body or image_urls):
                    log(f"[scrape] Successfully extracted post from HTML snapshot: author='{author}'")
                    return author, fb_post_time, body, None, image_urls, fb_post_id
    except Exception as e:
        log(f"[scrape] HTML snapshot parsing failed, falling back to Selenium: {e}")

    # Fallback to pure Selenium-based extraction
    return _extract_post_from_container_selenium(container)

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
        if "emoji.php" in lower_src:
            continue
        if lower_src.startswith("data:image/svg+xml"):
            continue
        if "/rsrc.php/" in lower_src:
            continue

        try:
            w = int(img.get_attribute("width") or "0")
            h = int(img.get_attribute("height") or "0")
        except ValueError:
            w = h = 0

        if w and h and (w < 80 or h < 80):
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

    # Locate 'Copy link' in modal sheet
    try:
        copy_btn = None
        for sel in ["span", "div", "a", "button"]:
            elems = driver.find_elements(By.CSS_SELECTOR, sel)
            for el in elems:
                txt = (el.text or "").strip().lower()
                if "copy link" in txt:
                    copy_btn = el
                    break
            if copy_btn:
                break

        if not copy_btn:
            # Try XPATH fallback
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
    lower_text = text.lower()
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
