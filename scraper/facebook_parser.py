# scraper/facebook_parser.py
import re
import urllib.parse
import time
import random
import datetime as dt
import sqlite3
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

def extract_post_id(url: str | None):
    if not url:
        return None
    match = POST_ID_RE.search(url)
    if match:
        return match.group(1)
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

def collect_post_containers(driver):
    log("[scrape] Collecting post containers from feed (no scrolling)...")
    try:
        containers = driver.find_elements(
            By.XPATH,
            "//div[@data-tracking-duration-id and "
            ".//div[starts-with(@data-testid, 'post-profile-image')] and "
            ".//span[contains(@class,'f2') and contains(@class,'a')] and "
            ".//span[contains(@class,'f5')]]"
        )
    except Exception as e:
        log(f"[scrape] Error while finding post containers: {e}")
        containers = []
    log(f"[scrape] Found {len(containers)} candidate post containers on feed page")
    return containers

def extract_post_from_container(container):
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

def get_permalink_via_copy_link(driver, author: str, timeout: int = 10):
    try:
        # Reset last copied text
        driver.execute_script("window.__last_copied_text = null;")
    except Exception as e:
        log(f"[nav] Failed to reset copied text hook: {e}")
        return None, None

    # Try to find 'More' or 'Actions' button for this author's card
    # Usually matches: //div[@data-tracking-duration-id][.//span[contains(text(), 'author')]]//div[@aria-label='More options' or @aria-label='Actions']
    try:
        card = driver.find_element(
            By.XPATH,
            f"//div[@data-tracking-duration-id and .//span[contains(@class,'f2') and contains(@class,'a') and contains(text(),'{author}')]]"
        )
    except Exception:
        log(f"[nav] Could not locate feed card for author '{author}' to invoke Copy link menu")
        return None, None

    try:
        # Scroll to card
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", card)
        time.sleep(1)
        
        more_btn = card.find_element(
            By.XPATH,
            ".//div[@aria-label='More options' or @aria-label='Actions' or @aria-label='More'] | .//span[@aria-label='More']"
        )
        driver.execute_script("arguments[0].click();", more_btn)
        time.sleep(random.uniform(2, 4))
    except Exception as e:
        log(f"[nav] Failed finding/clicking actions menu for '{author}': {e}")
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
            driver.execute_script("arguments[0].click();", card)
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
        anchors = card_element.find_elements(
            By.CSS_SELECTOR,
            "a[href*='story.php'], a[href*='/permalink/']"
        )
    except StaleElementReferenceException:
        log("[nav] Card element went stale before we could find anchors; skipping")
        anchors = []

    if anchors:
        link_el = anchors[0]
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
    return get_permalink_via_copy_link(driver, author, timeout=timeout)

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
