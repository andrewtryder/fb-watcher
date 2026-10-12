# scraper/permalink_resolver.py
"""Permalink resolution and link validity verification for Facebook posts.

Provides clipboard hook installation, permalink extraction via menus/anchors,
constructed permalink validation, and background post validity checking.

Validation never treats Selenium exceptions or timeouts as successful. When a
constructed URL is accepted without live verification it is stored as
``unverified`` so notifications can still deep-link without navigating the
active feed driver away from the group page.
"""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
import time
from typing import Any, Literal

from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from scraper.logging import log
from scraper.post_identity import (
    canonicalize_url,
    construct_group_post_url,
    extract_post_id,
    is_facebook_home_url,
    is_group_homepage_url,
    is_post_permalink,
    is_reliable_post_id,
    urls_refer_to_same_post,
)

LinkStatus = Literal["valid", "unverified", "invalid", "unavailable"]
ValidityResult = Literal["valid", "invalid", "unavailable", "unknown"]

_UNAVAILABLE_PHRASES = (
    "content isn't available",
    "this content isn't available",
    "link you followed may have expired",
    "page isn't available",
    "attachment unavailable",
    "content not found",
    "link may be broken",
    "page not found",
    "the link you followed may be broken",
)

_LOGIN_PHRASES = (
    "log into facebook",
    "log in to facebook",
    "log in to continue",
    "create new account",
    "forgotten password",
)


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


def _ensure_copy_link_hook(driver: Any) -> bool:
    """Reinstall the clipboard hook if a navigation wiped the previous page JS."""
    try:
        installed = driver.execute_script("return !!window.__copy_link_interceptor;")
        if installed:
            return True
    except Exception:
        pass
    install_copy_link_hook(driver)
    try:
        return bool(driver.execute_script("return !!window.__copy_link_interceptor;"))
    except Exception:
        return False


def _safe_current_url(driver: Any) -> str | None:
    try:
        return driver.current_url
    except Exception:
        return None


def _classify_loaded_page(driver: Any, requested_url: str) -> ValidityResult:
    """Inspect the currently loaded page after navigating to ``requested_url``.

    Compares requested vs final post identity. A requested permalink that lands
    on an unrelated post, group home, or Facebook home is ``invalid``. Login /
    deleted-content destinations are ``unavailable``. When the final URL looks
    like a post but identity cannot be established, returns ``unknown``.
    """
    try:
        current = _safe_current_url(driver) or ""
    except Exception:
        return "unknown"

    if not current:
        return "unknown"

    current_lower = current.lower()
    if "login" in current_lower or "/checkpoint/" in current_lower:
        return "unavailable"

    body_text = ""
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text.lower()
    except Exception as e:
        log(f"[validity] Could not read body text for {requested_url}: {e}")
        return "unknown"

    for phrase in _LOGIN_PHRASES:
        if phrase in body_text:
            return "unavailable"

    for phrase in _UNAVAILABLE_PHRASES:
        if phrase in body_text:
            return "unavailable"

    if is_group_homepage_url(current) or is_facebook_home_url(current):
        return "invalid"

    same_post = urls_refer_to_same_post(requested_url, current)
    if same_post is True:
        return "valid"
    if same_post is False:
        # Different post ID, group/home redirect, or other known-unrelated destination.
        return "invalid"
    # Ambiguous identity (e.g. opaque share tokens without comparable IDs).
    return "unknown"


def _restore_feed_window(
    driver: Any,
    *,
    original_handle: str | None,
    feed_url: str | None,
    opened_handle: str | None,
) -> None:
    """Close a temporary validation tab and restore the original feed context."""
    try:
        handles = list(driver.window_handles)
    except Exception:
        handles = []

    if opened_handle and opened_handle in handles:
        try:
            driver.switch_to.window(opened_handle)
            driver.close()
        except Exception as e:
            log(f"[validity] Failed closing validation tab: {e}")

    try:
        handles = list(driver.window_handles)
    except Exception:
        handles = []

    target = original_handle if original_handle in handles else (handles[0] if handles else None)
    if target:
        try:
            driver.switch_to.window(target)
        except Exception as e:
            log(f"[validity] Failed switching back to feed window: {e}")

    if feed_url:
        current = _safe_current_url(driver)
        if current != feed_url:
            try:
                driver.get(feed_url)
                time.sleep(1.0)
            except Exception as e:
                log(f"[validity] Failed restoring feed URL '{feed_url}': {e}")


