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

def classify_login_page(driver) -> str:
    try:
        url = driver.current_url.lower()
        if "checkpoint" in url:
            return "checkpoint"
        if "captcha" in url:
            return "captcha"
            
        page_text = ""
        try:
            page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:
            pass
            
        for phrase in CHECKPOINT_PHRASES:
            if phrase in page_text:
                return "checkpoint"
                
        if "captcha" in page_text or "confirm your identity" in page_text or "prove you're not a robot" in page_text or "security check" in page_text:
            return "captcha"
            
        lock_phrases = ["account has been locked", "your account was locked", "account is disabled", "locked your account", "deactivated your account"]
        for phrase in lock_phrases:
            if phrase in page_text:
                return "account_locked"
                
        rate_phrases = ["too many attempts", "try again later", "rate limit", "temporarily blocked", "please slow down"]
        for phrase in rate_phrases:
            if phrase in page_text:
                return "rate_limited"
                
        bad_pw_phrases = [
            "incorrect password",
            "the password you entered is incorrect",
            "wrong password",
            "invalid password",
            "the password you’ve entered is incorrect"
        ]
        for phrase in bad_pw_phrases:
            if phrase in page_text:
                return "bad_password"
                
        if "continue as" in page_text or "log into another account" in page_text:
            return "continue_as"
            
        if "save your login info" in page_text or "save login info" in page_text:
            return "save_login_info"
            
        if "turn on notifications" in page_text:
            return "notification_prompt"
            
        try:
            email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")
            pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")
            if email_inputs and pass_inputs:
                return "login_form"
            elif pass_inputs:
                return "password_only"
        except Exception:
            pass
            
        feed_elements = driver.find_elements(By.CSS_SELECTOR, "div[role='feed'], a[aria-label='Home'], div[data-pagelet*='Feed']")
        has_login_fields = len(driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")) > 0
        if feed_elements and not has_login_fields:
            return "ok"
            
        try:
            is_ok, _ = check_session_status(driver)
            if is_ok:
                return "ok"
        except Exception:
            pass

        return "unknown"
    except Exception:
        return "unknown"

def dismiss_safe_overlays(driver, context: str = "", attempt_id: str | None = None) -> list[dict]:
    actions = []
    try:
        classification = classify_login_page(driver)
        if classification in ["checkpoint", "captcha", "account_locked"]:
            log(f"[overlay] Skipping overlay dismissal due to page state: {classification}")
            return actions
            
        page_text = ""
        try:
            page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:
            pass
            
        refuse_phrases = CHECKPOINT_PHRASES + ["confirm your identity", "prove you're not a robot", "try another way", "security code", "two-factor", "2-factor", "approve this login", "your account was locked", "account is disabled"]
        for phrase in refuse_phrases:
            if phrase in page_text:
                log(f"[overlay] Refusing to dismiss overlays. Found blocking phrase: '{phrase}'")
                return actions

        dialogs = driver.find_elements(By.CSS_SELECTOR, "[role='dialog'], [role='alertdialog'], #cookie-banner, .cookie_banner")
        for dialog in dialogs:
            try:
                dialog_text = dialog.text or ""
                dialog_text_lower = dialog_text.lower()
                
                if any(p in dialog_text_lower for p in refuse_phrases):
                    log("[overlay] Skipping dialog with checkpoint/security text inside")
                    continue
                    
                buttons = dialog.find_elements(By.CSS_SELECTOR, "button, [role='button'], a, input[type='button'], input[type='submit']")
                for btn in buttons:
                    if not btn.is_displayed():
                        continue
                    btn_text = (btn.text or btn.get_attribute("aria-label") or btn.get_attribute("value") or "").strip()
                    btn_text_lower = btn_text.lower()
                    
                    is_safe = False
                    if btn_text_lower in ["not now", "maybe later", "close", "dismiss", "skip", "ok", "decline optional cookies", "decline", "allow all cookies", "only allow essential cookies"]:
                        is_safe = True
                    elif btn_text_lower == "continue":
                        if "continue as" in dialog_text_lower or "save your login info" in dialog_text_lower or "save login info" in dialog_text_lower:
                            is_safe = True
                            
                    if is_safe:
                        log(f"[overlay] Clicking safe button '{btn_text}' in dialog context '{context}'")
                        try:
                            btn.click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", btn)
                            
                        action = {
                            "overlay_excerpt": dialog_text[:150],
                            "button_clicked": btn_text,
                            "context": context
                        }
                        actions.append(action)
                        time.sleep(random.uniform(1.5, 3))
                        break
            except Exception as de:
                log(f"[overlay] Error in dialog overlay processing: {de}")
                
        if attempt_id and actions:
            from scraper.login_debug import get_login_debug_dir
            attempt_dir = os.path.join(get_login_debug_dir(), attempt_id)
            os.makedirs(attempt_dir, exist_ok=True)
            overlay_file = os.path.join(attempt_dir, "dismissed_overlays.json")
            existing = []
            if os.path.exists(overlay_file):
                try:
                    with open(overlay_file, "r") as f:
                        existing = json.load(f)
                except Exception:
                    pass
            existing.extend(actions)
            with open(overlay_file, "w") as f:
                json.dump(existing, f, indent=2)
    except Exception as e:
        log(f"[overlay] Error in dismiss_safe_overlays: {e}")
    return actions

def attempt_mobile_login(driver, email: str, password: str, conn=None, attempt_id=None) -> bool:
    from scraper.login_debug import record_login_debug_stage
    log("[login] Running mobile login flow...")
    
    try:
        driver.get("https://m.facebook.com/login/")
        time.sleep(random.uniform(4, 6))
    except Exception as e:
        log(f"[login] Mobile navigation failed: {e}")
        return False
        
    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="pre_login_mobile")
        
    try:
        dismiss_safe_overlays(driver, context="mobile_login_cookie_banner", attempt_id=attempt_id)
    except Exception as ce:
        log(f"[login] Mobile cookie banner handling warning: {ce}")
        
    pass_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")
    email_inputs = driver.find_elements(By.CSS_SELECTOR, "input[name='email']")
    
    if not pass_inputs:
        log("[login] Mobile: Could not find password input field")
        return False
        
    if email_inputs:
        email_field = email_inputs[0]
        try:
            email_field.click()
            time.sleep(random.uniform(0.1, 0.3))
        except Exception:
            pass
        email_field.clear()
        time.sleep(random.uniform(0.3, 0.8))
        for char in email:
            email_field.send_keys(char)
            time.sleep(random.uniform(0.05, 0.15))
        set_input_value_react_compat(driver, email_field, email)
        log("[login] Mobile: Entered email")
        
    pass_field = pass_inputs[0]
    try:
        pass_field.click()
        time.sleep(random.uniform(0.1, 0.3))
    except Exception:
        pass
    pass_field.clear()
    time.sleep(random.uniform(0.3, 0.8))
    for char in password:
        pass_field.send_keys(char)
        time.sleep(random.uniform(0.05, 0.15))
    set_input_value_react_compat(driver, pass_field, password)
    log("[login] Mobile: Entered password")
    
    time.sleep(random.uniform(0.5, 1.5))
    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="after_credentials_mobile")
        
    login_clicked = False
    try:
        log("[login] Mobile: Pressing Enter on password field to submit...")
        pass_field.send_keys(Keys.RETURN)
        login_clicked = True
    except Exception as enter_err:
        log(f"[login] Mobile: Enter key on password field failed: {enter_err}")
        
    if not login_clicked:
        button_selectors = [
            "button[name='login']",
            "button[type='submit']",
            "input[type='submit']",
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
                    if "log in" in btn_text or "log in" in aria_label or "login" in name or "submit" in name:
                        log(f"[login] Mobile: Clicking login button via CSS selector '{selector}'")
                        try:
                            btn.click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", btn)
                        login_clicked = True
                        break
                if login_clicked:
                    break
            except Exception:
                continue
                
    if not login_clicked:
        try:
            log("[login] Mobile: Attempting JS form submit fallback...")
            driver.execute_script("var form = document.querySelector('form'); if (form) form.submit();")
            login_clicked = True
        except Exception as e:
            log(f"[login] Mobile: JS form submit failed: {e}")
            
    log("[login] Mobile: Waiting for login to complete (up to 30s)...")
    for i in range(30):
        time.sleep(1)
        checkpoint = detect_risk_checkpoint(driver)
        if checkpoint:
            log(f"[login] Mobile: checkpoint during wait: {checkpoint}")
            break
        url = driver.current_url.lower()
        if "login" not in url and "checkpoint" not in url and "recover" not in url:
            break
            
    time.sleep(random.uniform(2, 4))
    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="post_submit_mobile")
        
    is_ok, reason = check_session_status(driver)
    return is_ok

