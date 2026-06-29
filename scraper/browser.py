# scraper/browser.py
import os
import time
import random
import json
import datetime as dt
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
)
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import undetected_chromedriver as uc

from scraper.logging import log, log_event
from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version

CHECKPOINT_PHRASES = [
    "verification code",
    "enter the code",
    "sent to your",
    "confirm your identity",
    "try another way",
    "security code",
    "two-factor",
    "2-factor",
    "approve this login",
]

UI_NOISE_TOKENS = [
    "write a comment",
    "comment as",
    "view previous comments",
    "view more comments",
    "previous comments",
    "comments",
    "top contributor",
    "rising contributor",
    "new contributor",
    "get the best experience on the app",
    "loading",
    "join group",
    "suggested for you",
    "your group suggestions",
    "friends are members",
    "posts a day",
]

def get_cookies_json_path() -> str:
    import scraper.config as config
    return getattr(config, "COOKIES_JSON_PATH", "cookies.json")

def get_chrome_profile_path() -> str:
    import scraper.config as config
    return getattr(config, "CHROME_PROFILE_PATH", "/app/chrome-profile")

def get_login_debug_dir() -> str:
    import scraper.config as config
    return getattr(config, "LOGIN_DEBUG_DIR", "data/debug/login")

def get_headless() -> bool:
    import scraper.config as config
    return getattr(config, "HEADLESS", False)

def get_fb_email() -> str:
    import scraper.config as config
    return getattr(config, "FB_EMAIL", "")

def get_fb_password() -> str:
    import scraper.config as config
    return getattr(config, "FB_PASSWORD", "")

def cleanup_chrome_profile_locks():
    profile_path = get_chrome_profile_path()
    if not profile_path or not os.path.isdir(profile_path):
        return
    log(f"[driver] Checking for stale lock files in Chrome profile: {profile_path}")
    lock_files = ["SingletonLock", "SingletonSocket", "SingletonCookie", "lock"]
    for lock_name in lock_files:
        lock_path = os.path.join(profile_path, lock_name)
        if os.path.lexists(lock_path):
            try:
                log(f"[driver] Removing stale Chrome lock file: {lock_path}")
                if os.path.islink(lock_path) or os.path.isfile(lock_path):
                    os.unlink(lock_path)
                elif os.path.isdir(lock_path):
                    import shutil
                    shutil.rmtree(lock_path)
            except Exception as e:
                log(f"[driver]   Failed to remove lock {lock_path}: {e}")


def ensure_driver(current_driver, max_attempts: int = 5, delay_seconds: int = 4):
    if current_driver is not None:
        try:
            # Check if driver is still responsive
            _ = current_driver.current_url
            return current_driver
        except Exception:
            try:
                current_driver.quit()
            except Exception:
                pass
            current_driver = None

    cleanup_chrome_profile_locks()

    chrome_version = get_chrome_major_version()
    if chrome_version:
        log(f"[driver] Auto-detected Chrome major version: {chrome_version}")
    else:
        log("[driver] Could not auto-detect Chrome version; letting undetected-chromedriver self-detect.")

    last_exc = None
    headless = get_headless()
    profile_path = get_chrome_profile_path()
    
    for attempt in range(1, max_attempts + 1):
        try:
            options = uc.ChromeOptions()
            if headless:
                options.headless = True
                options.add_argument("--headless=new")
                
            if profile_path:
                options.user_data_dir = os.path.abspath(profile_path)

            options.add_argument('--no-sandbox')
            options.add_argument('--disable-dev-shm-usage')
            options.add_argument('--disable-gpu')
            options.add_argument('--window-size=1280,720')
            
            # Low-memory settings
            options.add_argument('--disable-extensions')
            options.add_argument('--disable-background-networking')
            options.add_argument('--disable-background-timer-throttling')
            options.add_argument('--disable-renderer-backgrounding')
            options.add_argument('--disable-sync')
            options.add_argument('--mute-audio')
            options.add_argument('--disable-blink-features=AutomationControlled')
            options.add_argument(f"--user-agent={MOBILE_USER_AGENT}")

            options.add_experimental_option('prefs', {
                'profile.default_content_setting_values.notifications': 2,
                'profile.password_manager_enabled': False,
                'credentials_enable_service': False
            })

            log(
                f"[driver] Launching local Chrome using undetected-chromedriver, "
                f"headless={headless}, profile={profile_path}, "
                f"attempt {attempt}/{max_attempts}"
            )
            driver = uc.Chrome(
                options=options,
                user_data_dir=os.path.abspath(profile_path) if profile_path else None,
                headless=headless,
                use_subprocess=True,
                version_main=chrome_version
            )
            try:
                ua = driver.execute_script("return navigator.userAgent;")
                log(f"[driver] navigator.userAgent = {ua}")
            except Exception as e:
                log(f"[driver] Could not read navigator.userAgent: {e}")

            log(f"[driver] Connected, session id={driver.session_id}")
            inject_cookies_from_file(driver)
            
            # Record successful browser start
            log_event("INFO", "browser", "browser_startup_success", "Chrome instance started successfully", {"session_id": driver.session_id})
            return driver
        except Exception as e:
            last_exc = e
            log(f"[driver] Failed to launch Chrome (attempt {attempt}/{max_attempts}): {e}")
            log_event("ERROR", "browser", "browser_startup_failure", str(e), {"attempt": attempt})
            time.sleep(delay_seconds)

    raise RuntimeError(
        f"Could not launch Chrome after {max_attempts} attempts: {last_exc}"
    )

