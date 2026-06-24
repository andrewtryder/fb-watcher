# Facebook Watcher Control Center

A lightweight, automated Facebook group scraper and keyword matching dashboard built with FastAPI, Selenium (undetected-chromedriver), and SQLite. It alerts you via email as soon as matching posts are discovered.

## Features

- **Multi-Group Scraping:** Configure multiple Facebook groups to watch directly from the Control Center.
- **Group-Specific Keywords:** Associate keywords with specific groups to filter target listings.
- **Stitch Design Interface:** A dark-mode, minimalist design featuring an interactive feed, diagnostics console, and email parameters configuration.
- **Disk Space Management:** Automatic cleanup of Chrome temporary files and old unmatched database records.

## Scrape funnel

The scraper uses a **match-first funnel** to minimize slow Copy link navigation and vision API usage:

1. **Dedup** — Skip posts already in `posts`, `seen_posts`, or seen earlier in the same cycle (by signature or `fb_post_id`).
2. **Text keyword** — If the post body matches a keyword, capture screenshot/images, Copy link once, save to `posts`, and send an alert.
3. **Cached images** — If every feed image was analyzed before with no keyword hit, record `seen_posts` only (no Copy link, no vision call).
4. **Vision** — Otherwise run Azure Vision on up to `VISION_MAX_IMAGES_PER_POST` images (default `2`). On match, Copy link and alert; on no match, `seen_posts` only.

Unmatched posts are **not** inserted into `posts`; they go to the lightweight `seen_posts` table for dedup.

### Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `GOOGLE_VISION_ENABLED` | `1` | Set to `0` to disable Google Vision fallback (code retained). Fly sets `0`. |
| `VISION_MAX_IMAGES_PER_POST` | `2` | Max feed images analyzed per post per cycle. |
| `MIN_INTERVAL_SECONDS` | `60` | Minimum wait between scrape cycles (Fly: `900` = 15 min). |
| `MAX_INTERVAL_SECONDS` | `240` | Maximum wait between scrape cycles (Fly: `1200` = 20 min). |

Google Vision credentials can remain in Fly secrets while disabled; the flag blocks all Google client init and calls.

---

## Getting Started (Local Development)

### 1. Requirements

- Python 3.12+
- Google Chrome (installed on the host system)
- Virtual Environment tool

### 2. Installation & Setup

Set up a virtual environment and install the required dependencies:

```bash
python3 -m venv .venv
make install
```

### 3. Editor Setup (Resolving IDE Import Errors)

If your editor displays import errors (red squiggly lines) for packages like `PIL` (Pillow), `selenium`, or `fastapi`:
- **VS Code:**
  1. Open the Command Palette (`Cmd+Shift+P` on macOS / `Ctrl+Shift+P` on Windows/Linux).
  2. Select **Python: Select Interpreter**.
  3. Select the interpreter path pointing to your local virtual environment: `./.venv/bin/python`.
- **PyCharm:**
  1. Open **Settings/Preferences** -> **Project** -> **Python Interpreter**.
  2. Select **Add Interpreter...** -> **Add Local Interpreter...**
  3. Choose **Existing Environment** and set the path to the executable inside `.venv/bin/python`.

Configure your environment variables by copying `.env` (or modifying the existing one):

```env
WEB_PASSWORD=watcher123
DB_PATH=data/posts.db
MIN_INTERVAL_SECONDS=60
MAX_INTERVAL_SECONDS=240
HEADLESS=1
```

### 3. Run the Application

Start the web application and background scraper locally:

```bash
make run
```

Access the panel at `http://localhost:8000`.

---

## Local Testing

We maintain a suite of unit and mock E2E integration tests to verify the scraping logic, API routes, and database operations.

To run all tests locally:

```bash
make test
```

> [!NOTE]
> **GitHub CI/CD Configuration:** End-to-end integration tests are kept strictly local to prevent browser and credential authorization failures inside headless GitHub actions runners. They will not be run as part of the GitHub deployment workflow.

---

## Facebook Session on Fly

Facebook may show SMS or identity checkpoints from an unfamiliar IP even when 2FA is not enabled on your account. The scraper on Fly cannot complete those checkpoints headlessly. When the dashboard shows a login/session warning, restore the session from your Mac.

### Required Fly path secrets

Persistent data must live on the mounted volume. If these secrets use relative paths (e.g. `data/posts.db`), keywords and cookies will reset on every deploy:

```bash
fly secrets set \
  DB_PATH=/data/posts.db \
  CHROME_PROFILE_PATH=/data/chrome-profile \
  COOKIES_JSON_PATH=/data/cookies.json \
  LOGIN_DEBUG_DIR=/data/debug/login
```

After deploy, logs should show:

```
[driver] Found cookies.json at /data/cookies.json. Injecting cookies...
[driver] Successfully injected N cookies.
```

### 1. Log in locally (interactive Chrome, mobile fingerprint)

Local login uses the same mobile URL and user agent as Fly:

```bash
PYTHONPATH=. .venv/bin/python scraper/login_once.py
```

Complete login and any SMS/verification prompts in the browser window, then press **Ctrl+C** when you see your feed.

### 2. Export and sync cookies to Fly

```bash
make sync-cookies-fresh
```

Or if you already ran `export_cookies.py`:

```bash
make sync-cookies
```

This uploads `cookies.json` to `/data/cookies.json` on the Fly volume and restarts the app. The next scrape cycle injects those cookies into Chrome automatically.

Verify session cookies exist before syncing:

```bash
python3 -c "import json; c=json.load(open('cookies.json')); print([x['name'] for x in c if x['name'] in ('c_user','xs')])"
```

You should see `['c_user', 'xs']`.

### Login debug artifacts on Fly

When auto re-login fails or hits a checkpoint, timestamped screenshots and DOM dumps are saved under `/data/debug/login` on the volume. List them via API:

```bash
curl -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login
curl -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login/20260624T165033_pre_login.png --output pre_login.png
```

### Optional: auto re-login on Fly

For password-only logins without risk checkpoints, set Fly secrets:

```bash
fly secrets set FB_EMAIL="your@email.com" FB_PASSWORD="your-password"
```

If cookies alone are not enough, sync the full Chrome profile with `tar` and `fly ssh sftp` (see `scripts/sync_cookies_to_fly.sh` for the cookie path).

---

## Docker Execution

You can build and deploy the entire stack using Docker:

### 1. Build the Image

```bash
make docker-build
```

### 2. Run the Stack

```bash
make docker-run
```

This starts the container in background mode, exposing the FastAPI dashboard at `http://localhost:8000`.

### 3. Stop the Container

```bash
make docker-stop
```
