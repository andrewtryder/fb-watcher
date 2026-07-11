"""Unit tests for supervisor.py, the process supervisor that runs the web
and worker processes side by side inside one container (see README's
"Process split" section). Uses tiny real Python subprocesses (rather than
the actual main.py/worker.py, which need a full app/browser environment)
so these tests exercise real process start/stop/restart/signal behavior
without mocking subprocess.Popen itself.

supervise() (the actual Popen/poll loop) is exercised directly from a
background thread; main()'s signal.signal() registration is *not*, since
that only works on the main thread of the main interpreter -- instead,
_handle_shutdown_signal is tested directly as a plain function.
"""
import signal
import sys
import threading
import time

import pytest

import supervisor

LONG_LIVED_SCRIPT = "import time; time.sleep(30)"
IMMEDIATE_EXIT_SCRIPT = "import sys; sys.exit(7)"
SIGTERM_AWARE_SCRIPT = (
    "import signal, sys, time\n"
    "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
    "time.sleep(30)\n"
)


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch):
    monkeypatch.setattr(supervisor, "POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(supervisor, "RESTART_BACKOFF_SECONDS", 0.1)
    monkeypatch.setattr(supervisor, "CHILD_SHUTDOWN_TIMEOUT_SECONDS", 5)
    yield
    supervisor._shutting_down = False


def _run_supervise_in_thread(web_script: str, worker_script: str):
    web_cmd = [sys.executable, "-c", web_script]
    worker_cmd = [sys.executable, "-c", worker_script]
    result = {}

    def run():
        result["exit_code"] = supervisor.supervise(web_cmd, worker_cmd)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def test_handle_shutdown_signal_sets_shutting_down_flag():
    supervisor._shutting_down = False
    supervisor._handle_shutdown_signal(signal.SIGTERM, None)
    assert supervisor._shutting_down is True
    supervisor._shutting_down = False


def test_web_process_crash_is_restarted():
    # Web exits immediately every time it starts; supervisor should keep
    # restarting it (and thus never exit on its own) until we signal it.
    thread, _result = _run_supervise_in_thread(IMMEDIATE_EXIT_SCRIPT, LONG_LIVED_SCRIPT)
    time.sleep(0.5)  # let a couple of restart cycles happen
    assert thread.is_alive(), "supervisor should still be running (worker process is alive)"

    supervisor._shutting_down = True
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_worker_process_crash_is_restarted():
    # Worker exits immediately every time it starts; supervisor should keep
    # restarting it (and thus never exit on its own) until we signal it.
    thread, _result = _run_supervise_in_thread(LONG_LIVED_SCRIPT, IMMEDIATE_EXIT_SCRIPT)
    time.sleep(0.5)  # let a couple of restart cycles happen
    assert thread.is_alive(), "supervisor should still be running (web process is alive)"

    supervisor._shutting_down = True
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_shutting_down_flag_terminates_both_children_gracefully():
    thread, result = _run_supervise_in_thread(SIGTERM_AWARE_SCRIPT, SIGTERM_AWARE_SCRIPT)
    time.sleep(0.3)

    supervisor._shutting_down = True

    thread.join(timeout=10)
    assert not thread.is_alive()
    assert result["exit_code"] == 0