def inject_cookies_from_file(driver) -> int:
    cookies_path = get_cookies_json_path()
    if not os.path.exists(cookies_path):
        log(f"[driver] cookies.json not found at {cookies_path}")
        return 0

    log(f"[driver] Found cookies.json at {cookies_path}. Injecting cookies...")
    driver.get(FACEBOOK_MOBILE_URL)
    time.sleep(2)
    with open(cookies_path) as f:
        cookies_list = json.load(f)

    injected = 0
    for cookie in cookies_list:
        cleaned_cookie = {
            "name": cookie["name"],
            "value": cookie["value"],
            "domain": cookie.get("domain", ".facebook.com"),
            "path": cookie.get("path", "/"),
            "secure": cookie.get("secure", True),
        }
        if "expiry" in cookie:
            cleaned_cookie["expiry"] = int(cookie["expiry"])
        try:
            driver.add_cookie(cleaned_cookie)
            injected += 1
        except Exception as ce:
            log(f"[driver]   Failed to add cookie {cookie['name']}: {ce}")
    log(f"[driver] Successfully injected {injected} cookies.")
    return injected

def reinject_cookies_and_refresh(driver, target_url: str | None = None) -> bool:
    if inject_cookies_from_file(driver) == 0:
        return False
    if target_url:
        driver.get(target_url)
    else:
        driver.refresh()
    time.sleep(random.uniform(3, 5))
    is_ok, reason = check_session_status(driver)
    if is_ok:
        log("[session] Session restored after cookie re-injection.")
        return True
    log(f"[session] Cookie re-injection did not restore session: {reason}")
    return False

def save_cookies_after_login(driver):
    try:
        cookies = driver.get_cookies()
        fb_cookies = [c for c in cookies if "facebook.com" in c.get("domain", "")]
        cookies_path = get_cookies_json_path()
        with open(cookies_path, "w") as f:
            json.dump(fb_cookies, f, indent=2)
        log(f"[login] Saved {len(fb_cookies)} fresh cookies to {cookies_path}")
    except Exception as e:
        log(f"[login] Failed to save cookies after login: {e}")

