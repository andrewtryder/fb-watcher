# Shared Facebook browser settings for local login scripts and the scraper.
import os
import re
import subprocess

FACEBOOK_MOBILE_URL = "https://m.facebook.com/"

MOBILE_USER_AGENT = os.getenv(
    "MOBILE_USER_AGENT",
    "Mozilla/5.0 (Linux; Android 14; Pixel 7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/129.0.0.0 Mobile Safari/537.36",
)


def get_chrome_major_version() -> int | None:
    try:
        macos_path = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.path.exists(macos_path):
            out = subprocess.check_output([macos_path, "--version"]).decode("utf-8").strip()
            m = re.search(r"Google Chrome (\d+)", out)
            if m:
                return int(m.group(1))
        for binary in ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]:
            try:
                out = subprocess.check_output([binary, "--version"]).decode("utf-8").strip()
                m = re.search(r"(\d+)\.\d+\.\d+", out)
                if m:
                    return int(m.group(1))
            except Exception:
                continue
    except Exception:
        pass
    return None
