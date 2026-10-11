# worker.py
"""Standalone entrypoint for the scraper worker process.

Runs the scrape loop (scraper.jobs.main_loop) to completion/shutdown in its
own OS process, instead of as a background thread inside the web process.
Both processes run inside the same Fly Machine, sharing the same SQLite DB
and data volume -- see README's "Process split" section for why this is a
plain supervised-OS-process split (supervisor.py) rather than Fly's
Machine-per-process-group feature.

`.env` loading and all other bootstrap config happens implicitly on import
of scraper.config (imported transitively below), same as main.py.
"""

import os
import signal
import threading

from scraper.config import get_settings
from scraper.jobs import main_loop
from scraper.logging import log
from scraper.resources import ensure_sufficient_fd_limit, log_resource_diagnostics
from scraper.state import health_state

_stop_event = threading.Event()


def _handle_shutdown_signal(signum, _frame):
    log(f"[worker] Received signal {signum}; requesting graceful shutdown (waiting for the current cycle to finish)...")
    health_state.update(worker_status="shutting_down")
    _stop_event.set()


def main() -> None:
    settings = get_settings()
    pid = os.getpid()
    log(
        f"[worker] Starting worker process (pid={pid}) "
        f"db={os.path.abspath(settings.DB_PATH)} headless={settings.HEADLESS}"
    )

    ensure_sufficient_fd_limit(4096)
    log_resource_diagnostics("worker_startup")

    health_state.record_heartbeat("starting")
    health_state.update(worker_pid=pid, worker_status="starting")

    signal.signal(signal.SIGTERM, _handle_shutdown_signal)
    signal.signal(signal.SIGINT, _handle_shutdown_signal)

    try:
        main_loop(stop_event=_stop_event)
    except Exception as e:
        log(f"[worker] Fatal error in worker loop: {e}")
        health_state.update(scraper_loop_alive=False, worker_status="crashed", last_error_message=str(e))
        from scraper.error_reporting import notify_exception

        notify_exception(e, context={"component": "worker_main", "pid": pid})
        raise
    else:
        health_state.update(scraper_loop_alive=False, worker_status="stopped")
    finally:
        log(f"[worker] Worker process (pid={pid}) exiting")


if __name__ == "__main__":
    main()
