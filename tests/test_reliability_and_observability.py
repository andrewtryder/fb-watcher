# tests/test_reliability_and_observability.py
import datetime as dt
import os
import signal
import sqlite3
import time
from unittest.mock import MagicMock, patch

import pytest

from app.health import api_health
from scraper import worker_status
from scraper.blob_store import prune_orphaned_screenshots
from scraper.error_reporting import (
    clear_alert_rate_limits,
    get_alert_fingerprint,
    notify_exception,
    should_throttle_alert,
)
from scraper.logging import redact_dict, redact_message
from scraper.state import ThreadSafeHealthState
from supervisor import get_supervisor_status, supervise, write_supervisor_status
import worker


@pytest.fixture(autouse=True)
def cleanup_rate_limits():
    clear_alert_rate_limits()
    yield
    clear_alert_rate_limits()


# ============================================================================
# 1. Stale Heartbeats & Worker Liveness Detection
# ============================================================================


def test_evaluate_staleness_fresh_heartbeat():
    state = ThreadSafeHealthState()
    now_iso = dt.datetime.now(dt.UTC).isoformat()
    snapshot = {
        "scraper_loop_alive": True,
        "scraper_loop_last_heartbeat_at": now_iso,
        "current_backoff_seconds": 60.0,
        "worker_pid": os.getpid(),
        "worker_status": "running",
    }
    evaluated = state._evaluate_staleness(snapshot)
    assert evaluated["is_stale"] is False
    assert evaluated["scraper_loop_alive"] is True
    assert evaluated["worker_status"] == "running"
    assert evaluated["heartbeat_age_seconds"] is not None
    assert evaluated["heartbeat_age_seconds"] < 10.0


def test_evaluate_staleness_old_timestamp():
    state = ThreadSafeHealthState()
    # Heartbeat 15 minutes ago
    old_iso = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=15)).isoformat()
    snapshot = {
        "scraper_loop_alive": True,
        "scraper_loop_last_heartbeat_at": old_iso,
        "current_backoff_seconds": 0.0,
        "worker_pid": os.getpid(),
        "worker_status": "running",
    }
    evaluated = state._evaluate_staleness(snapshot)
    assert evaluated["is_stale"] is True
    assert evaluated["scraper_loop_alive"] is False
    assert evaluated["worker_status"] == "stale"
    assert evaluated["heartbeat_age_seconds"] > 800.0


def test_evaluate_staleness_dead_pid():
    state = ThreadSafeHealthState()
    now_iso = dt.datetime.now(dt.UTC).isoformat()
    # Mock PID 99999999 which is not a running process
    with patch("scraper.worker_status.is_pid_alive", return_value=False):
        snapshot = {
            "scraper_loop_alive": True,
            "scraper_loop_last_heartbeat_at": now_iso,
            "current_backoff_seconds": 0.0,
            "worker_pid": 99999999,
            "worker_status": "running",
        }
        evaluated = state._evaluate_staleness(snapshot)
        assert evaluated["is_stale"] is True
        assert evaluated["scraper_loop_alive"] is False
        assert evaluated["worker_status"] == "crashed"


def test_is_pid_alive_helper():
    assert worker_status.is_pid_alive(os.getpid()) is True
    assert worker_status.is_pid_alive(None) is False
    # Negative/reserved PID should be False
    assert worker_status.is_pid_alive(-999) is False


# ============================================================================
# 2. Process Restarts & Supervisor Telemetry
# ============================================================================


def test_supervisor_status_publication_and_restart_tracking(tmp_path, monkeypatch):
    status_file = tmp_path / "supervisor_status.json"
    monkeypatch.setattr("supervisor._status_dir", lambda: str(tmp_path))

    data = {
        "supervisor_pid": 1234,
        "status": "running",
        "children": {
            "web": {"pid": 1235, "restarts_total": 0, "last_exit_code": None},
            "worker": {"pid": 1236, "restarts_total": 2, "last_exit_code": 1},
        },
    }
    write_supervisor_status(data)
    assert status_file.exists()

    loaded = get_supervisor_status()
    assert loaded["supervisor_pid"] == 1234
    assert loaded["children"]["worker"]["restarts_total"] == 2


