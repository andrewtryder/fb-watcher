# scraper/pushover.py
import base64
import requests
from scraper.logging import log


def send_pushover_message(
    user_key: str,
    app_key: str,
    message: str,
    title: str = "FB Watcher Alert",
    url: str = None,
    screenshot_base64: str = None,
    url_title: str = "Open Post on Facebook",
) -> tuple[bool, str]:
    """Send an alert message via the Pushover API, optionally with an attachment image."""
    if not user_key or not app_key:
        return False, "Pushover user key or app key is missing."

    data = {
        "token": app_key,
        "user": user_key,
        "message": message,
        "title": title,
    }
    if url:
        data["url"] = url
        data["url_title"] = url_title

    files = {}
    if screenshot_base64:
        try:
            image_data = base64.b64decode(screenshot_base64)
            files["attachment"] = ("screenshot.png", image_data, "image/png")
        except Exception as e:
            log(f"[pushover] Failed to decode base64 attachment: {e}")

    try:
        log(f"[pushover] Sending request to Pushover API for user: {user_key[:8]}...")
        resp = requests.post(
            "https://api.pushover.net/1/messages.json",
            data=data,
            files=files if files else None,
            timeout=15,
        )
        if resp.status_code == 200:
            log("[pushover] Pushover notification sent successfully.")
            return True, "Success"
        else:
            err_msg = f"HTTP {resp.status_code}: {resp.text}"
            log(f"[pushover] Pushover API failed: {err_msg}")
            return False, err_msg
    except Exception as e:
        log(f"[pushover] Network error contacting Pushover API: {e}")
        return False, str(e)
