# scraper/browser.py
import atexit
import datetime as dt
import errno
import gc
import json
import os
import random
import signal
import time
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
import undetected_chromedriver as uc

from scraper.logging import log, log_event
from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version
from scraper.resources import (
    emergency_resource_cleanup,
    ensure_sufficient_fd_limit,
    get_fd_limits,
    get_open_fd_count,
    is_resource_exhaustion_exception,
    log_resource_diagnostics,
    report_resource_exhaustion,
)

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

_active_driver = None


def get_cookies_json_path() -> str:
    from scraper.config import get_settings

    return get_settings().COOKIES_JSON_PATH


def get_chrome_profile_path() -> str:
    from scraper.config import get_settings

    return get_settings().CHROME_PROFILE_PATH


def get_login_debug_dir() -> str:
    from scraper.config import get_settings

    return get_settings().LOGIN_DEBUG_DIR


def get_headless() -> bool:
    from scraper.config import get_settings

    return get_settings().HEADLESS


def get_fb_email() -> str:
    from scraper.config import get_settings

    return get_settings().FB_EMAIL


def get_fb_password() -> str:
    from scraper.config import get_settings

    return get_settings().FB_PASSWORD


def is_pid_alive(pid: int) -> bool:
    """Check if a process with the given PID is currently alive."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError as err:
        return err.errno == errno.EPERM


def is_likely_chrome_process(pid: int) -> bool:
    """Check if process pid is a Chrome or ChromeDriver process."""
    if not is_pid_alive(pid):
        return False

    try:
        import psutil

        if psutil.pid_exists(pid):
            p = psutil.Process(pid)
            name = p.name().lower()
            return "chrome" in name or "chromium" in name or "chromedriver" in name
    except Exception:
        pass

    # Procfs fallback on Linux
    cmdline_path = f"/proc/{pid}/cmdline"
    if os.path.isfile(cmdline_path):
        try:
            with open(cmdline_path, "rb") as f:
                cmdline = f.read().decode("latin1", errors="ignore").lower()
                return "chrome" in cmdline or "chromium" in cmdline or "chromedriver" in cmdline
        except Exception:
            pass

    return True


def has_running_chrome_processes() -> bool:
    """Check if any Chrome processes are currently running for this user/container."""
    try:
        import psutil

        for p in psutil.process_iter(["name"]):
            try:
                name = (p.info.get("name") or "").lower()
                if "chrome" in name or "chromium" in name:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return False
    except Exception:
        pass

    # Procfs fallback on Linux
    proc_dir = "/proc"
    if os.path.isdir(proc_dir):
        try:
            for entry in os.listdir(proc_dir):
                if entry.isdigit():
                    cmdline_path = os.path.join(proc_dir, entry, "cmdline")
                    if os.path.isfile(cmdline_path):
                        try:
                            with open(cmdline_path, "rb") as cf:
                                c = cf.read().decode("latin1", errors="ignore").lower()
                                if "chrome" in c or "chromium" in c:
                                    return True
                        except Exception:
                            pass
        except Exception:
            pass

    return False


def is_chrome_lock_stale(lock_path: str) -> tuple[bool, str]:
    """Determine whether a Chrome profile lock file is safely stale or actively held.

    Returns (is_stale, reason).
    """
    if not os.path.lexists(lock_path):
        return True, "Lock file does not exist"

    if os.path.islink(lock_path):
        try:
            target = os.readlink(lock_path)
        except OSError as e:
            return True, f"Failed to read symlink: {e}"

        # Standard Chrome format is 'hostname-pid'
        parts = target.rsplit("-", 1)
        if len(parts) == 2 and parts[1].isdigit():
            lock_pid = int(parts[1])
            if is_pid_alive(lock_pid):
                if is_likely_chrome_process(lock_pid):
                    return False, f"Active Chrome process PID {lock_pid} holds lock ({target})"
                return True, f"PID {lock_pid} is alive but not Chrome (PID reused)"
            return True, f"Process PID {lock_pid} is no longer running"

        # Broken symlink
        if not os.path.exists(lock_path):
            return True, f"Broken symlink pointing to {target}"
        return True, f"Unrecognized symlink target: {target}"

    # Regular file or directory
    if has_running_chrome_processes():
        return False, "Active Chrome processes detected on system"
    return True, "No active Chrome processes detected"


def cleanup_chrome_profile_locks() -> int:
    profile_path = get_chrome_profile_path()
    if not profile_path or not os.path.isdir(profile_path):
        return 0

    log(f"[driver] Checking for stale lock files in Chrome profile: {profile_path}")
    lock_files = ["SingletonLock", "SingletonSocket", "SingletonCookie", "lock"]
    singleton_path = os.path.join(profile_path, "SingletonLock")

    # If SingletonLock is actively held, do NOT remove any locks!
    if os.path.lexists(singleton_path):
        is_stale, reason = is_chrome_lock_stale(singleton_path)
        if not is_stale:
            log(f"[driver] Chrome profile lock is ACTIVE ({reason}). Preserving lock files.")
            return 0
        log(f"[driver] Chrome profile lock is STALE ({reason}). Safe to clean up.")

    removed_count = 0
    for lock_name in lock_files:
        lock_path = os.path.join(profile_path, lock_name)
        if os.path.lexists(lock_path):
            try:
                log(f"[driver] Removing stale Chrome lock file: {lock_path}")
                if os.path.islink(lock_path) or os.path.isfile(lock_path):
                    os.unlink(lock_path)
                    removed_count += 1
                elif os.path.isdir(lock_path):
                    import shutil

                    shutil.rmtree(lock_path)
                    removed_count += 1
            except Exception as e:
                log(f"[driver]   Failed to remove lock {lock_path}: {e}")
    return removed_count


def get_child_pids(parent_pid: int | None = None) -> set[int]:
    """Return all descendant process IDs of the specified parent process (default: current process)."""
    target_pid = parent_pid or os.getpid()
    try:
        import psutil

        if psutil.pid_exists(target_pid):
            p = psutil.Process(target_pid)
            return {c.pid for c in p.children(recursive=True)}
    except Exception:
        pass

    # Fallback scanning /proc on Linux
    pids = set()
    proc_dir = "/proc"
    if os.path.isdir(proc_dir):
        try:
            for entry in os.listdir(proc_dir):
                if entry.isdigit():
                    pid = int(entry)
                    try:
                        stat_path = os.path.join(proc_dir, entry, "stat")
                        with open(stat_path, "r") as f:
                            fields = f.read().split(")")[-1].split()
                            ppid = int(fields[1])
                            if ppid == target_pid:
                                pids.add(pid)
                                pids.update(get_child_pids(pid))
                    except Exception:
                        pass
        except Exception:
            pass
    return pids


def reap_zombie_children() -> int:
    """Non-blocking reap of all defunct / zombie child processes of the current process.

    In Linux/POSIX environments, child processes (such as ChromeDriver or Chrome binaries)
    that terminate remain in the process table as zombies (<defunct>) until their parent process
    reaps them with waitpid(). This function cleans up all dead child processes immediately
    without blocking.
    """
    reaped = 0
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid <= 0:
                break
            reaped += 1
        except (ChildProcessError, OSError):
            break
    if reaped > 0:
        log(f"[driver] Reaped {reaped} zombie child process(es)")
    return reaped


def terminate_process_tree(pid: int | None, timeout: float = 3.0) -> None:
    """Gracefully terminate a process and all its children, falling back to SIGKILL if unresponsive."""
    if pid is None or not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return

    try:
        import psutil

        if psutil.pid_exists(pid):
            parent = psutil.Process(pid)
            children = parent.children(recursive=True)
            procs = children + [parent]
            for p in procs:
                try:
                    p.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            gone, alive = psutil.wait_procs(procs, timeout=timeout)
            for p in alive:
                try:
                    p.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            reap_zombie_children()
            return
    except Exception:
        pass

    # Portable fallback
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return

    start = time.time()
    while time.time() - start < timeout:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except (ProcessLookupError, OSError):
            break
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass

    try:
        os.waitpid(pid, os.WNOHANG)
    except (ChildProcessError, OSError):
        pass

    reap_zombie_children()


def safe_quit_driver(driver) -> None:
    """Safely shut down a WebDriver instance and all associated processes, sockets, and pipes.

    Guarantees:
    - Never raises unhandled exceptions.
    - Closes BiDi/WebSocket connections.
    - Invokes driver.quit() safely.
    - Closes command_executor HTTP connection pool (urllib3) to prevent socket leaks.
    - Closes service process stdio pipes (stdin, stdout, stderr) and reaps service process.
    - Terminates Chrome process tree (renderers, GPU, crashpad).
    - Reaps any dead/zombie child processes via reap_zombie_children().
    - Triggers gc.collect() to release lingering file descriptors.
    - Logs resource usage before and after cleanup.
    """
    global _active_driver
    if driver is None:
        return

    log("[driver] Shutting down browser instance...")
    diag_before = log_resource_diagnostics("before_cleanup")

    # Capture PIDs and service process before calling quit()
    browser_pid = getattr(driver, "browser_pid", None)
    service_proc = None
    service_pid = None
    try:
        service = getattr(driver, "service", None)
        if service and getattr(service, "process", None):
            service_proc = service.process
            service_pid = service_proc.pid
    except Exception:
        pass

    # 1. Close websocket / BiDi connection if present
    try:
        ws = getattr(driver, "_websocket_connection", None)
        if ws is not None and hasattr(ws, "close"):
            ws.close()
    except Exception as e:
        log(f"[driver] Notice: exception closing websocket: {e}")

    # 2. Invoke driver.quit() safely
    try:
        driver.quit()
        log("[driver] driver.quit() completed successfully")
    except Exception as e:
        log(f"[driver] Warning: driver.quit() raised exception: {e}")

    # 3. Close command_executor (urllib3 PoolManager) to free socket FDs
    try:
        executor = getattr(driver, "command_executor", None)
        if executor is not None and hasattr(executor, "close"):
            executor.close()
    except Exception:
        pass

    # 4. Clean up ChromeDriver service process and close pipes
    if service_proc is not None:
        try:
            for stream in (service_proc.stdin, service_proc.stdout, service_proc.stderr):
                if stream and not getattr(stream, "closed", True):
                    try:
                        stream.close()
                    except Exception:
                        pass
            if service_proc.poll() is None:
                service_proc.terminate()
                try:
                    service_proc.wait(timeout=2.0)
                except Exception:
                    service_proc.kill()
                    try:
                        service_proc.wait(timeout=1.0)
                    except Exception:
                        pass
            else:
                try:
                    service_proc.wait(timeout=0.5)
                except Exception:
                    pass
        except Exception as e:
            log(f"[driver] Warning: exception terminating service process {service_pid}: {e}")

    # 5. Terminate Chrome process and all its child processes
    if browser_pid is not None:
        try:
            terminate_process_tree(browser_pid, timeout=3.0)
        except Exception as e:
            log(f"[driver] Warning: exception terminating browser process {browser_pid}: {e}")

    # 6. Explicitly reap any dead child processes (ChromeDriver, Chrome)
    reap_zombie_children()

    # 7. Force garbage collection to release unreferenced socket / file objects
    gc.collect()

    diag_after = log_resource_diagnostics("after_cleanup")
    before_fds = diag_before.get("open_fds")
    after_fds = diag_after.get("open_fds")
    log(f"[driver] Browser cleanup complete. FDs: {before_fds} -> {after_fds}")

    if _active_driver is driver:
        _active_driver = None


def is_browser_responsive(driver) -> bool:
    """Return True if the driver is alive and responsive."""
    if driver is None:
        return False
    try:
        _ = driver.current_url
        return True
    except Exception as e:
        log(f"[driver] Browser responsiveness probe failed: {e}")
        return False


def should_recycle_browser(
    driver,
    created_at: float | None,
    cycle_count: int,
    max_age_seconds: int = 3600,
    max_cycles: int = 10,
    max_memory_mb: float = 400.0,
) -> tuple[bool, str]:
    """Determine whether an existing browser session should be recycled to prevent resource creep."""
    if driver is None:
        return False, "no_driver"

    if not is_browser_responsive(driver):
        return True, "Browser session is unresponsive"

    if max_cycles > 0 and cycle_count >= max_cycles:
        return True, f"Browser reached maximum cycle count ({cycle_count}/{max_cycles})"

    if max_age_seconds > 0 and created_at:
        age_seconds = time.time() - created_at
        if age_seconds >= max_age_seconds:
            return True, f"Browser reached maximum lifetime ({int(age_seconds)}s/{max_age_seconds}s)"

    # Memory check if accessible
    browser_pid = getattr(driver, "browser_pid", None)
    if browser_pid:
        try:
            from scraper.resources import get_process_memory_mb

            rss = get_process_memory_mb(browser_pid)
            if rss and rss > max_memory_mb:
                return True, f"Browser memory usage ({rss:.1f} MB) exceeded limit ({max_memory_mb:.1f} MB)"
        except Exception:
            pass

    return False, "healthy"


def _atexit_cleanup_driver():
    global _active_driver
    if _active_driver is not None:
        try:
            log("[driver] atexit: closing active browser session")
            safe_quit_driver(_active_driver)
        except Exception:
            pass
        _active_driver = None


atexit.register(_atexit_cleanup_driver)


def ensure_driver(current_driver=None, max_attempts: int = 5, delay_seconds: float = 4.0):
    global _active_driver

    # 1. Check if current driver is still responsive and healthy
    if current_driver is not None:
        if is_browser_responsive(current_driver):
            log(
                f"[driver] Reusing responsive Chrome instance (session id={getattr(current_driver, 'session_id', 'unknown')})"
            )
            _active_driver = current_driver
            return current_driver
        else:
            log("[driver] Existing driver is unresponsive; closing before recreating")
            safe_quit_driver(current_driver)
            current_driver = None
            _active_driver = None
    elif _active_driver is not None:
        if is_browser_responsive(_active_driver):
            log(
                f"[driver] Reusing responsive active Chrome instance (session id={getattr(_active_driver, 'session_id', 'unknown')})"
            )
            return _active_driver
        else:
            log("[driver] Active driver is unresponsive; closing before recreating")
            safe_quit_driver(_active_driver)
            _active_driver = None

    ensure_sufficient_fd_limit(4096)
    cleanup_chrome_profile_locks()
    reap_zombie_children()

    chrome_version = get_chrome_major_version()
    if chrome_version:
        log(f"[driver] Auto-detected Chrome major version: {chrome_version}")
    else:
        log("[driver] Could not auto-detect Chrome version; letting undetected-chromedriver self-detect.")

    last_exc = None
    headless = get_headless()
    profile_path = get_chrome_profile_path()

    for attempt in range(1, max_attempts + 1):
        # Resource headroom check
        open_fds = get_open_fd_count()
        soft_limit, _ = get_fd_limits()
        if open_fds is not None and soft_limit and open_fds >= int(soft_limit * 0.90):
            log(
                f"[driver] Warning: FD usage high before attempt {attempt} ({open_fds}/{soft_limit}); triggering emergency cleanup"
            )
            emergency_resource_cleanup()

        reap_zombie_children()
        before_children = get_child_pids(os.getpid())
        driver = None

        try:
            options = uc.ChromeOptions()
            if headless:
                options.headless = True
                options.add_argument("--headless=new")

            if profile_path:
                options.user_data_dir = os.path.abspath(profile_path)

            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--disable-gpu")
            options.add_argument("--window-size=1280,720")

            # Low-memory settings
            options.add_argument("--disable-extensions")
            options.add_argument("--disable-background-networking")
            options.add_argument("--disable-background-timer-throttling")
            options.add_argument("--disable-renderer-backgrounding")
            options.add_argument("--disable-sync")
            options.add_argument("--mute-audio")
            options.add_argument("--disable-blink-features=AutomationControlled")
            options.add_argument(f"--user-agent={MOBILE_USER_AGENT}")

            options.add_experimental_option(
                "prefs",
                {
                    "profile.default_content_setting_values.notifications": 2,
                    "profile.password_manager_enabled": False,
                    "credentials_enable_service": False,
                },
            )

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
                version_main=chrome_version,
            )

            # Establish explicit bounded timeouts to prevent indefinite hangs
            try:
                driver.set_page_load_timeout(60.0)
                driver.set_script_timeout(30.0)
                driver.implicitly_wait(5.0)
            except Exception as timeout_err:
                log(f"[driver] Warning: could not set explicit driver timeouts: {timeout_err}")

            try:
                ua = driver.execute_script("return navigator.userAgent;")
                log(f"[driver] navigator.userAgent = {ua}")
            except Exception as e:
                log(f"[driver] Could not read navigator.userAgent: {e}")

            log(f"[driver] Connected, session id={driver.session_id}")
            inject_cookies_from_file(driver)

            # Record successful browser start
            log_event(
                "INFO",
                "browser",
                "browser_startup_success",
                "Chrome instance started successfully",
                {"session_id": driver.session_id},
            )
            _active_driver = driver
            return driver
        except Exception as e:
            last_exc = e

            # Clean up if driver was constructed but subsequent step failed
            if driver is not None:
                log(f"[driver] Driver created but initialization failed: {e}. Closing driver immediately.")
                safe_quit_driver(driver)
                driver = None
            else:
                # uc.Chrome failed before returning driver - kill any orphaned children of this process
                after_children = get_child_pids(os.getpid())
                orphaned = after_children - before_children
                if orphaned:
                    log(
                        f"[driver] Cleaning up {len(orphaned)} orphaned child process(es) from failed launch: {orphaned}"
                    )
                    for pid in orphaned:
                        terminate_process_tree(pid, timeout=2.0)
                    reap_zombie_children()

            # Check for resource exhaustion (EMFILE)
            if is_resource_exhaustion_exception(e):
                log(f"[driver] Resource exhaustion detected (EMFILE / Errno 24) on attempt {attempt}: {e}")
                report_resource_exhaustion(e, {"attempt": attempt, "open_fds": get_open_fd_count()})
                emergency_resource_cleanup()

            log(f"[driver] Failed to launch Chrome (attempt {attempt}/{max_attempts}): {e}")
            log_event("ERROR", "browser", "browser_startup_failure", str(e), {"attempt": attempt})

            if attempt < max_attempts:
                # Bounded exponential backoff with jitter
                base_delay = max(1.0, float(delay_seconds)) if delay_seconds > 0 else 0.0
                if base_delay > 0:
                    backoff = min(30.0, base_delay * (2 ** (attempt - 1))) + random.uniform(0.2, 1.5)
                    log(f"[driver] Backing off for {backoff:.1f}s before attempt {attempt + 1}...")
                    time.sleep(backoff)

    raise RuntimeError(f"Could not launch Chrome after {max_attempts} attempts: {last_exc}")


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
                            log(
                                f"[login] Clicking dialog button: '{btn.text}' using CSS selector '{sel}' (aria-label: '{aria_label}')"
                            )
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
                    ".//*[translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')='continue']",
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

        if (
            "captcha" in page_text
            or "confirm your identity" in page_text
            or "prove you're not a robot" in page_text
            or "security check" in page_text
        ):
            return "captcha"

        lock_phrases = [
            "account has been locked",
            "your account was locked",
            "account is disabled",
            "locked your account",
            "deactivated your account",
        ]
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
            "the password you’ve entered is incorrect",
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

        feed_elements = driver.find_elements(
            By.CSS_SELECTOR, "div[role='feed'], a[aria-label='Home'], div[data-pagelet*='Feed']"
        )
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

        refuse_phrases = CHECKPOINT_PHRASES + [
            "confirm your identity",
            "prove you're not a robot",
            "try another way",
            "security code",
            "two-factor",
            "2-factor",
            "approve this login",
            "your account was locked",
            "account is disabled",
        ]
        for phrase in refuse_phrases:
            if phrase in page_text:
                log(f"[overlay] Refusing to dismiss overlays. Found blocking phrase: '{phrase}'")
                return actions

        dialogs = driver.find_elements(
            By.CSS_SELECTOR, "[role='dialog'], [role='alertdialog'], #cookie-banner, .cookie_banner"
        )
        for dialog in dialogs:
            try:
                dialog_text = dialog.text or ""
                dialog_text_lower = dialog_text.lower()

                if any(p in dialog_text_lower for p in refuse_phrases):
                    log("[overlay] Skipping dialog with checkpoint/security text inside")
                    continue

                buttons = dialog.find_elements(
                    By.CSS_SELECTOR, "button, [role='button'], a, input[type='button'], input[type='submit']"
                )
                for btn in buttons:
                    if not btn.is_displayed():
                        continue
                    btn_text = (btn.text or btn.get_attribute("aria-label") or btn.get_attribute("value") or "").strip()
                    btn_text_lower = btn_text.lower()

                    is_safe = False
                    if btn_text_lower in [
                        "not now",
                        "maybe later",
                        "close",
                        "dismiss",
                        "skip",
                        "ok",
                        "decline optional cookies",
                        "decline",
                        "allow all cookies",
                        "only allow essential cookies",
                    ]:
                        is_safe = True
                    elif btn_text_lower == "continue":
                        if (
                            "continue as" in dialog_text_lower
                            or "save your login info" in dialog_text_lower
                            or "save login info" in dialog_text_lower
                        ):
                            is_safe = True

                    if is_safe:
                        log(f"[overlay] Clicking safe button '{btn_text}' in dialog context '{context}'")
                        try:
                            btn.click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", btn)

                        action = {"overlay_excerpt": dialog_text[:150], "button_clicked": btn_text, "context": context}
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
            "[role='button']",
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
            feed = driver.find_elements(
                By.CSS_SELECTOR, "div[role='feed'], a[aria-label='Home'], div[data-pagelet*='Feed']"
            )
            has_login_fields = (
                len(driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")) > 0
            )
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
    from scraper.login_debug import start_login_debug_attempt, record_login_debug_stage, finalize_login_debug_bundle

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
        attempt_mobile_login(driver, email, password, conn=conn, attempt_id=attempt_id)

        is_ok, reason = check_session_status(driver)
        classification = classify_login_page(driver)

        try:
            has_login_fields = (
                len(driver.find_elements(By.CSS_SELECTOR, "input[name='pass'], input[type='password']")) > 0
            )
        except Exception:
            has_login_fields = False

        if not is_ok and (classification in ["login_form", "password_only", "unknown"] or has_login_fields):
            log("[login] Mobile login did not succeed or still on login page. Trying desktop fallback login...")
            attempt_desktop_login(driver, email, password, conn=conn, attempt_id=attempt_id)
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
                session_status_reason=reason,
            )
        except Exception as finalize_err:
            log(f"[login-debug] Failed to finalize login debug bundle: {finalize_err}")

    from scraper.notifications import send_alert

    if conn is not None:
        if final_success:
            now_str = dt.datetime.now(dt.UTC).isoformat()
            send_alert(
                conn,
                "auto_relogin",
                f"The scraper automatically re-logged in at {now_str}.",
                subject_prefix="Auto Re-Login",
            )
        elif final_status == "checkpoint":
            send_alert(
                conn,
                "login_checkpoint",
                "Risk checkpoint detected. Manual cookie sync may be required.",
                subject_prefix="Login Checkpoint",
            )
        elif final_status == "captcha":
            send_alert(
                conn,
                "login_checkpoint",
                "CAPTCHA detected. Manual cookie sync may be required.",
                subject_prefix="Login CAPTCHA",
            )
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
                return (
                    False,
                    f"Login form detected on page (email inputs: {len(email_inputs)}, password inputs: {len(pass_inputs)})",
                )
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
        return False, f"Session check error: {e}"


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
    driver, target_candidates=None, max_scrolls=20, base_delay=2.5, no_growth_limit=3, collector=None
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
            log(f"[scrape] Error during scroll #{i + 1}: {e}")
            break

    res = {
        "scrolls": scrolls_done,
        "final_candidate_count": prev_count,
        "no_growth_streak": no_growth_streak,
        "stopped_reason": stopped_reason,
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
        collector=collector,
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


def capture_element_screenshot_base64(driver, element) -> str | None:
    """Capture a screenshot of a specific element by scrolling to center,

    taking a viewport screenshot, and cropping to the element's bounding rect using PIL.
    """
    try:
        from PIL import Image
        import io
        import base64

        # Scroll element to center of viewport
        driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'});", element)
        time.sleep(0.7)  # Let the DOM settle after scrolling

        # Get element's bounding rect relative to the viewport
        rect = driver.execute_script(
            "var r = arguments[0].getBoundingClientRect();return {x: r.x, y: r.y, w: r.width, h: r.height};", element
        )
        if not rect or rect["w"] <= 0 or rect["h"] <= 0:
            log("[screenshot] Element has zero size, falling back to element.screenshot_as_png")
            png_bytes = element.screenshot_as_png
        else:
            # Take a full-viewport PNG
            viewport_png = driver.get_screenshot_as_png()
            if not viewport_png:
                log("[screenshot] get_screenshot_as_png() returned empty bytes")
                return None

            img = Image.open(io.BytesIO(viewport_png))
            vp_w, vp_h = img.size

            # Compute crop box — clamp to viewport bounds
            left = max(0, int(rect["x"]))
            top = max(0, int(rect["y"]))
            right = min(vp_w, int(rect["x"] + rect["w"]))
            bottom = min(vp_h, int(rect["y"] + rect["h"]))

            if right <= left or bottom <= top:
                log("[screenshot] Crop box is empty, falling back to element.screenshot_as_png")
                png_bytes = element.screenshot_as_png
            else:
                cropped = img.crop((left, top, right, bottom))
                out = io.BytesIO()
                cropped.save(out, format="PNG")
                png_bytes = out.getvalue()
                log(f"[screenshot] Viewport crop: rect=({left},{top},{right},{bottom}) from viewport {vp_w}x{vp_h}")

        if png_bytes:
            try:
                img = Image.open(io.BytesIO(png_bytes))
                width, height = img.size
                max_width = 800
                if width > max_width:
                    new_height = int((max_width / width) * height)
                    img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
                    out_bytes = io.BytesIO()
                    img.save(out_bytes, format="PNG")
                    png_bytes = out_bytes.getvalue()
                    log(f"[screenshot] Resized from {width}x{height} to {max_width}x{new_height}")
            except Exception as img_err:
                log(f"[screenshot] Resize failed, using original: {img_err}")
            return base64.b64encode(png_bytes).decode("utf-8")
    except Exception as e:
        log(f"[screenshot] Failed to capture element screenshot: {e}")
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
                item.startswith("com.google.Chrome")
                or item.startswith(".org.chromium")
                or item.startswith("chromedriver_")
                or "fb_dom_dump" in item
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
