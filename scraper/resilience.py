# scraper/resilience.py
import time
import random
import datetime as dt
import threading
from typing import Optional, Dict, Any


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        failure_threshold: int = 3,
        cooldown_seconds: float = 60.0,
        backoff_factor: float = 2.0,
        max_cooldown: float = 3600.0,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.backoff_factor = backoff_factor
        self.max_cooldown = max_cooldown

        self.state = "CLOSED"  # CLOSED, OPEN, HALF_OPEN
        self.failure_count = 0
        self.last_failure_time: Optional[float] = None
        self.last_error: Optional[str] = None
        self.next_allowed_at: Optional[float] = None
        self.current_cooldown = cooldown_seconds

    def record_success(self):
        old_state = self.state
        self.state = "CLOSED"
        self.failure_count = 0
        self.last_failure_time = None
        self.last_error = None
        self.next_allowed_at = None
        self.current_cooldown = self.cooldown_seconds
        if old_state != "CLOSED":
            from scraper.logging import log_event

            log_event(
                "INFO",
                "health",
                "circuit_breaker_state",
                f"Circuit breaker '{self.name}' transitioned from {old_state} to CLOSED",
            )

    def record_failure(self, error_message: str):
        self.failure_count += 1
        self.last_failure_time = time.time()
        self.last_error = error_message

        old_state = self.state
        if self.state in ("CLOSED", "HALF_OPEN"):
            if self.failure_count >= self.failure_threshold or self.state == "HALF_OPEN":
                self.state = "OPEN"
                # Exponential backoff with jitter
                pow_factor = self.failure_count - self.failure_threshold
                base = min(self.max_cooldown, self.cooldown_seconds * (self.backoff_factor ** max(0, pow_factor)))
                jitter = random.uniform(0.9, 1.1)
                self.current_cooldown = min(self.max_cooldown, base * jitter)
                self.next_allowed_at = time.time() + self.current_cooldown
                from scraper.logging import log_event

                log_event(
                    "WARNING",
                    "health",
                    "circuit_breaker_state",
                    f"Circuit breaker '{self.name}' transitioned from {old_state} to OPEN. Next check allowed in {int(self.current_cooldown)}s.",
                )

    def allow_execution(self) -> bool:
        if self.state == "CLOSED":
            return True
        if self.state == "OPEN":
            if time.time() >= (self.next_allowed_at or 0.0):
                self.state = "HALF_OPEN"
                from scraper.logging import log_event

                log_event(
                    "INFO",
                    "health",
                    "circuit_breaker_state",
                    f"Circuit breaker '{self.name}' entered HALF_OPEN state (cooldown expired).",
                )
                return True
            return False
        if self.state == "HALF_OPEN":
            return True
        return False

    def get_status_dict(self) -> Dict[str, Any]:
        next_allowed_iso = None
        if self.next_allowed_at:
            next_allowed_iso = dt.datetime.fromtimestamp(self.next_allowed_at, dt.UTC).isoformat()
        return {
            "state": self.state,
            "failure_count": self.failure_count,
            "last_error": self.last_error,
            "next_allowed_at": next_allowed_iso,
            "current_cooldown_seconds": self.current_cooldown,
        }


# Global circuit breakers
session_breaker = CircuitBreaker(
    "facebook_session", failure_threshold=2, cooldown_seconds=300.0, backoff_factor=2.0, max_cooldown=3600.0
)
vision_breaker = CircuitBreaker(
    "vision", failure_threshold=2, cooldown_seconds=600.0, backoff_factor=2.0, max_cooldown=3600.0
)
smtp_breaker = CircuitBreaker(
    "smtp", failure_threshold=2, cooldown_seconds=600.0, backoff_factor=2.0, max_cooldown=3600.0
)

_group_breakers: Dict[str, CircuitBreaker] = {}
_group_breakers_lock = threading.Lock()


def get_group_breaker(group_url: str) -> CircuitBreaker:
    with _group_breakers_lock:
        if group_url not in _group_breakers:
            _group_breakers[group_url] = CircuitBreaker(
                name=f"group_{group_url}",
                failure_threshold=3,
                cooldown_seconds=120.0,
                backoff_factor=2.0,
                max_cooldown=1800.0,
            )
        return _group_breakers[group_url]


def get_all_breakers_status() -> Dict[str, Any]:
    status = {
        "facebook_session": session_breaker.get_status_dict(),
        "vision": vision_breaker.get_status_dict(),
        "smtp": smtp_breaker.get_status_dict(),
    }
    with _group_breakers_lock:
        for group_url, breaker in _group_breakers.items():
            status[f"group_{group_url}"] = breaker.get_status_dict()
    return status


def get_next_sleep_seconds(consecutive_failures: int, min_interval: int, max_interval: int) -> float:
    normal_sleep = random.uniform(min_interval, max_interval)
    if consecutive_failures == 0:
        return normal_sleep

    # Calculate exponential backoff starting at 60s
    backoff = 60.0 * (2.0 ** (consecutive_failures - 1))
    jitter = random.uniform(0.9, 1.1)
    total_backoff = min(3600.0, backoff * jitter)

    return max(normal_sleep, total_backoff)
