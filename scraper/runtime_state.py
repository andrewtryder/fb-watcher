# scraper/runtime_state.py
import threading
from typing import Optional

_LOG_BUFFER_MAX = 100


class ThreadSafeRuntimeState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session_status = "OK"
        self._last_run: Optional[str] = None
        self._log_buffer: list[str] = []

    def get_session_status(self) -> str:
        with self._lock:
            return self._session_status

    def set_session_status(self, value: str) -> None:
        with self._lock:
            self._session_status = value

    def get_last_run(self) -> Optional[str]:
        with self._lock:
            return self._last_run

    def set_last_run(self, value: str) -> None:
        with self._lock:
            self._last_run = value

    def append_log(self, entry: str) -> None:
        with self._lock:
            self._log_buffer.append(entry)
            if len(self._log_buffer) > _LOG_BUFFER_MAX:
                self._log_buffer.pop(0)

    def get_log_buffer(self) -> list[str]:
        with self._lock:
            return list(self._log_buffer)

    def clear_log_buffer(self) -> None:
        with self._lock:
            self._log_buffer.clear()


runtime_state = ThreadSafeRuntimeState()
