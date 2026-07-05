# scraper/state.py
import datetime as dt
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
    last_successful_scrape_at: Optional[str] = None  # Backward-compatible alias (defined explicitly as last_successful_group_scrape_at)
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

    def get_snapshot(self) -> Dict[str, Any]:
        """Return the most recently published health snapshot, preferring
        the cross-process file (kept fresh by whichever process is actually
        running the scrape loop) and falling back to this process's own
        in-memory state if nothing has been published yet."""
        from scraper import worker_status
        published = worker_status.read_json(_HEALTH_STATUS_FILENAME)
        if published:
            return published
        return self._compute_local_snapshot()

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
