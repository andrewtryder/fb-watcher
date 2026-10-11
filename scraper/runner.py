# scraper/runner.py
"""Lifecycle wrapper around the scraper's background main loop.

This exists so the web process can start/stop the scraper loop explicitly
and deterministically instead of firing a bare daemon thread that cannot be
told to stop. It does not solve every issue with running the scraper inside
the web process (e.g. it still assumes a single worker/process — see
README/architecture notes for the longer-term option of splitting the web
and worker into separate services), but it does make the current in-process
approach shut down cleanly on SIGTERM/app shutdown instead of being killed
mid-cycle.
"""

import threading

from scraper.logging import log


class ScraperRunner:
    def __init__(self, target=None):
        # Imported lazily so `scraper.jobs` (and its heavy import graph) is
        # only pulled in when a runner is actually constructed/started.
        self._target = target
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.is_alive():
            log("[runner] Scraper thread already running; ignoring duplicate start() call")
            return

        target = self._target
        if target is None:
            from scraper.jobs import main_loop

            target = main_loop

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=target,
            kwargs={"stop_event": self._stop_event},
            daemon=True,
            name="scraper-main-loop",
        )
        self._thread.start()
        log("[runner] Scraper thread started")

    def stop(self, timeout: float = 30.0) -> None:
        if not self.is_alive():
            return
        log(f"[runner] Stopping scraper thread (waiting up to {timeout}s for the current cycle to finish)...")
        self._stop_event.set()
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            log(
                "[runner] WARNING: scraper thread did not stop within timeout; it will be "
                "killed when the process exits."
            )
        else:
            log("[runner] Scraper thread stopped cleanly")

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()
