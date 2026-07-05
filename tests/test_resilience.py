# tests/test_resilience.py
import time
from scraper.resilience import CircuitBreaker, get_next_sleep_seconds
from scraper.logging import log, LOG_BUFFER

def test_circuit_breaker_flow():
    breaker = CircuitBreaker(name="test", failure_threshold=2, cooldown_seconds=1)
    
    # Initial state CLOSED
    assert breaker.allow_execution() is True
    assert breaker.state == "CLOSED"
    
    # Record first failure
    breaker.record_failure("error 1")
    assert breaker.allow_execution() is True
    assert breaker.state == "CLOSED"
    
    # Record second failure -> triggers OPEN
    breaker.record_failure("error 2")
    assert breaker.allow_execution() is False
    assert breaker.state == "OPEN"
    
    # Sleep to exceed cooldown
    time.sleep(1.1)
    
    # State should become HALF_OPEN
    assert breaker.allow_execution() is True
    assert breaker.state == "HALF_OPEN"
    
    # Success in HALF-OPEN -> resets to CLOSED
    breaker.record_success()
    assert breaker.allow_execution() is True
    assert breaker.state == "CLOSED"
    assert breaker.failure_count == 0

def test_circuit_breaker_half_open_failure():
    breaker = CircuitBreaker(name="test2", failure_threshold=2, cooldown_seconds=1)
    
    breaker.record_failure("1")
    breaker.record_failure("2")
    assert breaker.state == "OPEN"
    
    time.sleep(1.1)
    assert breaker.state == "OPEN" # checked at transition
    assert breaker.allow_execution() is True
    assert breaker.state == "HALF_OPEN"
    
    # Failure in HALF-OPEN -> instantly goes to OPEN
    breaker.record_failure("half open fail")
    assert breaker.allow_execution() is False
    assert breaker.state == "OPEN"

def test_backoff_calculation():
    # Min = 10, Max = 100
    # No failures -> random interval between min and max
    val_zero = get_next_sleep_seconds(0, 10, 100)
    assert 10 <= val_zero <= 100
    
    # 1 failure -> [54, 100] (since backoff is 60s * jitter = 54..66, and normal sleep is up to 100)
    val = get_next_sleep_seconds(1, 10, 100)
    assert 54 <= val <= 100
    
    # Many failures -> clamped to maximum of 3600s backoff
    val_many = get_next_sleep_seconds(10, 10, 100)
    assert 3240.0 <= val_many <= 3600.0

def test_log_redaction():
    # Secrets should be redacted in logging
    from scraper.config import get_settings
    get_settings().FB_PASSWORD = "SuperSecretPassword123"
    get_settings().FB_EMAIL = "email@example.com"
    
    # Clear log buffer first
    LOG_BUFFER.clear()
    
    log("Logged password SuperSecretPassword123 and email@example.com here")
    assert len(LOG_BUFFER) > 0
    logged_msg = LOG_BUFFER[-1]
    
    assert "SuperSecretPassword123" not in logged_msg
    assert "[REDACTED]" in logged_msg
    assert "email@example.com" not in logged_msg
