# scraper/logging.py
import datetime as dt
import json
import re

from scraper.runtime_state import runtime_state


class _LogBufferProxy:
    """Thread-safe proxy for legacy LOG_BUFFER access in tests and API."""

    def append(self, item: str) -> None:
        runtime_state.append_log(item)

    def clear(self) -> None:
        runtime_state.clear_log_buffer()

    def __len__(self) -> int:
        return len(runtime_state.get_log_buffer())

    def __getitem__(self, index):
        return runtime_state.get_log_buffer()[index]


LOG_BUFFER = _LogBufferProxy()


def get_log_buffer() -> list[str]:
    return runtime_state.get_log_buffer()

# Regex to redact secrets/passwords/keys in strings
SECRET_KEYS_RE = re.compile(r"(password|key|cookie|auth|token|credential|pass|secret)", re.IGNORECASE)

def redact_dict(data: dict) -> dict:
    if not isinstance(data, dict):
        return data
    redacted = {}
    for k, v in data.items():
        if SECRET_KEYS_RE.search(k):
            redacted[k] = "[REDACTED]"
        elif isinstance(v, dict):
            redacted[k] = redact_dict(v)
        elif isinstance(v, list):
            redacted[k] = [redact_dict(item) if isinstance(item, dict) else item for item in v]
        else:
            redacted[k] = v
    return redacted

def redact_message(message: str) -> str:
    from scraper.config import get_settings
    settings = get_settings()
    password = settings.FB_PASSWORD
    email = settings.FB_EMAIL
    smtp_pass = settings.SMTP_PASSWORD
    
    redacted = message
    if password and len(password) > 3:
        redacted = redacted.replace(password, "[REDACTED]")
    if email and len(email) > 3:
        redacted = redacted.replace(email, "[REDACTED]")
    if smtp_pass and len(smtp_pass) > 3:
        redacted = redacted.replace(smtp_pass, "[REDACTED]")
    return redacted

def log_event(level: str, component: str, event: str, message: str, context: dict = None) -> None:
    now = dt.datetime.now(dt.UTC)
    # Full ISO for stdout / fly logs (always UTC); same instant for the web buffer so
    # the dashboard can render in the browser's local timezone.
    now_iso = now.isoformat().replace("+00:00", "Z")
    
    redacted_message = redact_message(message)
    redacted_context = redact_dict(context) if context else None
    
    ctx_str = f" | context: {json.dumps(redacted_context)}" if redacted_context else ""
    formatted_stdout = f"[{now_iso}] [{component}] {level}: {event} - {redacted_message}{ctx_str}"
    print(formatted_stdout, flush=True)
    
    # Update in-memory LOG_BUFFER for UI dashboard (ISO UTC; UI converts to local)
    truncated = redacted_message
    if len(truncated) > 300:
        truncated = truncated[:300] + "..."
    formatted_web = f"[{now_iso}] {truncated}"
    runtime_state.append_log(formatted_web)

# Backward-compatible log wrapper
def log(msg: str) -> None:
    component = "scraper"
    event = "generic_log"
    message = msg
    
    if msg.startswith("[") and "]" in msg:
        end_idx = msg.find("]")
        comp_candidate = msg[1:end_idx].strip()
        # map common labels to components
        lbl_mapping = {
            "driver": "browser",
            "login": "browser",
            "login-debug": "browser",
            "nav": "browser",
            "session": "browser",
            "scrape": "scraper",
            "main": "scraper",
            "validity": "browser",
            "cleanup": "scraper",
            "config": "scraper"
        }
        mapped_comp = lbl_mapping.get(comp_candidate, comp_candidate)
        if mapped_comp in ("web", "scraper", "browser", "facebook", "vision", "smtp", "db", "health"):
            component = mapped_comp
            event = "log"
            message = msg[end_idx+1:].strip()
            
    log_event("INFO", component, event, message)