def set_input_value_react_compat(driver, element, value):
    try:
        js_code = """
        var input = arguments[0];
        var val = arguments[1];
        var nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        nativeSetter.call(input, val);
        var ev1 = new Event('input', { bubbles: true });
        input.dispatchEvent(ev1);
        var ev2 = new Event('change', { bubbles: true });
        input.dispatchEvent(ev2);
        """
        driver.execute_script(js_code, element, value)
        log("[login] Programmatically set input value React-compatibly via JS")
    except Exception as e:
        log(f"[login] React-compatible JS input set failed: {e}. Falling back to standard JS set.")
        try:
            driver.execute_script("arguments[0].value = arguments[1];", element, value)
            driver.execute_script("arguments[0].dispatchEvent(new Event('input', { bubbles: true }));", element)
            driver.execute_script("arguments[0].dispatchEvent(new Event('change', { bubbles: true }));", element)
        except Exception as e2:
            log(f"[login] Standard JS input set fallback failed: {e2}")

def dismiss_continue_as_dialog(driver) -> bool:
    try:
        dialogs = driver.find_elements(By.CSS_SELECTOR, "[role='dialog']")
        for dialog in dialogs:
            dialog_text = (dialog.text or "").lower()
            if "continue as" not in dialog_text and "log into another account" not in dialog_text:
                continue

            log("[login] Found 'Continue as' dialog. Attempting to click Continue...")
            dump_screenshot_for_debug(driver, "/tmp/fb_continue_dialog.png")
            dump_dom_via_js(driver, "/tmp/fb_continue_dialog.html")

            for sel in ["button", "[role='button']", "a", "div"]:
                try:
                    buttons = dialog.find_elements(By.CSS_SELECTOR, sel)
                    for btn in buttons:
                        btn_text = (btn.text or "").strip().lower()
                        aria_label = (btn.get_attribute("aria-label") or "").strip().lower()
                        if btn_text == "continue" or aria_label == "continue":
                            log(f"[login] Clicking dialog button: '{btn.text}' using CSS selector '{sel}' (aria-label: '{aria_label}')")
                            try:
                                btn.click()
                            except Exception as ce:
                                log(f"[login] Standard click failed on dialog button: {ce}")
                            try:
                                driver.execute_script("arguments[0].click();", btn)
                            except Exception as je:
                                log(f"[login] JS click failed on dialog button: {je}")
                            
                            time.sleep(random.uniform(4, 6))
                            log(f"[login] Clicked Continue. Current URL: {driver.current_url}")
                            dump_screenshot_for_debug(driver, "/tmp/fb_after_continue.png")
                            dump_dom_via_js(driver, "/tmp/fb_after_continue.html")
                            return True
                except Exception as e:
                    log(f"[login] Failed clicking selector '{sel}': {e}")
                    continue

            # Fallback XPATH
            try:
                continues = dialog.find_elements(
                    By.XPATH,
                    ".//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='continue']"
                )
                if continues:
                    log(f"[login] Clicking fallback continue element: '{continues[0].text}'")
                    try:
                        continues[0].click()
                    except Exception as ce:
                        log(f"[login] Standard click on fallback failed: {ce}")
                    try:
                        driver.execute_script("arguments[0].click();", continues[0])
                    except Exception as je:
                        log(f"[login] JS click on fallback failed: {je}")
                    
                    time.sleep(random.uniform(4, 6))
                    dump_screenshot_for_debug(driver, "/tmp/fb_after_continue.png")
                    dump_dom_via_js(driver, "/tmp/fb_after_continue.html")
                    return True
            except Exception as e:
                log(f"[login] Fallback continue XPATH failed: {e}")

    except Exception as e:
        log(f"[login] Error trying to dismiss Continue dialog: {e}")
    return False