def test_supervisor_records_restart_in_supervise(tmp_path, monkeypatch):
    monkeypatch.setattr("supervisor._status_dir", lambda: str(tmp_path))
    monkeypatch.setattr("supervisor.RESTART_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr("supervisor.POLL_INTERVAL_SECONDS", 0.01)

    # Let worker exit once with code 42, then restart, then signal shutdown
    proc_web = MagicMock()
    proc_web.pid = 1001
    proc_web.poll.return_value = None

    proc_worker_1 = MagicMock()
    proc_worker_1.pid = 1002
    proc_worker_1.poll.side_effect = [42]

    proc_worker_2 = MagicMock()
    proc_worker_2.pid = 1003
    proc_worker_2.poll.return_value = None

    spawn_calls = []

    def mock_popen(cmd):
        spawn_calls.append(cmd)
        if len(spawn_calls) == 1:
            return proc_web
        elif len(spawn_calls) == 2:
            return proc_worker_1
        else:
            # On restart, trigger supervisor shutdown after starting proc_worker_2
            import supervisor

            supervisor._shutting_down = True
            return proc_worker_2

    with patch("subprocess.Popen", side_effect=mock_popen):
        code = supervise(["web"], ["worker"])
        assert code == 0

    status = get_supervisor_status()
    assert status["status"] == "stopped"
    assert status["children"]["worker"]["restarts_total"] == 1
    assert status["children"]["worker"]["last_exit_code"] == 42


# ============================================================================
# 3. Failed Status Publication & Stale Temp Files
# ============================================================================


def test_failed_status_publication_fallback_to_memory(tmp_path, monkeypatch):
    state = ThreadSafeHealthState()
    state.update(worker_status="in_memory_only", scraper_loop_alive=True)

    # Simulate read failure / corrupted status file
    monkeypatch.setattr("scraper.worker_status.read_json", lambda _: {})

    snapshot = state.get_snapshot()
    assert snapshot["worker_status"] == "in_memory_only"
    assert snapshot["scraper_loop_alive"] is True


def test_clean_stale_tmp_files(tmp_path, monkeypatch):
    monkeypatch.setattr("scraper.worker_status._status_dir", lambda: str(tmp_path))

    # Create one fresh tmp file and one old tmp file
    fresh_tmp = tmp_path / ".worker_status_fresh.tmp"
    fresh_tmp.write_text("fresh")

    old_tmp = tmp_path / ".worker_status_old.tmp"
    old_tmp.write_text("old")
    # Backdate old_tmp mtime by 1 hour
    old_time = time.time() - 3600
    os.utime(str(old_tmp), (old_time, old_time))

    cleaned = worker_status.clean_stale_tmp_files(max_age_seconds=300)
    assert cleaned == 1
    assert not old_tmp.exists()
    assert fresh_tmp.exists()


# ============================================================================
# 4. Graceful Shutdown & Signal Handling
# ============================================================================


def test_worker_shutdown_signal_updates_status():
    from scraper.state import health_state

    worker._stop_event.clear()

    worker._handle_shutdown_signal(signal.SIGTERM, None)
    assert worker._stop_event.is_set()

    snapshot = health_state.get_snapshot()
    assert snapshot["worker_status"] == "shutting_down"


def test_worker_main_lifecycle_clean_shutdown(monkeypatch):
    from scraper.state import health_state

    monkeypatch.setattr("worker.main_loop", lambda stop_event=None: None)
    monkeypatch.setattr("worker.ensure_sufficient_fd_limit", lambda _: None)
    monkeypatch.setattr("worker.log_resource_diagnostics", lambda _: None)

    worker.main()

    snapshot = health_state.get_snapshot()
    assert snapshot["scraper_loop_alive"] is False
    assert snapshot["worker_status"] == "stopped"


def test_worker_main_lifecycle_crash_reporting(monkeypatch):
    from scraper.state import health_state

    def fail_loop(stop_event=None):
        raise RuntimeError("simulated boom")

    monkeypatch.setattr("worker.main_loop", fail_loop)
    monkeypatch.setattr("worker.ensure_sufficient_fd_limit", lambda _: None)
    monkeypatch.setattr("worker.log_resource_diagnostics", lambda _: None)

    with pytest.raises(RuntimeError):
        worker.main()

    snapshot = health_state.get_snapshot()
    assert snapshot["scraper_loop_alive"] is False
    assert snapshot["worker_status"] == "crashed"
    assert "simulated boom" in snapshot["last_error_message"]


# ============================================================================
# 5. Alert Deduplication & Honeybadger Rate Limiting
# ============================================================================


def test_alert_rate_limiting_and_suppression():
    exc = ValueError("connection timeout to facebook")
    ctx = {"component": "scraper", "group": "test_group"}
    fp = get_alert_fingerprint(exc, ctx)

    # First occurrence should not be throttled
    throttled, suppressed = should_throttle_alert(fp, window_seconds=60)
    assert throttled is False
    assert suppressed == 0

    # Immediate second occurrence should be throttled
    throttled, suppressed = should_throttle_alert(fp, window_seconds=60)
    assert throttled is True
    assert suppressed == 1

    # Same exception with different component has distinct fingerprint
    different_ctx = {"component": "notifications", "group": "test_group"}
    fp_diff = get_alert_fingerprint(exc, different_ctx)
    throttled_diff, _ = should_throttle_alert(fp_diff, window_seconds=60)
    assert throttled_diff is False


def test_notify_exception_sanitizes_context_and_includes_suppression(monkeypatch):
    sent_notices = []
    mock_hb = MagicMock()
    mock_hb.notify = lambda exc, **kwargs: sent_notices.append((exc, kwargs))
    mock_hb_module = MagicMock()
    mock_hb_module.honeybadger = mock_hb

    monkeypatch.setattr("scraper.error_reporting.error_reporting_enabled", lambda: True)
    monkeypatch.setattr("scraper.error_reporting._configured", True)

    with patch.dict("sys.modules", {"honeybadger": mock_hb_module}):
        # 1. Send first alert
        notify_exception(
            RuntimeError("db error"),
            context={"db_password": "supersecretpassword", "component": "db"},
            throttle_window_seconds=60,
        )
        assert len(sent_notices) == 1
        _, kwargs1 = sent_notices[0]
        ctx1 = kwargs1.get("context", {})
        assert ctx1["db_password"] == "[REDACTED]"
        assert "_throttled_occurrences_suppressed" not in ctx1

        # 2. Trigger throttled attempts
        notify_exception(
            RuntimeError("db error"),
            context={"db_password": "supersecretpassword", "component": "db"},
            throttle_window_seconds=60,
        )
        assert len(sent_notices) == 1  # Throttled, not sent

        # 3. Simulate throttle window expiration
        fp = get_alert_fingerprint(RuntimeError("db error"), {"component": "db"})
        from scraper.error_reporting import _RECENT_ALERTS

        _RECENT_ALERTS[fp]["last_sent"] -= 1000.0  # Move into past

        notify_exception(
            RuntimeError("db error"),
            context={"db_password": "supersecretpassword", "component": "db"},
            throttle_window_seconds=60,
        )
        assert len(sent_notices) == 2
        _, kwargs2 = sent_notices[1]
        ctx2 = kwargs2.get("context", {})
        assert ctx2["_throttled_occurrences_suppressed"] == 1


# ============================================================================
# 6. Structured Logging & Secret Redaction
# ============================================================================


def test_redact_message_patterns():
    msg = "User logged in with c_user=100012345; xs=deadbeef123; and Bearer eyJhbGciOiJIUzI1NiJ9.test"
    redacted = redact_message(msg)
    assert "100012345" not in redacted
    assert "c_user=[REDACTED]" in redacted
    assert "xs=[REDACTED]" in redacted
    assert "Bearer [REDACTED]" in redacted


def test_redact_dict_keys_and_values():
    d = {
        "session_token": "abc123xyz",
        "nested": {
            "api_key": "secret123",
            "safe": "hello",
            "url": "https://example.com?token=xyz987",
        },
    }
    redacted = redact_dict(d)
    assert redacted["session_token"] == "[REDACTED]"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert redacted["nested"]["safe"] == "hello"


# ============================================================================
# 7. Bounded Retention for Screenshots
# ============================================================================


def test_prune_orphaned_screenshots(tmp_path, monkeypatch):
    monkeypatch.setattr("scraper.blob_store.get_screenshots_dir", lambda: str(tmp_path))

    # Screenshot 1: Referenced in DB, old
    s1 = tmp_path / "referenced.png"
    s1.write_text("png1")
    os.utime(str(s1), (time.time() - 2000, time.time() - 2000))

    # Screenshot 2: Not referenced, old
    s2 = tmp_path / "orphan_old.png"
    s2.write_text("png2")
    os.utime(str(s2), (time.time() - 2000, time.time() - 2000))

    # Screenshot 3: Not referenced, fresh
    s3 = tmp_path / "orphan_fresh.png"
    s3.write_text("png3")

    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_cursor.fetchall.return_value = [(str(s1),)]

    deleted = prune_orphaned_screenshots(mock_conn, max_age_seconds=1000)
    assert deleted == 1
    assert s1.exists()
    assert not s2.exists()
    assert s3.exists()


# ============================================================================
# 8. Differentiated Component Health & Diagnostics Trends
# ============================================================================


def test_api_health_components_and_trends(monkeypatch):
    mock_db = MagicMock()
    mock_db.execute.return_value = None

    from scraper.state import health_state

    health_state.update(
        scraper_loop_alive=True,
        worker_status="running",
        browser_starts_total=5,
        browser_restarts_total=2,
        cycles_completed_total=40,
        cycles_failed_total=1,
        peak_open_fds=42,
    )

    monkeypatch.setattr(
        "supervisor.get_supervisor_status",
        lambda: {
            "status": "running",
            "children": {
                "worker": {"restarts_total": 3},
                "web": {"restarts_total": 0},
            },
        },
    )

    health = api_health(mock_db)

    assert health["overall_status"] == "degraded" or health["overall_status"] == "healthy"
    assert "components" in health
    assert health["components"]["web"]["alive"] is True
    assert health["components"]["database"]["reachable"] is True
    assert health["components"]["worker"]["worker_status"] == "running"
    assert health["components"]["supervisor"]["status"] == "running"

    assert "trends" in health
    assert health["trends"]["browser_starts_total"] == 5
    assert health["trends"]["browser_restarts_total"] == 2
    assert health["trends"]["cycles_completed_total"] == 40
    assert health["trends"]["cycles_failed_total"] == 1
    assert health["trends"]["peak_open_fds"] == 42
    assert health["trends"]["process_restarts_total"] == 3


def test_prune_orphaned_screenshots_no_conn_prevents_deletion(tmp_path, monkeypatch):
    """If conn is None, prune_orphaned_screenshots must abort and delete zero files."""
    monkeypatch.setattr("scraper.blob_store.get_screenshots_dir", lambda: str(tmp_path))

    old_screenshot = tmp_path / "saved_post.png"
    old_screenshot.write_text("png_content")
    os.utime(str(old_screenshot), (time.time() - 2000, time.time() - 2000))

    deleted = prune_orphaned_screenshots(None, max_age_seconds=1000)
    assert deleted == 0
    assert old_screenshot.exists()


def test_prune_orphaned_screenshots_db_error_prevents_deletion(tmp_path, monkeypatch):
    """If the reference query fails or times out, prune_orphaned_screenshots must abort and delete zero files."""
    monkeypatch.setattr("scraper.blob_store.get_screenshots_dir", lambda: str(tmp_path))

    old_screenshot = tmp_path / "saved_post.png"
    old_screenshot.write_text("png_content")
    os.utime(str(old_screenshot), (time.time() - 2000, time.time() - 2000))

    mock_conn = MagicMock()
    mock_conn.cursor.side_effect = sqlite3.OperationalError("database is locked")

    deleted = prune_orphaned_screenshots(mock_conn, max_age_seconds=1000)
    assert deleted == 0
    assert old_screenshot.exists()


def test_api_health_stopped_worker_produces_unhealthy_status():
    """An unexpectedly stopped worker must produce an overall unhealthy status."""
    mock_db = MagicMock()
    mock_db.execute.return_value = None

    from scraper.state import health_state

    health_state.update(
        scraper_loop_alive=False,
        worker_status="stopped",
    )

    health = api_health(mock_db)
    assert health["overall_status"] == "unhealthy"
    assert health["components"]["worker"]["status"] == "unhealthy"
