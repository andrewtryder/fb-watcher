# Facebook Watcher Control Center

A lightweight, automated Facebook group scraper and keyword matching dashboard built with FastAPI, Selenium (undetected-chromedriver), and SQLite. It alerts you via email as soon as matching posts are discovered.

## Features

- **Multi-Group Scraping:** Configure multiple Facebook groups to watch directly from the Control Center.
- **Group-Specific Keywords:** Associate keywords with specific groups to filter target listings.
- **Stitch Design Interface:** A dark-mode, minimalist design featuring an interactive feed, diagnostics console, and email parameters configuration.
- **Disk Space Management:** Automatic cleanup of Chrome temporary files and old unmatched database records.
- **Resilience and Observability:**
  - **Multi-Strategy Post Container Detection:** Uses both primary XPath selectors and five generic fallback CSS selectors (such as `div[role="article"]`, `div[data-ad-preview="message"]`, etc.) with parent-climbing logic to ensure robust target container extraction.
  - **See More Expansion:** Automatically scrolls and expands hidden "See more"/"Show more" text blocks inside post containers before text matching occurs.
  - **HTML Snapshot Parsing:** Extracts post text, timestamps, author metadata, and image links directly from local outerHTML snapshots to avoid `StaleElementReferenceException`.
  - **Element-Scoped Copy Link Fallback:** Fallback menu clicking (Copy link actions) is completely scoped to the specific post card element rather than globally searching by author name.
  - **Adaptive Feed Scrolling:** Scrolls down the feed adaptively, stopping early if target candidates are loaded or if no new candidates load for consecutive scrolls.
  - **Circuit Breakers:** Individual circuit breakers for Facebook Session status, Google/Azure Vision API, SMTP alerting, and group-specific scrapes to prevent repeated failures from locking up the system.
  - **Exponential Backoff:** Calculated sleep cycle backoff with jitter on consecutive cycle failures.
  - **Structured Logging:** Unified component logging with automated credential/password auto-redaction in logged strings and context objects.
  - **Liveness & Readiness Endpoints:** Dedicated `/healthz` and `/readyz` endpoints for cloud platform checks, alongside a detailed authenticated `/api/health` API.

## Scrape funnel

The scraper uses a **match-first funnel** to minimize slow Copy link navigation and vision API usage:

1. **Dedup** — Skip posts already in `posts`, `seen_posts`, or seen earlier in the same cycle (by signature or `fb_post_id`).
2. **Text keyword** — If the post body matches a keyword, capture screenshot/images, Copy link once, save to `posts`, and send an alert.
3. **Cached images** — If every feed image was analyzed before with no keyword hit, record `seen_posts` only (no Copy link, no vision call).
4. **Vision** — Otherwise run Azure Vision on up to `VISION_MAX_IMAGES_PER_POST` images (default `2`). On match, Copy link and alert; on no match, `seen_posts` only.

Unmatched posts are **not** inserted into `posts`; they go to the lightweight `seen_posts` table for dedup.

### Configuration Model

We partition application configuration into three layers:

1. **Environment / Fly Config (Infrastructure & Bootstrap Paths)**
   Keep these in `.env` / Fly `[env]` config because the app needs them before it can read SQLite, or because they are infrastructure/platform settings:
   - `DB_PATH` — Path to SQLite database (e.g., `/data/posts.db`)
   - `CHROME_PROFILE_PATH` — Path to Chrome profile directory
   - `COOKIES_JSON_PATH` — Path to Facebook cookies file
   - `LOGIN_DEBUG_DIR` — Path to store debugging screenshots
   - `HEADLESS` — Set to `1` to run Chrome headlessly

2. **Fly Secrets / Environment Secrets (Sensitive Data - Never Committed)**
   Set these using `fly secrets set` or in your secure local `.env`:
   - `WEB_PASSWORD` — Dashboard auth password
   - `FB_EMAIL` / `FB_PASSWORD` — Facebook email and password credentials
   - `SMTP_PASSWORD` — Password/App Password for SMTP email notifications
   - `AZURE_VISION_API_KEY` / `AZURE_VISION_API_KEY_SECONDARY` — Azure Vision credentials
   - `GOOGLE_APPLICATION_CREDENTIALS` / `GOOGLE_APPLICATION_CREDENTIALS_JSON` / `GOOGLE_VISION_API_KEY` — Google Vision credentials
   - `HONEYBADGER_API_KEY` — Honeybadger API monitoring key

   **Set Fly Secrets Command:**
   ```bash
   fly secrets set \
     WEB_PASSWORD="your-dashboard-password" \
     FB_EMAIL="your-facebook-email" \
     FB_PASSWORD="your-facebook-password" \
     SMTP_PASSWORD="your-smtp-app-password" \
     AZURE_VISION_API_KEY="your-azure-key" \
     HONEYBADGER_API_KEY="your-honeybadger-key"
   ```