def attempt_auto_login(driver, conn=None) -> bool:
    email = get_fb_email()
    password = get_fb_password()
    if not email or not password:
        log("[login] FB_EMAIL or FB_PASSWORD not configured. Cannot auto re-login.")
        return False

    log(f"[login] Attempting auto re-login with email: {email[:3]}***")
    capture_login_debug(driver, "pre_login")
    dump_screenshot_for_debug(driver, "/tmp/fb_pre_login.png")
    dump_dom_via_js(driver, "/tmp/fb_pre_login.html")

    try:
        pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")
        email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")

        if not pass_inputs:
            log("[login] No password field on current page. Navigating to m.facebook.com/login/")
            driver.get("https://m.facebook.com/login/")
            time.sleep(random.uniform(4, 6))
            pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")
            email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")

        if not pass_inputs:
            log("[login] Could not find password input field even after navigation")
            dump_screenshot_for_debug(driver, "/tmp/fb_login_fail.png")
            dump_dom_via_js(driver, "/tmp/fb_login_fail.html")
            return False

        if email_inputs:
            email_field = email_inputs[0]
            try:
                email_field.click()
                time.sleep(random.uniform(0.1, 0.3))
            except Exception as ce:
                log(f"[login] Warning: could not click email field: {ce}")
            
            email_field.clear()
            time.sleep(random.uniform(0.3, 0.8))
            for char in email:
                email_field.send_keys(char)
                time.sleep(random.uniform(0.05, 0.15))
            log("[login] Typed email address")
            set_input_value_react_compat(driver, email_field, email)

        pass_field = pass_inputs[0]
        try:
            pass_field.click()
            time.sleep(random.uniform(0.1, 0.3))
        except Exception as ce:
            log(f"[login] Warning: could not click password field: {ce}")

        pass_field.clear()
        time.sleep(random.uniform(0.3, 0.8))
        for char in password:
            pass_field.send_keys(char)
            time.sleep(random.uniform(0.05, 0.15))
        log("[login] Typed password")
        set_input_value_react_compat(driver, pass_field, password)

        time.sleep(random.uniform(0.5, 1.5))
        capture_login_debug(driver, "after_credentials")

        login_clicked = False
        try:
            log("[login] Pressing Enter on password field to submit...")
            pass_field.send_keys(Keys.RETURN)
            login_clicked = True
        except Exception as enter_err:
            log(f"[login] Enter key on password field failed: {enter_err}")

        if not login_clicked:
            try:
                log("[login] Dispatching JS Enter keypress event on password field...")
                driver.execute_script(
                    "var e = new KeyboardEvent('keydown', "
                    "{key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true}); "
                    "arguments[0].dispatchEvent(e);",
                    pass_field,
                )
                login_clicked = True
            except Exception as js_enter_err:
                log(f"[login] JS Enter keypress dispatch failed: {js_enter_err}")

        if not login_clicked:
            button_selectors = [
                "div[role='button'][aria-label='Log in']",
                "[role='button'][aria-label='Log in']",
                "[aria-label='Log in']",
                "button[name='login']",
                "button[type='submit']",
                "input[type='submit']",
                "button[data-testid='royal_login_button']",
                "button[value='Log In']",
                "button",
                "[role='button']"
            ]
            for selector in button_selectors:
                try:
                    elements = driver.find_elements(By.CSS_SELECTOR, selector)
                    for btn in elements:
                        btn_text = (btn.text or "").strip().lower()
                        aria_label = (btn.get_attribute("aria-label") or "").strip().lower()
                        name = (btn.get_attribute("name") or "").strip().lower()
                        
                        if "log in" in btn_text or "log in" in aria_label or "login" in name or "submit" in name or "login" in btn_text:
                            log(f"[login] Clicking login button via CSS selector '{selector}' ('{btn.text}')")
                            try:
                                btn.click()
                            except Exception as ce:
                                log(f"[login] Standard click on login button failed: {ce}")
                            try:
                                driver.execute_script("arguments[0].click();", btn)
                            except Exception as je:
                                log(f"[login] JS click on login button failed: {je}")
                            login_clicked = True
                            break
                    if login_clicked:
                        break
                except Exception as click_err:
                    log(f"[login] Selector '{selector}' click failed: {click_err}")
                    continue

        if not login_clicked:
            try:
                log("[login] Attempting JS button click fallback...")
                login_clicked = driver.execute_script(
                    "var btn = document.querySelector('[aria-label=\"Log in\"]') || "
                    "document.querySelector('[role=\"button\"][aria-label=\"Log in\"]') || "
                    "Array.from(document.querySelectorAll('[role=\"button\"], button, div')).find(el => { "
                    "  var txt = (el.textContent || '').toLowerCase();"
                    "  var lbl = (el.getAttribute('aria-label') || '').toLowerCase();"
                    "  return txt.includes('log in') || lbl.includes('log in');"
                    "});"
                    "if (btn) { btn.click(); return true; } return false;"
                )
            except Exception as js_err:
                log(f"[login] JS button click fallback failed: {js_err}")

        if not login_clicked:
            try:
                log("[login] Attempting JS form submit fallback...")
                submitted = driver.execute_script(
                    "var form = document.querySelector('form'); if (form) { form.submit(); return true; } return false;"
                )
                if submitted:
                    login_clicked = True
            except Exception as e:
                log(f"[login] JS form submit fallback failed: {e}")

        if not login_clicked:
            log("[login] All submission methods failed.")
            dump_screenshot_for_debug(driver, "/tmp/fb_login_fail.png")
            dump_dom_via_js(driver, "/tmp/fb_login_fail.html")
            return False

        log("[login] Waiting for login to complete (up to 45s)...")
        for i in range(45):
            time.sleep(1)
            try:
                checkpoint = detect_risk_checkpoint(driver)
                if checkpoint:
                    log(f"[login] Risk checkpoint detected during wait: {checkpoint}")
                    capture_login_debug(driver, "checkpoint_detected")
                    # Import dynamically to avoid circular references
                    from scraper.notifications import send_alert
                    if conn is not None:
                        send_alert(conn, "login_checkpoint", f"{checkpoint}. Manual cookie sync may be required.", subject_prefix="Login Checkpoint")
                    return False
                new_url = driver.current_url.lower()
                if "login" not in new_url and "checkpoint" not in new_url and "recover" not in new_url:
                    is_ok_now, _ = check_session_status(driver)
                    if is_ok_now:
                        log(f"[login] Navigated away from login page to: {driver.current_url}")
                        break
            except Exception:
                pass

        time.sleep(random.uniform(2, 4))
        capture_login_debug(driver, "post_submit")
        dump_screenshot_for_debug(driver, "/tmp/fb_post_login.png")
        dump_dom_via_js(driver, "/tmp/fb_post_login.html")

        checkpoint = detect_risk_checkpoint(driver)
        if checkpoint:
            log(f"[login] Auto re-login blocked by risk checkpoint: {checkpoint}")
            from scraper.notifications import send_alert
            if conn is not None:
                send_alert(conn, "login_checkpoint", f"{checkpoint}. Manual cookie sync may be required.", subject_prefix="Login Checkpoint")
            return False

        is_ok, reason = check_session_status(driver)
        if is_ok:
            log("[login] Auto re-login SUCCEEDED!")
            save_cookies_after_login(driver)
            from scraper.notifications import send_alert
            if conn is not None:
                now_str = dt.datetime.now(dt.UTC).isoformat()
                send_alert(conn, "auto_relogin", f"The scraper automatically re-logged in at {now_str}.", subject_prefix="Auto Re-Login")
            return True
        else:
            log(f"[login] Auto re-login FAILED. Still not OK: {reason}")
            capture_login_debug(driver, "session_check_fail")
            from scraper.notifications import send_alert
            if conn is not None:
                send_alert(conn, "login_failed", f"Auto re-login failed. Reason: {reason}.", subject_prefix="Login Failed")
            return False

    except Exception as e:
        log(f"[login] Auto re-login exception: {e}")
        capture_login_debug(driver, "session_check_fail")
        import scraper.config as config
        honeybadger_key = getattr(config, "honeybadger_key", None)
        if honeybadger_key:
            from honeybadger import honeybadger
            honeybadger.notify(e)
        return False

