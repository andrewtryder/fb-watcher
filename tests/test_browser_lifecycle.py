"""Regression and unit tests for Chrome resource management and browser lifecycle.

Verifies:
1. Chrome starts successfully but cookie injection fails -> driver is safely closed (no leak).
2. Chrome startup fails repeatedly -> bounded backoff and controlled failure without leaks.
3. An existing browser becomes unresponsive -> detected and safely replaced.
4. driver.quit() raises an exception -> does not crash or leave resources uncleaned.
5. Multiple scraping cycles run without accumulating browser processes (browser reuse and recycling).
6. Worker shutdown cleans up browser resources.
7. Active Chrome profile locks are preserved while stale locks are safely removed.
8. Resource exhaustion (EMFILE / Errno 24) triggers controlled backoff and rate-limited Honeybadger reporting.
"""

import errno
import os
import threading
import time
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

import scraper.browser as browser_mod
from scraper.browser import (
    cleanup_chrome_profile_locks,
    ensure_driver,
    is_browser_responsive,
    safe_quit_driver,
    should_recycle_browser,
)
from scraper.jobs import main_loop
from scraper.resources import (
    report_resource_exhaustion,
)


@pytest.fixture(autouse=True)
def reset_browser_state():
    browser_mod._active_driver = None
    yield
    browser_mod._active_driver = None


# ---------------------------------------------------------------------------
# 1. Cookie injection failure closes driver
# ---------------------------------------------------------------------------


@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/test-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.cleanup_chrome_profile_locks")
@patch("scraper.browser.time.sleep")
def test_cookie_injection_failure_closes_driver(_mock_sleep, _cleanup, _ver, _hl, _profile):
    """When uc.Chrome succeeds but cookie injection fails, the driver must be closed immediately."""
    mock_driver = MagicMock()
    mock_driver.session_id = "test-session-1"
    mock_driver.execute_script.return_value = "Mozilla/5.0"

    with patch("scraper.browser.uc.Chrome", return_value=mock_driver):
        with patch("scraper.browser.inject_cookies_from_file", side_effect=RuntimeError("cookie injection failed")):
            with pytest.raises(RuntimeError, match="Could not launch Chrome after 1 attempts"):
                ensure_driver(None, max_attempts=1, delay_seconds=0)

    # The driver that was constructed must have been quit / closed safely
    mock_driver.quit.assert_called_once()
    assert browser_mod._active_driver is None


# ---------------------------------------------------------------------------
# 2. Chrome startup fails repeatedly
# ---------------------------------------------------------------------------


@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/test-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.cleanup_chrome_profile_locks")
def test_chrome_startup_fails_repeatedly_with_backoff(_cleanup, _ver, _hl, _profile):
    """Repeated Chrome launch failures use bounded backoff and raise a descriptive error."""
    sleep_calls = []

    def record_sleep(seconds):
        sleep_calls.append(seconds)

    with patch("scraper.browser.uc.Chrome", side_effect=RuntimeError("Connection refused")):
        with patch("scraper.browser.time.sleep", side_effect=record_sleep):
            with pytest.raises(RuntimeError, match="Could not launch Chrome after 3 attempts: Connection refused"):
                ensure_driver(None, max_attempts=3, delay_seconds=2.0)

    # 3 attempts -> 2 backoff sleeps
    assert len(sleep_calls) == 2
    # First sleep base is 2.0 (plus jitter >= 0.2)
    assert sleep_calls[0] >= 2.0
    # Second sleep base is 4.0 (plus jitter >= 0.2)
    assert sleep_calls[1] >= 4.0


# ---------------------------------------------------------------------------
# 3. An existing browser becomes unresponsive
# ---------------------------------------------------------------------------