def _read_page_load_timeout(driver: Any) -> float | None:
    """Best-effort read of the driver's current page-load timeout in seconds."""
    try:
        timeouts = getattr(driver, "timeouts", None)
        if timeouts is not None:
            page_load = getattr(timeouts, "page_load", None)
            if page_load is not None:
                return float(page_load)
    except Exception:
        pass
    getter = getattr(driver, "get_page_load_timeout", None)
    if callable(getter):
        try:
            return float(getter())
        except Exception:
            pass
    return None


def _restore_page_load_timeout(driver: Any, previous_timeout: float | None) -> None:
    """Restore a previously captured page-load timeout, if one was saved."""
    if previous_timeout is None:
        return
    setter = getattr(driver, "set_page_load_timeout", None)
    if not callable(setter):
        return
    try:
        setter(float(previous_timeout))
    except Exception as e:
        log(f"[validity] Failed restoring page_load_timeout={previous_timeout}: {e}")


def inspect_post_link_validity(driver: Any, url: str, *, timeout: float = 8.0) -> ValidityResult:
    """Validate a post URL without permanently leaving the active feed window.

    Opens a temporary tab when possible. Selenium errors, timeouts, and
    inconclusive pages return ``unknown`` — never a successful validation.

    Any temporary page-load timeout change is restored in ``finally``, including
    failure paths, so the shared scraper driver keeps its original timeout
    (typically 60s from browser setup).
    """
    if not url or not is_post_permalink(url):
        return "invalid"

    feed_url = _safe_current_url(driver)
    try:
        original_handle = driver.current_window_handle
        original_handles = list(driver.window_handles)
    except Exception as e:
        log(f"[validity] Cannot capture window state before validating {url}: {e}")
        return "unknown"

    opened_handle = None
    previous_page_load_timeout = _read_page_load_timeout(driver)
    timeout_mutated = False
    try:
        before = set(original_handles)
        try:
            driver.execute_script("window.open('about:blank', '_blank');")
            time.sleep(0.2)
            after = list(driver.window_handles)
            new_handles = [h for h in after if h not in before]
            if not new_handles:
                log(f"[validity] Could not open validation tab for {url}; treating as unknown")
                return "unknown"
            opened_handle = new_handles[-1]
            driver.switch_to.window(opened_handle)
        except Exception as e:
            log(f"[validity] Validation tab open failed for {url}: {e}")
            return "unknown"

        setter = getattr(driver, "set_page_load_timeout", None)
        if callable(setter):
            try:
                setter(timeout)
                timeout_mutated = True
            except Exception as e:
                log(f"[validity] Could not set temporary page_load_timeout: {e}")

        try:
            driver.get(url)
        except Exception as e:
            log(f"[validity] Navigation error for {url}: {e}")
            return "unknown"

        deadline = time.time() + timeout
        last_result: ValidityResult = "unknown"
        while time.time() < deadline:
            last_result = _classify_loaded_page(driver, url)
            if last_result in ("valid", "invalid", "unavailable"):
                return last_result
            time.sleep(0.4)
        return last_result
    except Exception as e:
        log(f"[validity] Error checking validity for {url}: {e}")
        return "unknown"
    finally:
        if timeout_mutated:
            # Prefer the captured prior value; fall back to the scraper's configured 60s.
            _restore_page_load_timeout(
                driver, 60.0 if previous_page_load_timeout is None else previous_page_load_timeout
            )
        _restore_feed_window(
            driver,
            original_handle=original_handle,
            feed_url=feed_url,
            opened_handle=opened_handle,
        )


def check_post_link_validity(driver: Any, url: str) -> bool | None:
    """Compatibility wrapper around :func:`inspect_post_link_validity`.

    Returns:
        ``True`` when verified valid, ``False`` when invalid/unavailable,
        ``None`` when verification is unknown (errors/timeouts).
    """
    result = inspect_post_link_validity(driver, url)
    if result == "valid":
        return True
    if result in ("invalid", "unavailable"):
        return False
    return None


def get_permalink_via_copy_link(driver: Any, card_element: Any, timeout: int = 10) -> tuple[str | None, str | None]:
    """Click post actions menu, trigger 'Copy link', and intercept the URL."""
    if not _ensure_copy_link_hook(driver):
        log("[nav] Copy link hook unavailable; cannot capture clipboard URL")
        return None, None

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
    canonical = canonicalize_url(copied_url)
    if not canonical or not is_post_permalink(canonical):
        log(f"[nav] Copied URL rejected (not a post permalink): {copied_url}")
        return None, None
    fb_post_id = extract_post_id(canonical)
    return canonical, fb_post_id