def ensure_on_group_feed(driver, group_url: str):
    try:
        current = driver.current_url
    except Exception:
        current = ""

    if not current or "facebook.com" not in current:
        log(f"[nav] Loading group feed fresh: {group_url}")
        driver.get(group_url)
        time.sleep(5)
    elif group_url and group_url not in current:
        log(f"[nav] Navigating from {current} to {group_url}")
        driver.get(group_url)
        time.sleep(5)
    else:
        log(f"[nav] Refreshing group page: {group_url}")
        driver.refresh()
        time.sleep(random.uniform(3, 6))

def check_session_status(driver) -> tuple[bool, str]:
    try:
        checkpoint = detect_risk_checkpoint(driver)
        if checkpoint:
            return False, checkpoint

        url = driver.current_url.lower()
        if "login" in url or "checkpoint" in url or "/recover" in url:
            return False, f"Logged out or redirected to login/checkpoint URL: {driver.current_url}"

        try:
            email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")
            pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass']")
            if email_inputs or pass_inputs:
                return False, f"Login form detected on page (email inputs: {len(email_inputs)}, password inputs: {len(pass_inputs)})"
        except Exception:
            pass

        try:
            dialogs = driver.find_elements(By.CSS_SELECTOR, "[role='dialog']")
            for dialog in dialogs:
                dialog_text = (dialog.text or "").lower()
                if "continue as" in dialog_text or "log into another account" in dialog_text:
                    return False, "'Continue as' identity dialog detected on page."
        except Exception:
            pass

        page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        if "captcha" in page_text or "confirm your identity" in page_text or "prove you're not a robot" in page_text:
            return False, "CAPTCHA / Identity Verification detected on page."

        login_phrases = [
            "log in to continue",
            "log into facebook",
            "enter your password",
            "continue to log in",
            "log in to see posts",
            "log in to join the conversation",
            "see more from",
        ]
        for phrase in login_phrases:
            if phrase in page_text:
                return False, f"Login interstitial detected: '{phrase}' found on page."

        return True, "OK"
    except Exception as e:
        return True, f"OK (status check failed: {e})"