@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/test-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.cleanup_chrome_profile_locks")
def test_unresponsive_browser_is_replaced(_cleanup, _ver, _hl, _profile):
    """When an existing driver is unresponsive, it is closed and replaced with a fresh driver."""
    dead_driver = MagicMock()
    dead_driver.session_id = "dead-session"
    type(dead_driver).current_url = PropertyMock(side_effect=RuntimeError("chrome disconnected"))

    fresh_driver = MagicMock()
    fresh_driver.session_id = "fresh-session"
    fresh_driver.execute_script.return_value = "Mozilla/5.0"

    with patch("scraper.browser.uc.Chrome", return_value=fresh_driver):
        with patch("scraper.browser.inject_cookies_from_file"):
            result = ensure_driver(dead_driver, max_attempts=1)

    dead_driver.quit.assert_called_once()
    assert result is fresh_driver


# ---------------------------------------------------------------------------
# 4. driver.quit() raises an exception
# ---------------------------------------------------------------------------


def test_safe_quit_driver_handles_driver_quit_exception():
    """safe_quit_driver must not raise if driver.quit() throws, and still cleans resources."""
    buggy_driver = MagicMock()
    buggy_driver.quit.side_effect = RuntimeError("DevToolsActivePort file doesn't exist")
    buggy_driver.browser_pid = 99999999

    executor = MagicMock()
    buggy_driver.command_executor = executor

    # Must complete cleanly without raising
    safe_quit_driver(buggy_driver)

    buggy_driver.quit.assert_called_once()
    executor.close.assert_called_once()


# ---------------------------------------------------------------------------
# 5. Multiple scraping cycles run without accumulating browser processes
# ---------------------------------------------------------------------------


@patch("scraper.jobs.get_next_sleep_seconds", return_value=999)
@patch("scraper.jobs.get_group_breaker")
@patch("scraper.jobs.session_breaker")
@patch("scraper.jobs.cleanup_temp_files")
@patch("scraper.jobs.prune_old_posts")
@patch("scraper.jobs.verify_matched_links_validity")
@patch("scraper.jobs.scrape_once")
def test_multiple_cycles_reuse_healthy_browser_and_recycle(
    _mock_scrape_once,
    _verify,
    _prune,
    _cleanup,
    mock_session_breaker,
    mock_get_group_breaker,
    _next_sleep,
    tmp_path,
    monkeypatch,
):
    """Healthy browser is reused across cycles and recycled when max_cycles is reached."""
    import scraper.scraper as scr
    from scraper.config import get_settings

    db_path = str(tmp_path / "lifecycle.db")
    monkeypatch.setattr(get_settings(), "DB_PATH", db_path)
    conn = scr.init_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Lifecycle Group", "https://m.facebook.com/groups/lifecycle", "2026-07-04T00:00:00Z"),
    )
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("chair", "2026-07-04T00:00:00Z"),
    )
    # Set browser_max_cycles to 2 in runtime settings so cycle 3 triggers recycle
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('browser_max_cycles', '2')")
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('reuse_browser', '1')")
    conn.commit()

    mock_session_breaker.allow_execution.return_value = True
    group_breaker = MagicMock()
    group_breaker.allow_execution.return_value = True
    mock_get_group_breaker.return_value = group_breaker

    driver_instances = [MagicMock(name="Driver1"), MagicMock(name="Driver2")]
    for d in driver_instances:
        d.current_url = "https://m.facebook.com"
        d.session_id = "session-" + d._extract_mock_name()

    driver_factory = iter(driver_instances)
    active_driver_holder = [None]

    def mock_ensure_driver(current_driver, **_kwargs):
        if current_driver is not None and is_browser_responsive(current_driver):
            return current_driver
        new_d = next(driver_factory)
        active_driver_holder[0] = new_d
        return new_d

    cycle_count = [0]

    class StopAfterThreeCycles(Exception):
        pass

    def sleep_hook(seconds):
        if seconds == 999:
            cycle_count[0] += 1
            if cycle_count[0] >= 3:
                raise StopAfterThreeCycles()

    with patch("scraper.jobs.init_db", return_value=conn):
        with patch("scraper.jobs.ensure_driver", side_effect=mock_ensure_driver):
            with patch("scraper.jobs.time.sleep", side_effect=sleep_hook):
                with pytest.raises(StopAfterThreeCycles):
                    main_loop()

    # Cycle 1: Driver1 created.
    # Cycle 2: Driver1 reused (cycles completed = 1 < 2).
    # Cycle 3: Driver1 recycled because cycle_count reached 2! Driver2 created.
    assert cycle_count[0] == 3
    # Driver1 must have been closed when recycled
    driver_instances[0].quit.assert_called()


