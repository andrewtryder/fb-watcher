import threading

import pytest

from scraper.config import override_settings
from scraper.runtime_state import runtime_state


@pytest.fixture(autouse=True)
def isolate_worker_status_files(tmp_path):
    """Point the shared worker-status files (scraper/worker_status.py) at a
    per-test tmp dir so these tests don't read/write the real dev `data/`
    directory or leak state between test runs."""
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        yield


def test_runtime_state_concurrent_log_buffer():
    runtime_state.clear_log_buffer()
    errors = []

    def writer(prefix: str):
        try:
            for i in range(50):
                runtime_state.append_log(f"{prefix}-{i}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(f"t{idx}",)) for idx in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    buffer = runtime_state.get_log_buffer()
    assert len(buffer) <= 100
    assert len(buffer) > 0


def test_runtime_state_session_and_last_run():
    runtime_state.set_session_status("TESTING")
    runtime_state.set_last_run("2026-07-04T00:00:00+00:00")
    assert runtime_state.get_session_status() == "TESTING"
    assert runtime_state.get_last_run() == "2026-07-04T00:00:00+00:00"


def test_runtime_state_published_snapshot_visible_from_a_fresh_instance():
    """Simulate cross-process visibility: a brand new ThreadSafeRuntimeState
    (standing in for a separate web process that never calls the setters
    itself) should still see the session_status/last_run/log lines
    published by this one, via the shared worker_status files."""
    from scraper.runtime_state import ThreadSafeRuntimeState

    runtime_state.set_session_status("LOGGED_OUT")
    runtime_state.set_last_run("2026-07-04T01:02:03+00:00")
    runtime_state.append_log("hello from the worker")

    fresh = ThreadSafeRuntimeState()
    assert fresh.get_session_status() == "LOGGED_OUT"
    assert fresh.get_last_run() == "2026-07-04T01:02:03+00:00"
    assert "hello from the worker" in fresh.get_log_buffer()


def test_runtime_state_falls_back_to_local_state_when_nothing_published(monkeypatch):
    """If the shared status files can't be read at all (e.g. best-effort
    write failed), getters must still return this process's own in-memory
    values instead of blowing up or silently returning nothing."""
    from scraper import worker_status

    monkeypatch.setattr(worker_status, "read_json", lambda filename: {})
    monkeypatch.setattr(worker_status, "read_log_tail", lambda max_lines: [])

    runtime_state.set_session_status("LOCAL_ONLY")
    runtime_state.set_last_run("2026-07-04T09:00:00+00:00")
    runtime_state._log_buffer.clear()
    runtime_state._log_buffer.append("local-only-line")

    assert runtime_state.get_session_status() == "LOCAL_ONLY"
    assert runtime_state.get_last_run() == "2026-07-04T09:00:00+00:00"
    assert runtime_state.get_log_buffer() == ["local-only-line"]