def detect_risk_checkpoint(driver) -> str | None:
    try:
        url = driver.current_url.lower()
        if "checkpoint" in url:
            return f"SMS_CHECKPOINT: checkpoint URL ({driver.current_url})"
        page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        for phrase in CHECKPOINT_PHRASES:
            if phrase in page_text:
                return f"SMS_CHECKPOINT: '{phrase}' found on page"
    except Exception:
        pass
    return None

def scroll_feed_adaptive(
    driver,
    target_candidates=None,
    max_scrolls=20,
    base_delay=2.5,
    no_growth_limit=3,
    collector=None
) -> dict:
    log(f"[scrape] Starting adaptive feed scroll. Target candidates: {target_candidates}")
    
    try:
        val = driver.execute_script("return window.innerHeight || document.documentElement.clientHeight || 800;")
        if isinstance(val, (int, float)):
            viewport_height = int(val)
        else:
            viewport_height = 800
    except Exception:
        viewport_height = 800
        
    scroll_step = max(viewport_height, 600)
    
    prev_count = 0
    if collector:
        try:
            prev_count = len(collector(driver))
            log(f"[scrape] Initial candidate count before scroll: {prev_count}")
        except Exception as e:
            log(f"[scrape] Error running initial collector check: {e}")
            
    scrolls_done = 0
    no_growth_streak = 0
    stopped_reason = "max_scrolls"
    
    for i in range(max_scrolls):
        if target_candidates is not None and prev_count >= target_candidates:
            stopped_reason = "target_reached"
            log(f"[scrape] Stopping scroll early: candidate count {prev_count} reached target {target_candidates}")
            break
            
        try:
            current_y = driver.execute_script("return window.pageYOffset || document.documentElement.scrollTop || 0;")
            target_y = current_y + scroll_step
            
            driver.execute_script(f"window.scrollTo(0, {target_y // 2});")
            time.sleep(0.5)
            driver.execute_script(f"window.scrollTo(0, {target_y});")
            
            delay = random.uniform(base_delay * 0.7, base_delay * 1.4)
            time.sleep(delay)
            
            scrolls_done += 1
            new_y = driver.execute_script("return window.pageYOffset || document.documentElement.scrollTop || 0;")
            
            curr_count = prev_count
            if collector:
                try:
                    curr_count = len(collector(driver))
                except Exception as e:
                    log(f"[scrape] Error running collector check during scroll: {e}")
                    
            delta = curr_count - prev_count
            if delta > 0:
                no_growth_streak = 0
            else:
                no_growth_streak += 1
                
            log(
                f"[scrape] Scroll {scrolls_done}/{max_scrolls}: scrolled to y={new_y}, "
                f"candidates={curr_count} (delta={delta:+d}), streak={no_growth_streak}"
            )
            
            prev_count = curr_count
            
            if no_growth_streak >= no_growth_limit:
                stopped_reason = "no_growth"
                log(f"[scrape] Stopping scroll early: candidate count did not grow for {no_growth_limit} scrolls")
                break
        except Exception as e:
            stopped_reason = f"error: {str(e)}"
            log(f"[scrape] Error during scroll #{i+1}: {e}")
            break
            
    res = {
        "scrolls": scrolls_done,
        "final_candidate_count": prev_count,
        "no_growth_streak": no_growth_streak,
        "stopped_reason": stopped_reason
    }
    log(f"[scrape] Adaptive scroll finished: {res}")
    return res