# ---------------------------------------------------------------------------
# 6. Worker shutdown cleans up browser resources
# ---------------------------------------------------------------------------


@patch("scraper.jobs.cleanup_temp_files")
@patch("scraper.jobs.prune_old_posts")
@patch("scraper.jobs.dispatch_pending_alerts")
@patch("scraper.jobs.session_breaker")
@patch("scraper.jobs.get_group_breaker")
@patch("scraper.jobs.scrape_once")
def test_worker_shutdown_cleans_up_browser(
    _scrape, _get_group_breaker, mock_session_breaker, _dispatch, _prune, _cleanup, tmp_path, monkeypatch
):
    """Setting stop_event gracefully terminates main_loop and calls safe_quit_driver on active driver."""
    import scraper.scraper as scr
    from scraper.config import get_settings

    db_path = str(tmp_path / "shutdown.db")
    monkeypatch.setattr(get_settings(), "DB_PATH", db_path)
    conn = scr.init_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Shutdown Group", "https://m.facebook.com/groups/shutdown", "2026-07-04T00:00:00Z"),
    )
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("sofa", "2026-07-04T00:00:00Z"),
    )
    conn.commit()

    mock_session_breaker.allow_execution.return_value = True

    mock_driver = MagicMock(name="ActiveDriver")
    mock_driver.current_url = "https://m.facebook.com"
    mock_driver.session_id = "shutdown-session"

    stop_event = threading.Event()

    def mock_stop_sleep(seconds):
        stop_event.set()

    with patch("scraper.jobs.init_db", return_value=conn):
        with patch("scraper.jobs.ensure_driver", return_value=mock_driver):
            with patch("scraper.jobs.safe_quit_driver") as mock_safe_quit:

                def stop_during_wait(timeout=None):
                    stop_event.set()
                    return True

                stop_event.wait = stop_during_wait
                main_loop(stop_event=stop_event)

    # Outer finally must have called safe_quit_driver with mock_driver
    mock_safe_quit.assert_called_with(mock_driver)


# ---------------------------------------------------------------------------
# 7. Chrome profile locks: active locks preserved, stale locks removed
# ---------------------------------------------------------------------------


def test_chrome_profile_locks_not_removed_while_active(tmp_path, monkeypatch):
    """When a living Chrome process holds SingletonLock, locks must NOT be unlinked."""
    from scraper.config import override_settings

    profile_dir = tmp_path / "chrome-profile-active"
    profile_dir.mkdir()

    singleton_lock = profile_dir / "SingletonLock"
    current_pid = os.getpid()
    lock_target = f"test-host-{current_pid}"

    try:
        os.symlink(lock_target, str(singleton_lock))
    except (OSError, AttributeError):
        pytest.skip("Symlinks not supported on this platform")

    # Mock is_likely_chrome_process to report that current_pid is Chrome
    with patch("scraper.browser.is_likely_chrome_process", return_value=True):
        with override_settings(CHROME_PROFILE_PATH=str(profile_dir)):
            removed = cleanup_chrome_profile_locks()

    # Active lock must NOT be removed!
    assert removed == 0
    assert os.path.lexists(str(singleton_lock))


def test_chrome_profile_locks_removed_when_stale(tmp_path, monkeypatch):
    """When the process in SingletonLock is dead, the lock is stale and removed."""
    from scraper.config import override_settings

    profile_dir = tmp_path / "chrome-profile-stale"
    profile_dir.mkdir()

    singleton_lock = profile_dir / "SingletonLock"
    dead_pid = 99999999
    lock_target = f"test-host-{dead_pid}"

    try:
        os.symlink(lock_target, str(singleton_lock))
    except (OSError, AttributeError):
        pytest.skip("Symlinks not supported on this platform")

    with override_settings(CHROME_PROFILE_PATH=str(profile_dir)):
        removed = cleanup_chrome_profile_locks()

    assert removed >= 1
    assert not os.path.lexists(str(singleton_lock))


