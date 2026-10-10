# scraper/permalink_resolver.py
"""Permalink resolution and link validity verification for Facebook posts.

Provides clipboard hook installation, permalink extraction via menus/anchors,
constructed permalink validation, and background post validity checking.
"""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
import time
from typing import Any

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from scraper.logging import log
from scraper.post_identity import canonicalize_url, construct_group_post_url, extract_post_id


def install_copy_link_hook(driver: Any) -> None:
    """Install JavaScript clipboard hook to capture text from 'Copy link' actions."""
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


def get_permalink_via_copy_link(driver: Any, card_element: Any, timeout: int = 10) -> tuple[str | None, str | None]:
    """Click post actions menu, trigger 'Copy link', and intercept the URL."""
    try:
        driver.execute_script("window.__last_copied_text = null;")
    except Exception as e:
        log(f"[nav] Failed to reset copied text hook: {e}")
        return None, None

    try:
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", card_element)
        time.sleep(1)

        more_btn = card_element.find_element(
            By.XPATH,
            ".//div[@aria-label='More options' or @aria-label='Actions' or @aria-label='More'] | .//span[@aria-label='More']",
        )
        driver.execute_script("arguments[0].click();", more_btn)
        time.sleep(random.uniform(2, 4))
    except Exception as e:
        log(f"[nav] Failed finding/clicking actions menu for card_element: {e}")
        return None, None

    try:
        copy_btn = None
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
                menu_container = visible[-1]
                log(f"[nav] Copy link: found menu container ({menu_sel})")
                break

        if menu_container:
            for sel in ["span", "div", "a", "button"]:
                elems = menu_container.find_elements(By.CSS_SELECTOR, sel)
                for el in elems:
                    txt = (el.text or "").strip().lower()
                    if txt in ("copy link", "copy link to post"):
                        copy_btn = el
                        break
                if copy_btn:
                    break

            if not copy_btn:
                try:
                    copy_btn = menu_container.find_element(
                        By.XPATH,
                        ".//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='copy link']",
                    )
                except Exception:
                    pass

        if not copy_btn:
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
                    "//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='copy link']",
                )

        log(f"[nav] Clicking 'Copy link' button ('{copy_btn.text}')")
        driver.execute_script("arguments[0].click();", copy_btn)
        time.sleep(2)
    except Exception as e:
        log(f"[nav] Failed finding/clicking 'Copy link': {e}")
        try:
            driver.execute_script("arguments[0].click();", card_element)
        except Exception:
            pass
        return None, None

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


def click_into_post(driver: Any, card_element: Any, author: str, *, timeout: int = 10) -> tuple[str | None, str | None]:
    """Find and navigate a post anchor (or fall back to Copy link) to retrieve permalink."""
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
            "a[href*='fbid=']",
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


def check_post_link_validity(driver: Any, url: str) -> bool:
    """Check if a URL leads to a valid Facebook post or an unavailable/broken error page."""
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
            "page not found",
        ]
        for phrase in unavailable_phrases:
            if phrase in body_text:
                return False
        return True
    except Exception as e:
        log(f"[validity] Error checking validity for {url}: {e}")
        return True


def verify_matched_links_validity(driver: Any, conn: sqlite3.Connection) -> None:
    """Check validity of recently matched post links in the background."""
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
            (forty_eight_hours_ago,),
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


def resolve_candidate_permalink(
    driver: Any,
    group_url: str,
    refreshed_container: Any,
    author: str | None,
    candidate_url: str | None,
    fb_post_id_from_card: str | None,
) -> tuple[str | None, str | None, str, str, str | None]:
    """Resolve permalink URL, post ID, status, source, and error for a candidate post.

    Returns:
        (url, effective_fb_post_id, link_status, link_source, link_error)
    """
    if candidate_url:
        source = "timestamp_anchor" if "story.php" in candidate_url else "html_anchor"
        return candidate_url, fb_post_id_from_card, "valid", source, None

    constructed_url = construct_group_post_url(group_url, fb_post_id_from_card)
    if constructed_url:
        try:
            if check_post_link_validity(driver, constructed_url):
                return constructed_url, fb_post_id_from_card, "valid", "constructed_from_post_id", None
            log(f"[scrape]   Constructed permalink failed validation: {constructed_url}")
            try:
                driver.back()
                time.sleep(1)
            except Exception:
                pass
        except Exception as e:
            log(f"[scrape]   Constructed permalink validation failed: {e}")

    url, fb_post_id = click_into_post(driver, refreshed_container, author or "")
    if url:
        return url, fb_post_id or fb_post_id_from_card, "valid", "copy_link", None

    return None, fb_post_id_from_card, "unavailable", "unavailable", "post permalink unavailable"


__all__ = [
    "install_copy_link_hook",
    "get_permalink_via_copy_link",
    "click_into_post",
    "check_post_link_validity",
    "verify_matched_links_validity",
    "resolve_candidate_permalink",
]
