# scraper/logging.py
import datetime as dt
import json
import re

LOG_BUFFER = []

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
    import scraper.scraper as scr
    password = getattr(scr, "FB_PASSWORD", "")
    email = getattr(scr, "FB_EMAIL", "")
    smtp_pass = getattr(scr, "SMTP_PASSWORD", "")
    
    redacted = message
    if password and len(password) > 3:
        redacted = redacted.replace(password, "[REDACTED]")
    if email and len(email) > 3:
        redacted = redacted.replace(email, "[REDACTED]")
    if smtp_pass and len(smtp_pass) > 3:
        redacted = redacted.replace(smtp_pass, "[REDACTED]")
    return redacted

def log_event(level: str, component: str, event: str, message: str, context: dict = None) -> None:
    now_iso = dt.datetime.now(dt.UTC).isoformat()
    now_readable = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M")
    
    redacted_message = redact_message(message)
    redacted_context = redact_dict(context) if context else None
    
    ctx_str = f" | context: {json.dumps(redacted_context)}" if redacted_context else ""
    formatted_stdout = f"[{now_iso}] [{component}] {level}: {event} - {redacted_message}{ctx_str}"
    print(formatted_stdout, flush=True)
    
    # Update in-memory LOG_BUFFER for UI dashboard
    truncated = redacted_message
    if len(truncated) > 300:
        truncated = truncated[:300] + "..."
    formatted_web = f"[{now_readable}] {truncated}"
    LOG_BUFFER.append(formatted_web)
    if len(LOG_BUFFER) > 100:
        LOG_BUFFER.pop(0)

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