def click_into_post(driver: Any, card_element: Any, author: str, *, timeout: int = 10) -> tuple[str | None, str | None]:
    """Find and navigate a post anchor (or fall back to Copy link) to retrieve permalink."""
    del author  # retained for call-site compatibility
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
            "a[href*='/share/']",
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
            if href and href not in seen_hrefs and is_post_permalink(href):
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

        navigated = False
        try:
            driver.execute_script("arguments[0].click();", link_el)
            navigated = True
        except StaleElementReferenceException:
            log("[nav] Link element became stale during click; skipping anchor path")
        except Exception as e:
            log(f"[nav] Error clicking story/permalink link: {e}")

        if navigated:
            current_raw = None
            current = None
            try:
                WebDriverWait(driver, timeout).until(EC.url_changes(start_url))
            except Exception:
                current_raw = _safe_current_url(driver)
                log(f"[nav] URL did not change after clicking link; start='{start_url}', current='{current_raw}'")
            else:
                current_raw = _safe_current_url(driver)
                current = canonicalize_url(current_raw) if current_raw else None
                fb_post_id = extract_post_id(current_raw or "") if current_raw else None
                log(f"[nav] URL after click: raw='{current_raw}', canonical='{current}', fb_post_id={fb_post_id}")

            # Always attempt to restore the feed after an in-place navigation.
            try:
                if _safe_current_url(driver) != start_url:
                    driver.back()
                    time.sleep(2)
                if start_url and _safe_current_url(driver) != start_url:
                    driver.get(start_url)
                    time.sleep(1.5)
                    _ensure_copy_link_hook(driver)
            except Exception as e:
                log(f"[nav] Failed to navigate back to feed after anchor click: {e}")
                try:
                    if start_url:
                        driver.get(start_url)
                        time.sleep(1.5)
                        _ensure_copy_link_hook(driver)
                except Exception as restore_err:
                    log(f"[nav] Hard restore of feed URL failed: {restore_err}")

            if current and is_post_permalink(current):
                return current, extract_post_id(current)
            if current_raw and is_post_permalink(current_raw):
                canon = canonicalize_url(current_raw)
                return canon, extract_post_id(canon)

    log("[nav] No usable story/permalink anchor inside card; trying Copy link fallback")
    return get_permalink_via_copy_link(driver, card_element, timeout=timeout)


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
            result = inspect_post_link_validity(driver, url)

            if result in ("invalid", "unavailable"):
                log(f"[validity]   Post #{post_id} link is INVALID ({result})")
                cur.execute("UPDATE posts SET link_valid = 0 WHERE id = ?", (post_id,))
            elif result == "valid":
                log(f"[validity]   Post #{post_id} link is still valid")
                cur.execute("UPDATE posts SET link_valid = 1 WHERE id = ?", (post_id,))
            else:
                log(f"[validity]   Post #{post_id} link validity unknown; leaving link_valid unchanged")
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

    Resolution order:
    1. Trustworthy HTML/timestamp permalink already extracted from the card
    2. Construct ``/groups/.../posts/{id}/`` when group + post IDs are reliable
       (stored as ``unverified`` — no feed navigation required)
    3. Menu → Copy link / in-card anchor navigation with feed restoration

    Returns:
        (url, effective_fb_post_id, link_status, link_source, link_error)
    """
    if candidate_url:
        canon = canonicalize_url(candidate_url)
        if canon and is_post_permalink(canon):
            post_id = extract_post_id(canon) or fb_post_id_from_card
            source = "timestamp_anchor" if "story.php" in canon else "html_anchor"
            if "story.php" in (candidate_url or "") or "story.php" in canon:
                source = "timestamp_anchor"
            return canon, post_id, "valid", source, None
        log(f"[scrape]   Ignoring non-post candidate_url: {candidate_url}")

    reliable_id = fb_post_id_from_card if is_reliable_post_id(fb_post_id_from_card, group_url=group_url) else None
    constructed_url = construct_group_post_url(group_url, reliable_id)
    if constructed_url:
        # Do not navigate the active feed driver merely to construct/accept this URL.
        log(f"[scrape]   Using constructed permalink without feed navigation: {constructed_url}")
        return constructed_url, reliable_id, "unverified", "constructed_from_post_id", None

    url, fb_post_id = click_into_post(driver, refreshed_container, author or "")
    if url and is_post_permalink(url):
        return url, fb_post_id or reliable_id, "valid", "copy_link", None
    if url:
        return None, reliable_id, "invalid", "copy_link", "resolved URL was not a post permalink"

    return None, reliable_id or fb_post_id_from_card, "unavailable", "unavailable", "post permalink unavailable"


__all__ = [
    "install_copy_link_hook",
    "get_permalink_via_copy_link",
    "click_into_post",
    "inspect_post_link_validity",
    "check_post_link_validity",
    "verify_matched_links_validity",
    "resolve_candidate_permalink",
]
