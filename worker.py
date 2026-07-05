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

_stop_event = threading.Event()


def _handle_shutdown_signal(signum, _frame):
    log(f"[worker] Received signal {signum}; requesting graceful shutdown "
        "(waiting for the current cycle to finish)...")
    _stop_event.set()


def main() -> None:
    settings = get_settings()
    log(f"[worker] Starting worker process (pid={os.getpid()}) "
        f"db={os.path.abspath(settings.DB_PATH)} headless={settings.HEADLESS}")

    signal.signal(signal.SIGTERM, _handle_shutdown_signal)
    signal.signal(signal.SIGINT, _handle_shutdown_signal)

    main_loop(stop_event=_stop_event)
    log(f"[worker] Worker process (pid={os.getpid()}) exiting")


if __name__ == "__main__":
    main()