def attempt_desktop_login(driver, email: str, password: str, conn=None, attempt_id=None) -> bool:
    from scraper.login_debug import record_login_debug_stage
    log("[login] Running desktop login fallback...")
    
    try:
        driver.get("https://www.facebook.com/login/")
        time.sleep(random.uniform(4, 6))
    except Exception as e:
        log(f"[login] Desktop navigation failed: {e}")
        return False
        
    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="pre_login_desktop")
        
    try:
        dismiss_safe_overlays(driver, context="desktop_login_cookie_banner", attempt_id=attempt_id)
    except Exception as ce:
        log(f"[login] Desktop cookie banner handling warning: {ce}")
        
    email_inputs = driver.find_elements(By.CSS_SELECTOR, "#email, input[name='email']")
    pass_inputs = driver.find_elements(By.CSS_SELECTOR, "#pass, input[name='pass'], input[type='password']")
    
    if not pass_inputs:
        log("[login] Desktop: Could not find password input field")
        return False
        
    if email_inputs:
        email_field = email_inputs[0]
        try:
            email_field.click()
            time.sleep(random.uniform(0.1, 0.3))
        except Exception:
            pass
        email_field.clear()
        time.sleep(random.uniform(0.3, 0.8))
        for char in email:
            email_field.send_keys(char)
            time.sleep(random.uniform(0.05, 0.15))
        set_input_value_react_compat(driver, email_field, email)
        log("[login] Desktop: Entered email")
        
    pass_field = pass_inputs[0]
    try:
        pass_field.click()
        time.sleep(random.uniform(0.1, 0.3))
    except Exception:
        pass
    pass_field.clear()
    time.sleep(random.uniform(0.3, 0.8))
    for char in password:
        pass_field.send_keys(char)
        time.sleep(random.uniform(0.05, 0.15))
    set_input_value_react_compat(driver, pass_field, password)
    log("[login] Desktop: Entered password")
    
    time.sleep(random.uniform(0.5, 1.5))
    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="after_credentials_desktop")
        
    login_clicked = False
    for selector in ["button[name='login']", "button[type='submit']", "[aria-label='Log in']"]:
        try:
            btns = driver.find_elements(By.CSS_SELECTOR, selector)
            if btns:
                log(f"[login] Desktop: Clicking login button via '{selector}'")
                try:
                    btns[0].click()
                except Exception:
                    driver.execute_script("arguments[0].click();", btns[0])
                login_clicked = True
                break
        except Exception:
            continue
            
    if not login_clicked:
        try:
            log("[login] Desktop: Pressing Enter on password field to submit...")
            pass_field.send_keys(Keys.RETURN)
            login_clicked = True
        except Exception as enter_err:
            log(f"[login] Desktop: Enter key on password field failed: {enter_err}")
            
    if not login_clicked:
        try:
            log("[login] Desktop: Attempting JS form submit fallback...")
            driver.execute_script("var form = document.querySelector('form'); if (form) form.submit();")
            login_clicked = True
        except Exception as e:
            log(f"[login] Desktop: JS form submit failed: {e}")
            
    log("[login] Desktop: Waiting for login to complete (up to 30s)...")
    for i in range(30):
        time.sleep(1)
        checkpoint = detect_risk_checkpoint(driver)
        if checkpoint:
            log(f"[login] Desktop: checkpoint during wait: {checkpoint}")
            break
        url = driver.current_url.lower()
        
        try:
            feed = driver.find_elements(By.CSS_SELECTOR, "div[role='feed'], a[aria-label='Home'], div[data-pagelet*='Feed']")
            has_login_fields = len(driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")) > 0
            if feed and not has_login_fields:
                log("[login] Desktop: Logged-in indicator found.")
                break
        except Exception:
            pass
            
        if "login" not in url and "checkpoint" not in url and "recover" not in url:
            break
            
    time.sleep(random.uniform(2, 4))
    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="post_submit_desktop")
        
    is_ok, reason = check_session_status(driver)
    return is_ok

