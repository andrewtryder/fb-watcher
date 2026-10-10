# scraper/runtime_state.py
import threading
from typing import Optional

_LOG_BUFFER_MAX = 100
_RUNTIME_STATUS_FILENAME = "worker_runtime.json"


class ThreadSafeRuntimeState:
    """In-memory session/run/log state for *this* process.

    `session_status` and `last_run` are also published to (and, on read,
    preferred from) a small shared file so a separate web process -- which
    never calls the setters itself once the scraper loop runs as its own
    OS process -- can still surface the worker's latest values. See
    scraper/worker_status.py for why a file rather than a new service.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_status = "OK"
        self._last_run: Optional[str] = None
        self._log_buffer: list[str] = []

    def _publish(self) -> None:
        from scraper import worker_status

        with self._lock:
            snapshot = {"session_status": self._session_status, "last_run": self._last_run}
        worker_status.write_json(_RUNTIME_STATUS_FILENAME, snapshot)

    def get_session_status(self) -> str:
        from scraper import worker_status

        published = worker_status.read_json(_RUNTIME_STATUS_FILENAME)
        if "session_status" in published:
            return published["session_status"]
        with self._lock:
            return self._session_status

    def set_session_status(self, value: str) -> None:
        with self._lock:
            self._session_status = value
        self._publish()

    def get_last_run(self) -> Optional[str]:
        from scraper import worker_status

        published = worker_status.read_json(_RUNTIME_STATUS_FILENAME)
        if "last_run" in published:
            return published["last_run"]
        with self._lock:
            return self._last_run

    def set_last_run(self, value: str) -> None:
        with self._lock:
            self._last_run = value
        self._publish()

    def append_log(self, entry: str) -> None:
        from scraper import worker_status

        with self._lock:
            self._log_buffer.append(entry)
            if len(self._log_buffer) > _LOG_BUFFER_MAX:
                self._log_buffer.pop(0)
        worker_status.append_log_line(entry)

    def get_log_buffer(self) -> list[str]:
        from scraper import worker_status

        published = worker_status.read_log_tail(_LOG_BUFFER_MAX)
        if published:
            return published
        with self._lock:
            return list(self._log_buffer)

    def clear_log_buffer(self) -> None:
        from scraper import worker_status

        with self._lock:
            self._log_buffer.clear()
        worker_status.clear_log()


runtime_state = ThreadSafeRuntimeState()