def scroll_feed(driver, count=15, delay=2.5, target_candidates=None, no_growth_limit=3, collector=None):
    log(f"[scrape] Scrolling down feed {count} times to load more posts...")
    scroll_feed_adaptive(
        driver,
        target_candidates=target_candidates,
        max_scrolls=count,
        base_delay=delay,
        no_growth_limit=no_growth_limit,
        collector=collector
    )

def dump_dom_via_js(driver, path="/tmp/fb_dom_dump.html"):
    try:
        html = driver.execute_script("return document.documentElement.outerHTML;")
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        log(f"[debug] Wrote JS DOM dump to {path}")
        if path != "/tmp/fb_dom_dump.html":
            try:
                with open("/tmp/fb_dom_dump.html", "w", encoding="utf-8") as f:
                    f.write(html)
            except Exception:
                pass
    except Exception as e:
        log(f"[debug] Failed to dump DOM: {e}")

def dump_screenshot_for_debug(driver, path="/tmp/fb_last_page.png"):
    try:
        png = driver.get_screenshot_as_png()
        with open(path, "wb") as f:
            f.write(png)
        log(f"[debug] Wrote viewport screenshot to {path}")
        if path != "/tmp/fb_last_page.png":
            try:
                with open("/tmp/fb_last_page.png", "wb") as f:
                    f.write(png)
            except Exception:
                pass
    except Exception as e:
        log(f"[debug] Failed to dump screenshot: {e}")

def capture_login_debug(driver, step: str) -> tuple[str, str] | None:
    try:
        debug_dir = get_login_debug_dir()
        os.makedirs(debug_dir, exist_ok=True)
        ts = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        png_path = os.path.join(debug_dir, f"{ts}_{step}.png")
        html_path = os.path.join(debug_dir, f"{ts}_{step}.html")
        dump_screenshot_for_debug(driver, png_path)
        dump_dom_via_js(driver, html_path)
        log(f"[login-debug] Saved artifacts for step '{step}': {png_path}, {html_path}")
        return png_path, html_path
    except Exception as e:
        log(f"[login-debug] Failed to capture step '{step}': {e}")
        return None

def cleanup_temp_files():
    import shutil
    import tempfile
    
    tmp_dir = tempfile.gettempdir()
    log(f"[cleanup] Starting temporary files cleanup in {tmp_dir}")
    try:
        now = time.time()
        count_files = 0
        count_dirs = 0
        for item in os.listdir(tmp_dir):
            item_path = os.path.join(tmp_dir, item)
            is_chrome_temp = (
                item.startswith("com.google.Chrome") or
                item.startswith(".org.chromium") or
                item.startswith("chromedriver_") or
                "fb_dom_dump" in item
            )
            if is_chrome_temp:
                try:
                    mtime = os.path.getmtime(item_path)
                    if now - mtime > 900:
                        if os.path.isdir(item_path):
                            shutil.rmtree(item_path)
                            count_dirs += 1
                        else:
                            os.remove(item_path)
                            count_files += 1
                except Exception:
                    pass
        log(f"[cleanup] Cleaned up {count_dirs} directories and {count_files} files in {tmp_dir}")
    except Exception as e:
        log(f"[cleanup] Error during temporary files cleanup: {e}")