# ---------------------------------------------------------------------------
# 8. Resource exhaustion (EMFILE) triggers controlled backoff
# ---------------------------------------------------------------------------


@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/test-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.cleanup_chrome_profile_locks")
@patch("scraper.browser.emergency_resource_cleanup")
@patch("scraper.browser.report_resource_exhaustion")
def test_resource_exhaustion_emfile_triggers_cleanup_and_backoff(
    mock_report, mock_emergency, _cleanup, _ver, _hl, _profile
):
    """EMFILE error triggers emergency cleanup and rate-limited Honeybadger report."""
    emfile_error = OSError(errno.EMFILE, "Too many open files")

    with patch("scraper.browser.uc.Chrome", side_effect=emfile_error):
        with patch("scraper.browser.time.sleep") as mock_sleep:
            with pytest.raises(RuntimeError, match="Too many open files"):
                ensure_driver(None, max_attempts=2, delay_seconds=1.0)

    # Emergency resource cleanup must have been called on EMFILE
    assert mock_emergency.call_count >= 1
    # Resource exhaustion reporting must have been called
    assert mock_report.call_count >= 1
    # Bounded backoff sleep must have been called between attempts
    assert mock_sleep.call_count == 1


# ---------------------------------------------------------------------------
# 9. should_recycle_browser checks
# ---------------------------------------------------------------------------


def test_should_recycle_browser_age_and_cycle_limits():
    driver = MagicMock()
    driver.current_url = "https://m.facebook.com"

    # Healthy
    recycle, reason = should_recycle_browser(
        driver, created_at=time.time(), cycle_count=2, max_age_seconds=3600, max_cycles=10
    )
    assert not recycle
    assert reason == "healthy"

    # Cycle limit reached
    recycle, reason = should_recycle_browser(
        driver, created_at=time.time(), cycle_count=10, max_age_seconds=3600, max_cycles=10
    )
    assert recycle
    assert "cycle count" in reason.lower()

    # Age limit reached
    past = time.time() - 4000
    recycle, reason = should_recycle_browser(
        driver, created_at=past, cycle_count=2, max_age_seconds=3600, max_cycles=10
    )
    assert recycle
    assert "lifetime" in reason.lower()

    # Unresponsive
    type(driver).current_url = PropertyMock(side_effect=RuntimeError("browser dead"))
    recycle, reason = should_recycle_browser(
        driver, created_at=time.time(), cycle_count=1, max_age_seconds=3600, max_cycles=10
    )
    assert recycle
    assert "unresponsive" in reason.lower()


# ---------------------------------------------------------------------------
# 10. Honeybadger reporting rate-limiting
# ---------------------------------------------------------------------------


def test_report_resource_exhaustion_rate_limiting():
    """Honeybadger resource exhaustion reports must be rate-limited to avoid spam."""
    from scraper import resources

    resources._LAST_HB_REPORT_TIME = 0.0

    with patch("scraper.error_reporting.notify_exception", return_value=True) as mock_notify:
        with patch("scraper.error_reporting.error_reporting_enabled", return_value=True):
            with patch("scraper.error_reporting.is_test_environment", return_value=False):
                err = OSError(errno.EMFILE, "Too many open files")
                first = report_resource_exhaustion(err)
                assert first is True
                assert mock_notify.call_count == 1

                # Immediate second call must be suppressed by rate limit
                second = report_resource_exhaustion(err)
                assert second is False
                assert mock_notify.call_count == 1  # No duplicate call


# ---------------------------------------------------------------------------
# 11. ensure_driver(None) Reuses Active Driver & Sets Bounded Timeouts
# ---------------------------------------------------------------------------


