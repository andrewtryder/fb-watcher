# scraper/login_debug.py
import os
import json
import datetime as dt
import uuid
import re
import hashlib
import zipfile
import io
from urllib.parse import urlparse, urlunparse
from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By

def get_login_debug_dir() -> str:
    try:
        from scraper.config import get_settings
        return get_settings().LOGIN_DEBUG_DIR
    except Exception:
        return "data/debug/login"

def redact_url(url: str | None) -> str | None:
    if not url:
        return url
    try:
        parsed = urlparse(url)
        path = parsed.path
        # Replace numeric IDs in the path (e.g. groups/12345678 -> groups/[ID])
        path = re.sub(r'/groups/\d+(/|$)', r'/groups/[ID]\1', path)
        path = re.sub(r'/\d+(/|$)', r'/[ID]\1', path)
        path = re.sub(r'\b\d{5,}\b', '[ID]', path)
        # Reconstruct the URL without query params or fragments by default
        return urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))
    except Exception:
        return "[REDACTED_URL_ERROR]"

def redact_text(text: str) -> str:
    if not text:
        return ""
    # Email pattern redaction
    email_pattern = re.compile(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+')
    text = email_pattern.sub("[EMAIL_REDACTED]", text)
    
    # Cookie pattern redaction
    cookie_pattern = re.compile(r'(c_user|xs|fr|datr|sb)=[^;&\s"]+', re.IGNORECASE)
    text = cookie_pattern.sub(r'\1=[REDACTED]', text)
    
    # Access token pattern redaction (FB tokens start with EAA...)
    token_pattern = re.compile(r'EAA[A-Za-z0-9]{20,}')
    text = token_pattern.sub("[ACCESS_TOKEN_REDACTED]", text)
    
    # Attempt to redact local password/email if configured
    try:
        from scraper.browser import get_fb_email, get_fb_password
        email = get_fb_email()
        password = get_fb_password()
        if email and email in text:
            text = text.replace(email, "[EMAIL_REDACTED]")
        if password and password in text:
            text = text.replace(password, "[PASSWORD_REDACTED]")
    except Exception:
        pass
        
    return text

def sanitize_dom(html: str) -> str:
    if not html:
        return ""
    
    # 1. Soft check on size before heavy beautifulsoup parse
    max_raw_len = 15 * 1024 * 1024
    if len(html) > max_raw_len:
        html = html[:max_raw_len] + "\n<!-- RAW HTML TRUNCATED BEFORE SANITIZATION -->"
        
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        # Fallback to string-based crude truncation if parser fails
        return "<!-- HTML PARSE FAILURE -->\n" + html[:50000]

    # Remove all script tags
    for s in soup.find_all("script"):
        s.decompose()
        
    # Remove password/email inputs and redact other input values
    for inp in soup.find_all("input"):
        inp_type = (inp.get("type") or "").lower()
        inp_name = (inp.get("name") or "").lower()
        if inp_type in ["password", "email"] or inp_name in ["pass", "email", "email_field", "pass_field"]:
            inp.decompose()
        else:
            if "value" in inp.attrs:
                inp["value"] = "[REDACTED]"
                
    # Scan all tags and redact attributes (e.g. data URLs, tokens, cookies)
    cookie_pattern = re.compile(r'(c_user|xs|fr|datr|sb)=[^;&\s"]+', re.IGNORECASE)
    token_pattern = re.compile(r'EAA[A-Za-z0-9]{20,}')
    
    for element in soup.find_all(True):
        for attr, val in list(element.attrs.items()):
            if isinstance(val, str):
                if val.startswith("data:") and len(val) > 100:
                    element[attr] = "[DATA_URL_REDACTED]"
                else:
                    val = cookie_pattern.sub(r'\1=[REDACTED]', val)
                    val = token_pattern.sub("[ACCESS_TOKEN_REDACTED]", val)
                    element[attr] = val
            elif isinstance(val, list):
                new_list = []
                for item in val:
                    if isinstance(item, str):
                        item = cookie_pattern.sub(r'\1=[REDACTED]', item)
                        item = token_pattern.sub("[ACCESS_TOKEN_REDACTED]", item)
                    new_list.append(item)
                element[attr] = new_list

    sanitized_html = str(soup)
    
    # Apply global text replacements for extra safety
    email_pattern = re.compile(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+')
    sanitized_html = email_pattern.sub("[EMAIL_REDACTED]", sanitized_html)
    sanitized_html = cookie_pattern.sub(r'\1=[REDACTED]', sanitized_html)
    sanitized_html = token_pattern.sub("[ACCESS_TOKEN_REDACTED]", sanitized_html)
    
    # Exclude passwords in case they are hardcoded or written anywhere
    try:
        from scraper.browser import get_fb_password
        password = get_fb_password()
        if password and password in sanitized_html:
            sanitized_html = sanitized_html.replace(password, "[PASSWORD_REDACTED]")
    except Exception:
        pass

    # Cap finalized HTML size safely
    max_html_bytes = int(os.getenv("LOGIN_DEBUG_HTML_MAX_BYTES", 2 * 1024 * 1024))
    sanitized_bytes = sanitized_html.encode("utf-8")
    if len(sanitized_bytes) > max_html_bytes:
        sanitized_html = sanitized_bytes[:max_html_bytes].decode("utf-8", errors="ignore") + "\n<!-- TRUNCATED DUE TO SIZE LIMIT -->"
        
    return sanitized_html

def collect_selector_probe(driver) -> dict:
    selectors = {
        "email_input": "input[name='email']",
        "pass_input": "input[name='pass'], input[type='password']",
        "login_button": "button[name='login'], button[type='submit'], [aria-label='Log in']",
        "feed_container": "div[role='feed'], div[data-pagelet*='Feed']",
        "home_link": "a[aria-label='Home']",
        "checkpoint_indicator": "checkpoint, [href*='checkpoint']",
        "captcha_container": "iframe[src*='recaptcha'], div[id*='captcha'], iframe[title*='recaptcha']",
        "dialog_element": "[role='dialog']",
        "error_box": "[role='alert'], ._9ay7"
    }
    probe = {}
    for name, selector in selectors.items():
        try:
            elements = driver.find_elements(By.CSS_SELECTOR, selector)
            probe[name] = {
                "present": len(elements) > 0,
                "visible_count": sum(1 for el in elements if el.is_displayed()),
                "selector": selector
            }
        except Exception as e:
            probe[name] = {
                "present": False,
                "error": str(e),
                "selector": selector
            }
    return probe

def collect_overlay_probe(driver) -> dict:
    probe = {"dialogs": []}
    try:
        dialogs = driver.find_elements(By.CSS_SELECTOR, "[role='dialog'], [role='alertdialog']")
        for dialog in dialogs:
            try:
                text = dialog.text or ""
                buttons = []
                for btn in dialog.find_elements(By.CSS_SELECTOR, "button, [role='button'], a"):
                    btn_text = btn.text or btn.get_attribute("aria-label") or btn.get_attribute("value") or ""
                    if btn_text.strip():
                        buttons.append(btn_text.strip())
                probe["dialogs"].append({
                    "text_redacted": redact_text(text),
                    "aria_label": dialog.get_attribute("aria-label"),
                    "buttons": [redact_text(b) for b in buttons if b],
                    "displayed": dialog.is_displayed()
                })
            except Exception as e:
                probe["dialogs"].append({"error": str(e)})
    except Exception as e:
        probe["error"] = str(e)
    return probe

def collect_cookie_summary(driver) -> dict:
    try:
        cookies = driver.get_cookies()
    except Exception:
        cookies = []
    
    summary = {
        "cookies": [
            {
                "name": c.get("name"),
                "domain": c.get("domain"),
                "expiry": c.get("expiry")
            } for c in cookies
        ],
        "fb_cookie_count": sum(1 for c in cookies if c.get("domain") and "facebook.com" in c.get("domain")),
        "has_c_user": any(c.get("name") == "c_user" for c in cookies),
        "has_xs": any(c.get("name") == "xs" for c in cookies)
    }
    return summary

def collect_browser_snapshot(driver) -> dict:
    snapshot = {}
    try:
        snapshot["current_url_redacted"] = redact_url(driver.current_url)
        snapshot["title"] = driver.title
        try:
            snapshot["window_size"] = driver.get_window_size()
        except Exception:
            snapshot["window_size"] = None
        try:
            snapshot["user_agent"] = driver.execute_script("return navigator.userAgent;")
        except Exception:
            snapshot["user_agent"] = None
        try:
            snapshot["page_source_length"] = len(driver.page_source)
        except Exception:
            snapshot["page_source_length"] = 0
    except Exception as e:
        snapshot["error"] = str(e)
    return snapshot

def start_login_debug_attempt(conn, trigger, target_group_url=None) -> str:
    attempt_id = str(uuid.uuid4())
    now_str = dt.datetime.now(dt.UTC).isoformat()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO login_debug_bundles (
            attempt_id, created_at, status, trigger, target_group_url
        ) VALUES (?, ?, 'in_progress', ?, ?)
        """,
        (attempt_id, now_str, trigger, redact_url(target_group_url))
    )
    conn.commit()
    
    # Create the debug directory
    debug_dir = os.path.join(get_login_debug_dir(), attempt_id)
    os.makedirs(debug_dir, exist_ok=True)
    
    from scraper.logging import log
    log(f"[login-debug] Started login debug attempt: {attempt_id} (trigger: {trigger})")
    return attempt_id

def record_login_debug_stage(conn, attempt_id, driver, stage, extra=None) -> None:
    from scraper.logging import log
    attempt_dir = os.path.join(get_login_debug_dir(), attempt_id)
    os.makedirs(attempt_dir, exist_ok=True)
    
    # 1. Capture screen
    try:
        png_path = os.path.join(attempt_dir, f"{stage}.png")
        driver.save_screenshot(png_path)
    except Exception as e:
        log(f"[login-debug] Failed to save screenshot for stage '{stage}': {e}")
        
    # 2. Capture sanitized HTML
    try:
        html = driver.page_source
        sanitized = sanitize_dom(html)
        html_path = os.path.join(attempt_dir, f"{stage}.sanitized.html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(sanitized)
    except Exception as e:
        log(f"[login-debug] Failed to save sanitized HTML for stage '{stage}': {e}")
        
    # 3. Collect/overwrite probes so we have the latest on disk
    try:
        selector_probe = collect_selector_probe(driver)
        with open(os.path.join(attempt_dir, "selector_probe.json"), "w") as f:
            json.dump(selector_probe, f, indent=2)
    except Exception as e:
        log(f"[login-debug] Failed to collect selector probe: {e}")
        
    try:
        overlay_probe = collect_overlay_probe(driver)
        with open(os.path.join(attempt_dir, "overlay_probe.json"), "w") as f:
            json.dump(overlay_probe, f, indent=2)
    except Exception as e:
        log(f"[login-debug] Failed to collect overlay probe: {e}")
        
    try:
        cookie_summary = collect_cookie_summary(driver)
        with open(os.path.join(attempt_dir, "cookie_summary.json"), "w") as f:
            json.dump(cookie_summary, f, indent=2)
    except Exception as e:
        log(f"[login-debug] Failed to collect cookie summary: {e}")
        
    try:
        browser_snapshot = collect_browser_snapshot(driver)
        with open(os.path.join(attempt_dir, "browser_snapshot.json"), "w") as f:
            json.dump(browser_snapshot, f, indent=2)
    except Exception as e:
        log(f"[login-debug] Failed to collect browser snapshot: {e}")
        
    # 4. Append to redirect trace
    try:
        current_url = driver.current_url
        redacted = redact_url(current_url)
        trace_file = os.path.join(attempt_dir, "redirect_trace.json")
        trace = []
        if os.path.exists(trace_file):
            try:
                with open(trace_file, "r") as f:
                    trace = json.load(f)
            except Exception:
                pass
        trace.append({
            "timestamp": dt.datetime.now(dt.UTC).isoformat(),
            "stage": stage,
            "url_redacted": redacted
        })
        with open(trace_file, "w") as f:
            json.dump(trace, f, indent=2)
    except Exception as e:
        log(f"[login-debug] Failed to update redirect trace: {e}")

    # 5. Page text excerpt
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text
        excerpt = redact_text(body_text[:2000])
        with open(os.path.join(attempt_dir, "page_text_excerpt.txt"), "w", encoding="utf-8") as f:
            f.write(excerpt)
    except Exception as e:
        log(f"[login-debug] Failed to save page text excerpt: {e}")

def build_login_debug_zip(attempt_dir_or_files, manifest) -> tuple[bytes, int, str]:
    from scraper.logging import log
    
    # Ensure manifest.json is written to directory
    manifest_path = os.path.join(attempt_dir_or_files, "manifest.json")
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)
        
    # Make sure all other probe files mentioned in the manifest are written
    for probe_name in ["selector_probe", "overlay_probe", "cookie_summary", "browser_snapshot", "redirect_trace"]:
        if probe_name in manifest:
            probe_path = os.path.join(attempt_dir_or_files, f"{probe_name}.json")
            if not os.path.exists(probe_path):
                with open(probe_path, "w") as f:
                    json.dump(manifest[probe_name], f, indent=2)
                    
    # Construct in-memory zip
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for root, _, files in os.walk(attempt_dir_or_files):
            for file in files:
                file_path = os.path.join(root, file)
                zip_file.write(file_path, arcname=file)
                
    zip_bytes = zip_buffer.getvalue()
    
    # Cap size limit
    max_bytes = int(os.getenv("LOGIN_DEBUG_BUNDLE_MAX_BYTES", 10 * 1024 * 1024))
    if len(zip_bytes) > max_bytes:
        log(f"[login-debug] Zip size ({len(zip_bytes)} B) exceeds limit ({max_bytes} B). Replacing HTML content with markers...")
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for root, _, files in os.walk(attempt_dir_or_files):
                for file in files:
                    file_path = os.path.join(root, file)
                    if file.endswith(".html"):
                        zip_file.writestr(file, "<!-- REMOVED TO REDUCE ZIP SIZE -->")
                    else:
                        zip_file.write(file_path, arcname=file)
        zip_bytes = zip_buffer.getvalue()
        
    zip_size = len(zip_bytes)
    sha256 = hashlib.sha256(zip_bytes).hexdigest()
    return zip_bytes, zip_size, sha256

def finalize_login_debug_bundle(conn, attempt_id, status, failure_stage=None, login_classification=None, session_status_reason=None) -> None:
    from scraper.logging import log
    attempt_dir = os.path.join(get_login_debug_dir(), attempt_id)
    
    cur = conn.cursor()
    cur.execute("SELECT trigger, target_group_url, created_at FROM login_debug_bundles WHERE attempt_id = ?", (attempt_id,))
    row = cur.fetchone()
    if not row:
        log(f"[login-debug] No login debug bundle found for attempt_id: {attempt_id}")
        return
        
    trigger, target_group_url, created_at = row
    
    def load_json_file(filename, default):
        p = os.path.join(attempt_dir, filename)
        if os.path.exists(p):
            try:
                with open(p, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return default
        
    selector_probe = load_json_file("selector_probe.json", {})
    overlay_probe = load_json_file("overlay_probe.json", {})
    cookie_summary = load_json_file("cookie_summary.json", {})
    browser_snapshot = load_json_file("browser_snapshot.json", {})
    redirect_trace = load_json_file("redirect_trace.json", [])
    
    checkpoint_detected = False
    captcha_detected = False
    
    if login_classification == "checkpoint":
        checkpoint_detected = True
    if login_classification == "captcha":
        captcha_detected = True
        
    if selector_probe:
        if selector_probe.get("checkpoint_indicator", {}).get("present"):
            checkpoint_detected = True
        if selector_probe.get("captcha_container", {}).get("present"):
            captcha_detected = True
            
    current_url_redacted = browser_snapshot.get("current_url_redacted")
    if not current_url_redacted and redirect_trace:
        current_url_redacted = redirect_trace[-1].get("url_redacted")
        
    manifest = {
        "attempt_id": attempt_id,
        "created_at": created_at,
        "status": status,
        "trigger": trigger,
        "failure_stage": failure_stage,
        "login_classification": login_classification,
        "session_status_reason": session_status_reason,
        "target_group_url_redacted": redact_url(target_group_url),
        "current_url_redacted": current_url_redacted,
        "checkpoint_detected": checkpoint_detected,
        "captcha_detected": captcha_detected,
        "selector_probe": selector_probe,
        "overlay_probe": overlay_probe,
        "cookie_summary": cookie_summary,
        "browser_snapshot": browser_snapshot,
        "redirect_trace": redirect_trace
    }
    
    # Build the zip file
    zip_bytes, zip_size, sha256 = build_login_debug_zip(attempt_dir, manifest)

    from scraper.blob_store import save_login_bundle_zip
    zip_path = save_login_bundle_zip(zip_bytes, attempt_id)

    now_str = dt.datetime.now(dt.UTC).isoformat()
    expires_at = (dt.datetime.now(dt.UTC) + dt.timedelta(days=14)).isoformat()
    
    cur.execute(
        """
        UPDATE login_debug_bundles
        SET updated_at = ?,
            status = ?,
            failure_stage = ?,
            login_classification = ?,
            session_status_reason = ?,
            current_url = ?,
            manifest_json = ?,
            zip_path = ?,
            zip_size_bytes = ?,
            zip_sha256 = ?,
            expires_at = ?
        WHERE attempt_id = ?
        """,
        (
            now_str,
            status,
            failure_stage,
            login_classification,
            session_status_reason,
            current_url_redacted,
            json.dumps(manifest),
            zip_path,
            zip_size,
            sha256,
            expires_at,
            attempt_id
        )
    )
    conn.commit()
    log(f"[login-debug] Finalized login debug bundle '{attempt_id}' with status '{status}' ({zip_size} bytes)")
    
    # Cleanup temp directory
    if os.path.exists(attempt_dir):
        try:
            import shutil
            shutil.rmtree(attempt_dir)
            log(f"[login-debug] Cleaned up temporary directory: {attempt_dir}")
        except Exception as e:
            log(f"[login-debug] Warning: failed to clean up directory {attempt_dir}: {e}")
            
    # Prune old bundles
    prune_old_login_debug_bundles(conn)

def prune_old_login_debug_bundles(conn) -> None:
    from scraper.logging import log
    from scraper.blob_store import delete_login_bundle_zip_file
    try:
        cur = conn.cursor()
        keep_count = int(os.getenv("LOGIN_DEBUG_BUNDLE_KEEP_COUNT", 25))
        retention_days = int(os.getenv("LOGIN_DEBUG_BUNDLE_RETENTION_DAYS", 14))

        # 1. Prune by expiration/age
        cutoff_date = (dt.datetime.now(dt.UTC) - dt.timedelta(days=retention_days)).isoformat()
        cur.execute("SELECT zip_path FROM login_debug_bundles WHERE created_at < ?", (cutoff_date,))
        zip_paths_by_age = [row[0] for row in cur.fetchall() if row[0]]
        cur.execute("DELETE FROM login_debug_bundles WHERE created_at < ?", (cutoff_date,))
        deleted_by_age = cur.rowcount

        # 2. Prune by keep count: keep the latest keep_count bundles
        cur.execute("SELECT id, zip_path FROM login_debug_bundles ORDER BY created_at DESC")
        rows = cur.fetchall()
        deleted_by_count = 0
        zip_paths_by_count = []
        if len(rows) > keep_count:
            to_delete = rows[keep_count:]
            ids_to_delete = [r[0] for r in to_delete]
            zip_paths_by_count = [r[1] for r in to_delete if r[1]]
            placeholders = ",".join("?" for _ in ids_to_delete)
            cur.execute(f"DELETE FROM login_debug_bundles WHERE id IN ({placeholders})", ids_to_delete)
            deleted_by_count = cur.rowcount

        if deleted_by_age > 0 or deleted_by_count > 0:
            conn.commit()
            for path in zip_paths_by_age + zip_paths_by_count:
                delete_login_bundle_zip_file(path)
            log(f"[login-debug] Pruned bundles. Deleted {deleted_by_age} by age, {deleted_by_count} by keep count.")
    except Exception as e:
        log(f"[login-debug] Error pruning old bundles: {e}")
