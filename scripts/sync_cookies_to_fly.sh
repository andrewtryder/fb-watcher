#!/usr/bin/env bash
# Upload local cookies.json to the Fly.io persistent volume and restart the app.
# Use after logging in locally (login_once.py) and completing any 2FA/SMS steps.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

EXPORT_FIRST=0
for arg in "$@"; do
    case "$arg" in
        --export) EXPORT_FIRST=1 ;;
        -h|--help)
            echo "Usage: $0 [--export]"
            echo ""
            echo "  --export  Run export_cookies.py before uploading"
            echo ""
            echo "Uploads ./cookies.json to /data/cookies.json on Fly and restarts the app."
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 1
            ;;
    esac
done

if [[ "$EXPORT_FIRST" -eq 1 ]]; then
    echo "Exporting cookies from local chrome-profile..."
    PYTHONPATH=. .venv/bin/python scraper/export_cookies.py
fi

if [[ ! -f cookies.json ]]; then
    echo "cookies.json not found in $ROOT" >&2
    echo "Log in locally first:" >&2
    echo "  PYTHONPATH=. .venv/bin/python scraper/login_once.py" >&2
    echo "Then export:" >&2
    echo "  make export-cookies" >&2
    exit 1
fi

echo "Checking cookies.json for Facebook session cookies..."
PYTHONPATH=. .venv/bin/python - <<'PY'
import json
import sys

with open("cookies.json") as f:
    cookies = json.load(f)
names = {c.get("name") for c in cookies}
required = {"c_user", "xs"}
missing = required - names
if missing:
    print(f"WARNING: cookies.json is missing session keys: {', '.join(sorted(missing))}", file=sys.stderr)
    print("Re-run login_once.py, complete SMS/2FA, then export again.", file=sys.stderr)
    sys.exit(1)
print(f"OK: {len(cookies)} cookies, session keys present (c_user, xs)")
PY

if ! command -v fly >/dev/null 2>&1; then
    echo "fly CLI not found. Install: https://fly.io/docs/hands-on/install-flyctl/" >&2
    exit 1
fi

echo "Uploading cookies.json to Fly /data/cookies.json ..."
echo "Note: Fly secrets must point at the volume:"
echo "  fly secrets set DB_PATH=/data/posts.db CHROME_PROFILE_PATH=/data/chrome-profile COOKIES_JSON_PATH=/data/cookies.json"
fly ssh console -C "rm -f /data/cookies.json" >/dev/null 2>&1 || true
fly ssh sftp put cookies.json /data/cookies.json

echo "Restarting Fly app (next scrape cycle will inject cookies on Chrome startup)..."
fly apps restart

echo ""
echo "Done. Verify in ~2 minutes:"
echo "  fly logs | grep -E 'cookies.json|Login interstitial|session'"