def test_ensure_driver_none_reuses_active_driver():
    """Calling ensure_driver(None) must reuse a responsive global _active_driver without recreating."""
    mock_driver = MagicMock()
    mock_driver.session_id = "reused-session-123"
    browser_mod._active_driver = mock_driver

    with patch("scraper.browser.is_browser_responsive", return_value=True):
        with patch("scraper.browser.uc.Chrome") as mock_chrome:
            driver = ensure_driver(None)
            assert driver is mock_driver
            mock_chrome.assert_not_called()


@patch("scraper.browser.get_chrome_profile_path", return_value="/tmp/test-profile")
@patch("scraper.browser.get_headless", return_value=True)
@patch("scraper.browser.get_chrome_major_version", return_value=120)
@patch("scraper.browser.cleanup_chrome_profile_locks")
@patch("scraper.browser.inject_cookies_from_file")
def test_ensure_driver_establishes_bounded_timeouts(_inject, _cleanup, _ver, _hl, _profile):
    """Creating a new Chrome driver sets explicit bounded page-load and script timeouts."""
    mock_driver = MagicMock()
    mock_driver.session_id = "bounded-timeout-session"
    mock_driver.execute_script.return_value = "Mozilla/5.0"

    with patch("scraper.browser.uc.Chrome", return_value=mock_driver):
        driver = ensure_driver(None)
        assert driver is mock_driver
        mock_driver.set_page_load_timeout.assert_called_with(60.0)
        mock_driver.set_script_timeout.assert_called_with(30.0)
        mock_driver.implicitly_wait.assert_called_with(5.0)


# ---------------------------------------------------------------------------
# 12. Zombie Process Reaping and Diagnostics
# ---------------------------------------------------------------------------


def test_reap_zombie_children_reaps_defunct_processes():
    """reap_zombie_children must reap terminated child processes without blocking."""
    import subprocess
    import sys
    from scraper.browser import reap_zombie_children

    # Spawn a fast-exiting child process
    proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(0)"])
    # Give the child a moment to terminate so it enters defunct/zombie state
    time.sleep(0.1)

    # Calling reap_zombie_children must reap this child
    reaped = reap_zombie_children()
    assert reaped >= 1

    # Verify the child is already reaped; calling waitpid on it raises ChildProcessError
    with pytest.raises(ChildProcessError):
        os.waitpid(proc.pid, os.WNOHANG)


def test_reap_zombie_children_handles_no_children_gracefully():
    """When no child processes exist, reap_zombie_children returns 0 without raising."""
    from scraper.browser import reap_zombie_children

    with patch("os.waitpid", side_effect=ChildProcessError("No child processes")):
        reaped = reap_zombie_children()
        assert reaped == 0


def test_safe_quit_driver_reaps_zombie_children():
    """safe_quit_driver must invoke reap_zombie_children to prevent zombie accumulation."""
    mock_driver = MagicMock()
    mock_driver.session_id = "zombie-test-session"
    mock_service_proc = MagicMock()
    mock_service_proc.poll.return_value = 0
    mock_driver.service.process = mock_service_proc

    with patch("scraper.browser.reap_zombie_children") as mock_reap:
        safe_quit_driver(mock_driver)
        mock_driver.quit.assert_called_once()
        mock_reap.assert_called()


def test_get_browser_process_counts_tracks_zombies():
    """get_browser_process_counts and get_resource_snapshot must track zombie processes."""
    from scraper.resources import get_browser_process_counts, get_resource_snapshot

    mock_child = MagicMock()
    mock_child.name.return_value = "chromedriver"
    mock_child.status.return_value = "zombie"

    mock_parent = MagicMock()
    mock_parent.children.return_value = [mock_child]

    with patch("psutil.pid_exists", return_value=True):
        with patch("psutil.Process", return_value=mock_parent):
            with patch("psutil.STATUS_ZOMBIE", "zombie"):
                counts = get_browser_process_counts(12345)
                assert counts["chromedriver_processes"] == 1
                assert counts["zombie_processes"] == 1

                snapshot = get_resource_snapshot()
                assert "zombie_processes" in snapshot
