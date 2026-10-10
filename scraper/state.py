# scraper/state.py
import datetime as dt
import os
import threading
from typing import Dict, Any, Optional
from dataclasses import dataclass, field


@dataclass
class HealthState:
    web_started_at: Optional[str] = field(default_factory=lambda: dt.datetime.now(dt.UTC).isoformat())
    scraper_started_at: Optional[str] = None
    scraper_loop_alive: bool = False
    scraper_loop_last_heartbeat_at: Optional[str] = None
    last_cycle_started_at: Optional[str] = None
    last_cycle_finished_at: Optional[str] = None
    last_successful_cycle_at: Optional[str] = None
    last_successful_group_scrape_at: Optional[str] = None
    last_successful_group: Optional[str] = None
    last_match_saved_at: Optional[str] = None
    last_alert_sent_at: Optional[str] = None
    last_successful_scrape_at: Optional[str] = (
        None  # Backward-compatible alias (defined explicitly as last_successful_group_scrape_at)
    )
    facebook_session_status: str = "UNKNOWN"
    facebook_session_last_checked_at: Optional[str] = None

    consecutive_cycle_failures: int = 0
    consecutive_group_failures: int = 0
    consecutive_facebook_session_failures: int = 0
    consecutive_vision_failures: int = 0
    consecutive_smtp_failures: int = 0

    circuit_breakers: Dict[str, Any] = field(default_factory=dict)

    last_error_component: Optional[str] = None
    last_error_message: Optional[str] = None
    last_error_at: Optional[str] = None
    current_backoff_seconds: float = 0.0

    # Process and staleness observability
    worker_pid: Optional[int] = None
    worker_status: str = "stopped"
    published_at: Optional[str] = None
    heartbeat_age_seconds: Optional[float] = None
    is_stale: bool = False

    # Diagnostic long-term trends
    browser_starts_total: int = 0
    browser_restarts_total: int = 0
    browser_clean_exits_total: int = 0
    cycles_completed_total: int = 0
    cycles_failed_total: int = 0
    peak_open_fds: int = 0


_HEALTH_STATUS_FILENAME = "worker_health.json"


class ThreadSafeHealthState:
    def __init__(self):
        self._state = HealthState()
        self._lock = threading.Lock()

    def _compute_local_snapshot(self) -> Dict[str, Any]:
        """Snapshot of *this process's* in-memory state. Only meaningful in
        whichever process actually mutates health_state (the worker loop,
        or the web process in un-split/local-dev/test setups)."""
        with self._lock:
            import dataclasses

            snapshot = dataclasses.asdict(self._state)
            snapshot["worker_pid"] = os.getpid()
            snapshot["published_at"] = dt.datetime.now(dt.UTC).isoformat()
            snapshot["heartbeat_age_seconds"] = 0.0
            snapshot["is_stale"] = False
            # Ensure circuit_breakers contains serialized states
            from scraper.resilience import get_all_breakers_status

            snapshot["circuit_breakers"] = get_all_breakers_status()
            return snapshot

    def _publish(self) -> None:
        """Best-effort write-through so a separate web process (which never
        calls update()/increment_failure() itself) can see this process's
        latest health state. See scraper/worker_status.py."""
        from scraper import worker_status

        worker_status.write_json(_HEALTH_STATUS_FILENAME, self._compute_local_snapshot())

    def _evaluate_staleness(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """Inspect published snapshot timestamps and PID to detect stale or crashed worker state."""
        from scraper import worker_status

        now = dt.datetime.now(dt.UTC)

        heartbeat_str = snapshot.get("scraper_loop_last_heartbeat_at") or snapshot.get("published_at")
        age_seconds: Optional[float] = None
        if heartbeat_str:
            try:
                ts_str = heartbeat_str.replace("Z", "+00:00")
                parsed = dt.datetime.fromisoformat(ts_str)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.UTC)
                age_seconds = max(0.0, (now - parsed).total_seconds())
            except Exception:
                age_seconds = worker_status.get_file_age_seconds(_HEALTH_STATUS_FILENAME)
        else:
            age_seconds = worker_status.get_file_age_seconds(_HEALTH_STATUS_FILENAME)

        snapshot["heartbeat_age_seconds"] = round(age_seconds, 2) if age_seconds is not None else None

        backoff = float(snapshot.get("current_backoff_seconds") or 0.0)
        staleness_threshold = max(300.0, backoff * 2 + 60.0)

        pid = snapshot.get("worker_pid")
        pid_alive = worker_status.is_pid_alive(pid) if pid is not None else True

        is_stale = False
        if age_seconds is not None and age_seconds > staleness_threshold:
            is_stale = True
        if pid is not None and not pid_alive:
            is_stale = True
            snapshot["worker_status"] = "crashed"

        snapshot["is_stale"] = is_stale
        if is_stale:
            snapshot["scraper_loop_alive"] = False
            if snapshot.get("worker_status") not in ("crashed", "stopped", "shutting_down"):
                snapshot["worker_status"] = "stale"
        return snapshot

    def get_snapshot(self) -> Dict[str, Any]:
        """Return the most recently published health snapshot, preferring
        the cross-process file (kept fresh by whichever process is actually
        running the scrape loop) and falling back to this process's own
        in-memory state if nothing has been published yet. Evaluates staleness."""
        from scraper import worker_status

        published = worker_status.read_json(_HEALTH_STATUS_FILENAME)
        if published:
            return self._evaluate_staleness(published)
        return self._compute_local_snapshot()

    def record_heartbeat(self, status: str = "running") -> None:
        """Emits a fresh heartbeat with worker status."""
        now_iso = dt.datetime.now(dt.UTC).isoformat()
        with self._lock:
            self._state.scraper_loop_last_heartbeat_at = now_iso
            self._state.scraper_loop_alive = True
            self._state.worker_status = status
            self._state.is_stale = False
        self._publish()

    def update(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                if hasattr(self._state, k):
                    setattr(self._state, k, v)
        self._publish()

    def increment_failure(self, counter_name: str):
        with self._lock:
            if hasattr(self._state, counter_name):
                current = getattr(self._state, counter_name)
                setattr(self._state, counter_name, current + 1)
        self._publish()

    def reset_failure(self, counter_name: str):
        with self._lock:
            if hasattr(self._state, counter_name):
                setattr(self._state, counter_name, 0)
        self._publish()


health_state = ThreadSafeHealthState()