3. **SQLite Settings (Dynamic Application Settings)**
   These mutable application settings are stored in SQLite and can be modified directly on the **Settings** tab in the dashboard without redeploying:
   - `smtp_server` / `smtp_port` / `smtp_user` / `alert_recipient` (Note: The `SMTP_PASSWORD` is *never* stored in SQLite. It must be set as an environment variable/Fly secret.)
   - `min_interval_seconds` / `max_interval_seconds`
   - `max_new_posts_per_cycle` / `unmatched_recheck_hours`
   - `vision_on_text_miss` / `vision_max_images_per_post`
   - `google_vision_enabled` / `azure_vision_endpoint` / `azure_vision_api_version`
   - `azure_vision_monthly_limit` / `google_vision_monthly_limit`

> [!NOTE]
> **Deprecated Bootstrap Fallbacks:** The environment variables `TARGET_URL`, `TARGET_URLS`, and `KEYWORDS` are legacy bootstrap-only values. They are only loaded on the first boot if the database is empty to seed the initial groups and keywords tables. Thereafter, all groups and keywords are managed via the dashboard.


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

We maintain a suite of unit and mocked scraper lifecycle tests to verify the scraping logic, API routes, and database operations.

To run all tests locally:

```bash
make test
```

> [!NOTE]
> **GitHub CI/CD:** On every pull request and push to `main`, GitHub Actions runs `ruff check` and the full pytest suite (`.github/workflows/fly.yml`). Deploy to Fly.io runs only after those checks pass on a push to `main`. Scraper lifecycle and integration tests are mocked to prevent browser and credential authorization failures inside headless environments like GitHub Actions runners. Real Facebook browser testing is not performed in CI or local automated test suites.

---

## Facebook Session on Fly

Facebook may show SMS or identity checkpoints from an unfamiliar IP even when 2FA is not enabled on your account. The scraper on Fly cannot complete those checkpoints headlessly. When the dashboard shows a login/session warning, restore the session from your Mac.

### Persistent Fly path settings

Persistent data paths must live on the mounted volume. These are already configured in `fly.toml` under `[env]`, but if you want to override them, you can set them as secrets:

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
PYTHONPATH=. .venv/bin/python -m scraper.login_once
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

### Login debug bundles in SQLite

When auto re-login fails, is blocked by a checkpoint/CAPTCHA, or succeeds, the scraper starts a recovery ladder and captures diagnostics. Mobile login at `m.facebook.com` remains primary, with a desktop login fallback at `www.facebook.com`. Safe overlays (e.g. "Not now", cookie consent banners) are automatically dismissed, but checkpoints/CAPTCHA/identity prompts still require manual login or cookie synchronization.

Failed login attempts automatically create a sanitized `application/zip` bundle stored directly in the SQLite database under the `login_debug_bundles` table.

You can manage these bundles via the authenticated API:

* **List all debug bundles (metadata only):**
  ```bash
  curl -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login/bundles
  ```
* **Get detail of a specific bundle (metadata + manifest JSON):**
  ```bash
  curl -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID
  ```
* **View the manifest of a bundle:**
  ```bash
  curl -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID/manifest
  ```
* **Download the zip file of a bundle:**
  ```bash
  curl -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID/download --output login_bundle.zip
  ```
* **Delete a bundle:**
  ```bash
  curl -X DELETE -b "session_token=YOUR_HASH" https://fb-watcher.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID
  ```

> [!WARNING]
> While these debug bundles are heavily sanitized (removing scripts, passwords, email addresses, cookie values, and access tokens), they may still contain sensitive page text or HTML structure. Avoid sharing these bundles publicly without reviewing their contents.

For backward compatibility, the old flat file-based API endpoints `/api/debug/login` and `/api/debug/login/{filename}` remain fully functional.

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

---

## Health Check and Status Endpoints

The application provides dedicated health check and liveness endpoints for deployment monitoring (e.g. Fly.io, Kubernetes, Docker):
- **`/healthz`** (Liveness): Unauthenticated endpoint returning `{"status": "healthy"}`.
- **`/readyz`** (Readiness): Unauthenticated endpoint verifying connectivity to the SQLite database. Returns `{"status": "ready"}` or HTTP 503 if the database is unreachable.
- **`/api/health`** (Authenticated Status Details): Returns comprehensive system state metadata including:
  - `web_alive`: HTTP server status.
  - `db_reachable`: Database connection status.
  - `scraper_loop_alive`: Scraper thread liveness.
  - `last_successful_cycle_at`: Timestamp of the last full loop cycle completed without errors.
  - `last_successful_group_scrape_at`: Timestamp of the last group scrape completed successfully without errors.
  - `last_successful_group`: Name of the last group that was successfully scraped.
  - `last_match_saved_at`: Timestamp of the last keyword/vision match post saved.
  - `last_alert_sent_at`: Timestamp of the last successfully sent SMTP email dispatch.
  - Failure counters, circuit breaker states, and scraper parse metrics.
