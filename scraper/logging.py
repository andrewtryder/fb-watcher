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


# Regex to redact secrets/passwords/keys in dictionary keys
SECRET_KEYS_RE = re.compile(r"(password|key|cookie|auth|token|credential|pass|secret|session)", re.IGNORECASE)

# Common sensitive patterns in log messages and strings
_COOKIE_RE = re.compile(r"(c_user|xs|fr|datr|sb|session_token)=[^;&\s\"'>]+", re.IGNORECASE)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]{8,}", re.IGNORECASE)
_KEY_PARAM_RE = re.compile(
    r"((?:api[_-]?key|token|secret|password|passwd|pwd)\s*[:=]\s*['\"]?)([^'\"\s&]{4,})(['\"]?)",
    re.IGNORECASE,
)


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
        elif isinstance(v, str):
            redacted[k] = redact_message(v)
        else:
            redacted[k] = v
    return redacted


def redact_message(message: str) -> str:
    if not message:
        return message
    redacted = message

    # Attempt to redact values from application settings
    try:
        import os
        from scraper.config import get_settings

        settings = get_settings()
        for secret_val in (
            settings.FB_PASSWORD,
            os.getenv("FB_PASSWORD"),
            settings.FB_EMAIL,
            settings.SMTP_PASSWORD,
            os.getenv("SMTP_PASSWORD"),
            settings.honeybadger_key,
            settings.PUSHOVER_APP_KEY,
            os.getenv("PUSHOVER_APP_KEY"),
            settings.PUSHOVER_USER_KEY,
            os.getenv("PUSHOVER_USER_KEY"),
            os.getenv("WEB_PASSWORD"),
            os.getenv("FLY_API_TOKEN"),
        ):
            if secret_val and len(secret_val) > 3:
                redacted = redacted.replace(secret_val, "[REDACTED]")
    except Exception:
        pass

    redacted = _COOKIE_RE.sub(r"\1=[REDACTED]", redacted)
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _KEY_PARAM_RE.sub(r"\1[REDACTED]\3", redacted)
    return redacted


def log_event(level: str, component: str, event: str, message: str, context: dict = None) -> None:
    now = dt.datetime.now(dt.UTC)
    now_iso = now.isoformat().replace("+00:00", "Z")

    redacted_message = redact_message(message)
    redacted_context = redact_dict(context) if context else None

    # Check if structured JSON output is requested
    import os

    log_format = os.getenv("LOG_FORMAT", "").lower()
    if log_format == "json" or os.getenv("LOG_STRUCTURED", "").lower() in ("1", "true", "yes"):
        record = {
            "timestamp": now_iso,
            "level": level,
            "component": component,
            "event": event,
            "message": redacted_message,
        }
        if redacted_context:
            record["context"] = redacted_context
        print(json.dumps(record), flush=True)
    else:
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
            "config": "scraper",
        }
        mapped_comp = lbl_mapping.get(comp_candidate, comp_candidate)
        if mapped_comp in ("web", "scraper", "browser", "facebook", "vision", "smtp", "db", "health"):
            component = mapped_comp
            event = "log"
            message = msg[end_idx + 1 :].strip()

    log_event("INFO", component, event, message)