def attempt_auto_login(driver, conn=None, target_url=None) -> bool:
    from scraper.login_debug import (
        start_login_debug_attempt,
        record_login_debug_stage,
        finalize_login_debug_bundle
    )
    
    email = get_fb_email()
    password = get_fb_password()
    if not email or not password:
        log("[login] FB_EMAIL or FB_PASSWORD not configured. Cannot auto re-login.")
        return False

    log(f"[login] Attempting auto re-login with email: {email[:3]}***")
    
    attempt_id = None
    if conn is not None:
        try:
            attempt_id = start_login_debug_attempt(conn, trigger="auto_relogin", target_group_url=target_url)
        except Exception as db_err:
            log(f"[login-debug] Failed to start DB login debug attempt: {db_err}")

    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="pre_login")
    else:
        capture_login_debug(driver, "pre_login")
        dump_screenshot_for_debug(driver, "/tmp/fb_pre_login.png")
        dump_dom_via_js(driver, "/tmp/fb_pre_login.html")

    dismiss_safe_overlays(driver, context="pre_login", attempt_id=attempt_id)

    continued = False
    try:
        continued = dismiss_continue_as_dialog(driver)
        if continued:
            log("[login] Handled 'Continue as' dialog.")
            if conn is not None and attempt_id:
                record_login_debug_stage(conn, attempt_id, driver, stage="after_continue_as")
    except Exception as ce:
        log(f"[login] Continue as handler error: {ce}")

    cookies_injected = False
    if not continued:
        try:
            cookies_path = get_cookies_json_path()
            if os.path.exists(cookies_path):
                log("[login] Cookies file found. Trying cookie reinjection...")
                cookies_injected = reinject_cookies_and_refresh(driver, target_url)
                if cookies_injected:
                    if conn is not None and attempt_id:
                        record_login_debug_stage(conn, attempt_id, driver, stage="after_cookie_reinjection")
        except Exception as ie:
            log(f"[login] Cookie reinjection error: {ie}")

    is_ok = False
    reason = "Initial state"
    try:
        is_ok, reason = check_session_status(driver)
    except Exception as se:
        log(f"[login] Initial session status check error: {se}")

    if not is_ok:
        log("[login] Session not OK. Trying mobile login...")
        mobile_success = attempt_mobile_login(driver, email, password, conn=conn, attempt_id=attempt_id)
        
        is_ok, reason = check_session_status(driver)
        classification = classify_login_page(driver)
        
        try:
            has_login_fields = len(driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")) > 0
        except Exception:
            has_login_fields = False
            
        if not is_ok and (classification in ["login_form", "password_only", "unknown"] or has_login_fields):
            log("[login] Mobile login did not succeed or still on login page. Trying desktop fallback login...")
            desktop_success = attempt_desktop_login(driver, email, password, conn=conn, attempt_id=attempt_id)
            is_ok, reason = check_session_status(driver)

    if is_ok and target_url:
        try:
            current_url = driver.current_url
            if target_url not in current_url:
                log(f"[login] Navigating to target URL: {target_url}")
                driver.get(target_url)
                time.sleep(random.uniform(4, 6))
                if conn is not None and attempt_id:
                    record_login_debug_stage(conn, attempt_id, driver, stage="post_target_navigation")
        except Exception as ne:
            log(f"[login] Navigation to target URL failed: {ne}")

    dismiss_safe_overlays(driver, context="post_target_navigation", attempt_id=attempt_id)

    final_success = False
    try:
        is_ok, reason = check_session_status(driver)
        has_login_fields = len(driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")) > 0
        final_success = is_ok and not has_login_fields
    except Exception as e:
        log(f"[login] Verification check exception: {e}")

    if final_success:
        try:
            save_cookies_after_login(driver)
        except Exception as se:
            log(f"[login] Failed to save cookies after verification: {se}")

    if conn is not None and attempt_id:
        record_login_debug_stage(conn, attempt_id, driver, stage="final_state")
    else:
        capture_login_debug(driver, "final_state")
        dump_screenshot_for_debug(driver, "/tmp/fb_post_login.png")
        dump_dom_via_js(driver, "/tmp/fb_post_login.html")

    final_status = "failed"
    if final_success:
        final_status = "success"
    else:
        classification = classify_login_page(driver)
        if classification == "checkpoint":
            final_status = "checkpoint"
        elif classification == "captcha":
            final_status = "captcha"
            
    log(f"[login] Recovery ladder completed. Success: {final_success}, Status: {final_status}, Reason: {reason}")
    
    if conn is not None and attempt_id:
        try:
            finalize_login_debug_bundle(
                conn=conn,
                attempt_id=attempt_id,
                status=final_status,
                failure_stage="desktop_post_submit" if not final_success and final_status == "failed" else None,
                login_classification=classify_login_page(driver),
                session_status_reason=reason
            )
        except Exception as finalize_err:
            log(f"[login-debug] Failed to finalize login debug bundle: {finalize_err}")

    from scraper.notifications import send_alert
    if conn is not None:
        if final_success:
            now_str = dt.datetime.now(dt.UTC).isoformat()
            send_alert(conn, "auto_relogin", f"The scraper automatically re-logged in at {now_str}.", subject_prefix="Auto Re-Login")
        elif final_status == "checkpoint":
            send_alert(conn, "login_checkpoint", f"Risk checkpoint detected. Manual cookie sync may be required.", subject_prefix="Login Checkpoint")
        elif final_status == "captcha":
            send_alert(conn, "login_checkpoint", f"CAPTCHA detected. Manual cookie sync may be required.", subject_prefix="Login CAPTCHA")
        else:
            send_alert(conn, "login_failed", f"Auto re-login failed. Reason: {reason}.", subject_prefix="Login Failed")

    return final_success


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

def scroll_feed(driver, count=15, delay=2.5, target_candidates=None, no_growth_limit=3, collector=None) -> dict:
    """Scroll the feed and return adaptive scroll statistics.

    Returns the stats dict from scroll_feed_adaptive:
      scrolls, final_candidate_count, no_growth_streak, stopped_reason
    """
    log(f"[scrape] Scrolling down feed {count} times to load more posts...")
    return scroll_feed_adaptive(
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

