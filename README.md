# Facebook Watcher Control Center

[![Status: Archived](https://img.shields.io/badge/Status-Archived-lightgrey.svg)](docs/LESSONS_LEARNED.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.14+](https://img.shields.io/badge/Python-3.14%2B-blue.svg)](pyproject.toml)
[![CI](https://github.com/andrewtryder/fb-watcher/actions/workflows/fly.yml/badge.svg)](https://github.com/andrewtryder/fb-watcher/actions/workflows/fly.yml)

> [!IMPORTANT]
> **Public Archive Notice:** This repository has been open-sourced and **publicly archived** as an educational reference and is no longer actively maintained.
>
> I am archiving `fb-watcher` for two primary reasons:
> 1. **AI Agents are now more effective for this purpose** — modern AI agents with native browser and multimodal reasoning handle changing social feeds, post intent, and image understanding far better than brittle DOM selectors and static keyword rules.
> 2. **Challenges keeping the bot logged in** — maintaining an unattended headless Chrome session on Facebook from cloud IPs meant frequent risk checkpoints, SMS/identity prompts, and manual cookie resyncing.
>
> Read [Architecture Overview](docs/ARCHITECTURE.md) and [Lessons Learned](docs/LESSONS_LEARNED.md) for a walkthrough of the design and takeaways.

A self-hosted, automated Facebook group scraper and keyword-matching control center built with FastAPI, Selenium (`undetected-chromedriver`), SQLite, and Vision OCR/labeling. It monitors configured Facebook groups and sends instant alerts via Pushover or SMTP email when matching posts are discovered.

## What You Can Learn From This Repo (Reading Guide)

| Engineering Topic | Where to Look |
| --- | --- |
| Match-first scraping funnel & rule-fingerprinted deduplication | [`scraper/scrape_phases.py`](scraper/scrape_phases.py), [`scraper/matching_rules.py`](scraper/matching_rules.py) |
| Stdlib single-container process supervisor & file-backed telemetry | [`supervisor.py`](supervisor.py), [`worker.py`](worker.py), [`scraper/worker_status.py`](scraper/worker_status.py) |
| Transactional, concurrency-safe SQLite migrations | [`scraper/db_migrations.py`](scraper/db_migrations.py), [`scraper/migrations/`](scraper/migrations) |
| Production auth guards, HMAC cookies & double-submit CSRF | [`app/auth.py`](app/auth.py) |
| Three-layer Pydantic configuration (`BootstrapSettings` / Secrets / SQLite) | [`scraper/config.py`](scraper/config.py), [`scraper/settings.py`](scraper/settings.py) |
| Circuit breakers, FD monitoring & zombie ChromeDriver reaping | [`scraper/resilience.py`](scraper/resilience.py), [`scraper/resources.py`](scraper/resources.py), [`scraper/browser.py`](scraper/browser.py) |
| Sanitized SQLite debug zip bundles & automated secret redaction | [`scraper/login_debug.py`](scraper/login_debug.py), [`scraper/logging.py`](scraper/logging.py) |
| Deterministic unit & mocked lifecycle tests without a live browser | [`tests/`](tests) |

## Features

- **Multi-Group Scraping & Group-Specific Rules:** Watch multiple Facebook groups from the Control Center with include, exclude, and required keyword filters plus freecycle/buy-nothing intent classification (`scraper/freecycle.py`).
- **Pushover & Email Alerts:** Instant notifications via Pushover (with native `url`/`url_title` deep-links to verified post permalinks or watched group fallback) or SMTP email.
- **Vision OCR & Object Matching Fallback:** Optional Azure Vision and Google Cloud Vision analysis on post images when text keywords miss, with monthly usage caps and rule-fingerprinted image caching.
- **Stitch Design Interface:** A dark-mode dashboard featuring a live match feed, diagnostics console, activity charts, and runtime settings configuration.
- **Single-Container Process Split:** Dependency-free process supervisor (`supervisor.py`) running the FastAPI dashboard and scraper worker side by side on a single Fly.io volume.
- **Disk Space & Process Management:** Automatic cleanup of Chrome temporary files, stale profile locks, orphaned `chromedriver` zombie processes, and old unmatched database records.
- **Resilience and Observability:**
  - **Multi-Strategy Post Container Detection:** Uses primary XPath selectors and fallback CSS selectors with parent-climbing logic to extract target post containers.
  - **See More Expansion:** Automatically scrolls and expands hidden "See more"/"Show more" text blocks inside post containers before text matching occurs.
  - **HTML Snapshot Parsing:** Extracts post text, timestamps, author metadata, and image links directly from local `outerHTML` snapshots to avoid `StaleElementReferenceException`.
  - **Element-Scoped Copy Link Fallback:** Fallback menu clicking (Copy link actions) is scoped to the specific post card element and verified against redirects (`scraper/permalink_resolver.py`).
  - **Adaptive Feed Scrolling:** Scrolls down the feed adaptively, stopping early if target candidates are loaded or if no new candidates load for consecutive scrolls.
  - **Circuit Breakers & Exponential Backoff:** Individual circuit breakers for Facebook session status, Vision APIs, SMTP alerting, and per-group scrapes, plus jittered cycle backoff on failures.
  - **Structured Logging & Error Monitoring:** Unified component logging with automated credential/cookie redaction (`scraper/logging.py`) and optional Honeybadger exception reporting.
  - **Liveness & Readiness Endpoints:** Dedicated `/healthz` and `/readyz` endpoints for cloud platform checks, alongside an authenticated `/api/health` diagnostics API.

## Scrape funnel

The scraper uses a **match-first funnel** to minimize slow Copy link navigation and vision API usage:

1. **Dedup** — Skip posts already in `posts`, `seen_posts`, or seen earlier in the same cycle (by signature or `fb_post_id`). Unmatched `seen_posts` rows are keyed by the active matching-rules fingerprint, so changing include/exclude/required keywords immediately re-evaluates old misses.
2. **Text keyword** — If the post body matches a keyword, capture screenshot/images, try to resolve a permalink, save to `posts`, and send an alert. A match is still saved and alerted if permalink extraction fails; the post URL stays null and notifications fall back to the watched group URL.
3. **Cached images** — If every feed image was analyzed before with no keyword hit under the same matching-rules fingerprint, record `seen_posts` only (no Copy link, no vision call).
4. **Vision** — Otherwise run Azure Vision on up to `VISION_MAX_IMAGES_PER_POST` images (default `2`). On match, Copy link and alert; on no match, `seen_posts` only.

Unmatched posts are **not** inserted into `posts`; they go to the lightweight `seen_posts` table for dedup.

Production defaults keep a deeper feed scan while limiting alert volume: `scan_target_candidates=25`, `max_matches_per_cycle=5`, and `unmatched_recheck_hours=48`. `max_new_posts_per_cycle=25` remains as a deprecated fallback for older runtime settings, but active scraping uses `scan_target_candidates` for feed depth and `max_matches_per_cycle` only for how many matches may be saved and notified during one group scrape.

Internally, `run_match_funnel()` (`scraper/scrape_phases.py`) delegates each stage to a small, independently testable function rather than inlining everything: `extract_candidate()` (identity/expand/refresh/extract into a typed `ScrapedCandidate`), `check_duplicate_signature()` / `is_duplicate_fb_post_id()` (dedup), and `evaluate_text_match()` (keyword + freecycle classification into a `TextMatchResult`). Matches are collected as typed `ScrapedMatch` records (`scraper/scrape_types.py`) rather than positional tuples, and `save_posts()` (`scraper/jobs.py`) consumes them directly by field name.

### Configuration Model

We partition application configuration into three layers. The first is modeled by `BootstrapSettings` (`scraper/config.py`) and the third by `RuntimeSettings` (`scraper/settings.py`) — both plain Pydantic models, loaded explicitly via `get_settings()` / `RuntimeSettings.load_from_db(conn)` rather than scattered module-level globals.

1. **Environment / Fly Config (Infrastructure & Bootstrap Paths) — `BootstrapSettings`**
   Read once from the environment (and local `.env`) at process startup into a `BootstrapSettings` singleton (`scraper.config.get_settings()`). Keep these in `.env` / Fly `[env]` config because the app needs them before it can read SQLite, or because they are infrastructure/platform settings:
   - `DB_PATH` — Path to SQLite database (e.g., `/data/posts.db`)
   - `CHROME_PROFILE_PATH` — Path to Chrome profile directory
   - `COOKIES_JSON_PATH` — Path to Facebook cookies file
   - `LOGIN_DEBUG_DIR` — Path to store debugging screenshots
   - `HEADLESS` — Set to `1` to run Chrome headlessly
   - `RUN_WORKER_IN_WEB_PROCESS` — Default `1`/`true`. Set to `0`/`false` when the scraper loop runs as its own OS process (`worker.py`) instead of an in-web-process thread — see "Process split" below.

2. **Fly Secrets / Environment Secrets (Sensitive Data - Never Committed)**
   Set these using `fly secrets set` or in your secure local `.env`:
   - `WEB_PASSWORD` — Dashboard auth password. **Required in production** (no insecure default is allowed once `FLY_APP_NAME`/`ENVIRONMENT=production` is set — the app refuses to start without it).
   - `SESSION_SECRET` — Key used to sign the session cookie (independent of `WEB_PASSWORD`). Also **required in production**; generate with `python -c "import secrets; print(secrets.token_hex(32))"`.
   - `FB_EMAIL` / `FB_PASSWORD` — Facebook email and password credentials
   - `SMTP_PASSWORD` — Password/App Password for SMTP email notifications
   - `AZURE_VISION_API_KEY` / `AZURE_VISION_API_KEY_SECONDARY` — Azure Vision credentials
   - `GOOGLE_APPLICATION_CREDENTIALS` / `GOOGLE_APPLICATION_CREDENTIALS_JSON` / `GOOGLE_VISION_API_KEY` — Google Vision credentials
   - `HONEYBADGER_API_KEY` — Honeybadger API monitoring key

   **Set Fly Secrets Command:**
   ```bash
   fly secrets set \
     WEB_PASSWORD="your-dashboard-password" \
     SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')" \
     FB_EMAIL="your-facebook-email" \
     FB_PASSWORD="your-facebook-password" \
     SMTP_PASSWORD="your-smtp-app-password" \
     AZURE_VISION_API_KEY="your-azure-key" \
     HONEYBADGER_API_KEY="your-honeybadger-key"
   ```

   The dashboard's `/login` endpoint is also rate-limited per client IP (in-memory; resets on restart) to slow down brute-force password guessing, and the session cookie is marked `secure` automatically in production.

   All mutating API requests (POST/PUT/DELETE) additionally require a CSRF token: on login the server sets a non-httponly `csrf_token` cookie, and the frontend echoes it back as an `X-CSRF-Token` header (double-submit pattern). Requests missing or mismatching this header are rejected with 403, on top of the `SameSite=Lax` cookie protection.

3. **SQLite Settings (Dynamic Application Settings) — `RuntimeSettings`**
   Loaded fresh on every scrape cycle / request via `RuntimeSettings.load_from_db(conn)` (`scraper/settings.py`). Resolution order per field is: value in the `settings` DB table → matching environment variable (read live) → current `BootstrapSettings` value → hardcoded default. These mutable application settings are stored in SQLite and can be modified directly on the **Settings** tab in the dashboard without redeploying:
   - `smtp_server` / `smtp_port` / `smtp_user` / `alert_recipient` (Note: The `SMTP_PASSWORD` is *never* stored in SQLite. It must be set as an environment variable/Fly secret.)
   - `min_interval_seconds` / `max_interval_seconds`
   - `max_new_posts_per_cycle` (deprecated backward-compatible fallback; keep at `25`)
   - `scan_target_candidates` (`25` by default; controls feed depth)
   - `max_matches_per_cycle` (`5` by default; controls saved/notified matches per group cycle)
   - `unmatched_recheck_hours` (`48` by default; `0` disables unmatched TTL suppression for diagnostics)
   - `vision_on_text_miss` / `vision_max_images_per_post`
   - `google_vision_enabled` / `azure_vision_endpoint` / `azure_vision_api_version`
   - `azure_vision_monthly_limit` / `google_vision_monthly_limit`

> [!NOTE]
> **Deprecated Bootstrap Fallbacks:** The environment variables `TARGET_URL`, `TARGET_URLS`, and `KEYWORDS` are legacy bootstrap-only values. They are only loaded on the first boot if the database is empty to seed the initial groups and keywords tables. Thereafter, all groups and keywords are managed via the dashboard.

### Database Schema Migrations

Schema changes (new tables/columns/indexes) live as versioned `.sql` files under `scraper/migrations/`, named `NNNN_description.sql`. `init_db()` applies any not-yet-applied migrations (tracked in a `schema_migrations` table) on every startup, via `scraper/db_migrations.py`.

Recent matching diagnostics add `rules_fingerprint` to `seen_posts` and `vision_image_cache`, plus `rules_fingerprint`, `keywords`, and `structured_fields` to `post_processing_logs`, so cached misses and unmatched deduplication are invalidated when matching rules change.

To add a schema change: drop a new `000N_description.sql` file into `scraper/migrations/` with the relevant `CREATE TABLE`/`CREATE INDEX`/etc. statements (prefer `IF NOT EXISTS` where practical) — it will be picked up and applied automatically on the next process start. One-time *data* fixups for older rows (as opposed to schema changes) still live inline in `init_db()` in `scraper/db.py`.

---

## Runtime Tuning & Operational Notes

Code defaults only apply when a setting is absent from SQLite. Steady-state production deployments use the following persisted runtime defaults:

```text
scan_target_candidates = 25
max_matches_per_cycle = 5
unmatched_recheck_hours = 48
max_new_posts_per_cycle = 25
```

Preferred path: open the dashboard **Settings** tab, adjust values, and save (or post through `/api/settings` as an authenticated operator). Environment variables override code defaults only when no SQLite value exists.

If the UI/API is unavailable, operators can update SQLite directly:

```sql
INSERT OR REPLACE INTO settings (key, value)
VALUES ('scan_target_candidates', '25');

INSERT OR REPLACE INTO settings (key, value)
VALUES ('max_matches_per_cycle', '5');

INSERT OR REPLACE INTO settings (key, value)
VALUES ('unmatched_recheck_hours', '48');

INSERT OR REPLACE INTO settings (key, value)
VALUES ('max_new_posts_per_cycle', '25');
```

To inspect any pending keyword-match alert backlog directly in SQLite:

```sql
SELECT COUNT(*)
FROM posts
WHERE matched_keyword IS NOT NULL
  AND alert_sent = 0;
```

Pushover keyword-match notifications include the post link in both Pushover's native `url`/`url_title` fields and the message text. When a trustworthy post permalink is available, `url` is that exact Facebook post permalink and `url_title` is `View Facebook Post`. If permalink extraction fails, the notification still sends: `url` falls back to the watched group URL, `url_title` is `Open Facebook Group`, and the message states that the exact post link was unavailable.

Optional repair for historical matches that stored a reliable `fb_post_id` but a `NULL` `posts.url` (does not resend alerts). Dry-run opens the existing database read-only and never calls `init_db()` / migrations. `--apply` requires an already-initialized database file:

```bash
uv run python -m scraper.backfill_post_urls
uv run python -m scraper.backfill_post_urls --apply
```

---

## Getting Started (Local Development)

### 1. Requirements

- Python 3.14+
- Google Chrome (installed on the host system)
- [uv](https://github.com/astral-sh/uv) (recommended) or virtualenv/pip

### 2. Installation & Setup

Install dependencies against the reproducible lockfile:

```bash
make install
# or directly: uv sync --frozen --extra dev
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

Configure your environment variables by copying `.env.example` to `.env`:

```env
WEB_PASSWORD=watcher123
DB_PATH=data/posts.db
MIN_INTERVAL_SECONDS=60
MAX_INTERVAL_SECONDS=240
HEADLESS=1
```

### 4. Run the Application

Start the web application and background scraper locally:

```bash
make run
```

Access the panel at `http://localhost:8000`.

---

## Local Testing and Code Quality

We maintain a suite of unit and mocked scraper lifecycle tests to verify the scraping logic, API routes, database operations, and operational reliability.

```bash
make test    # Run pytest suite
make lint    # Run ruff check and ruff format verification
make format  # Automatically format code and apply fixable lints
```

> [!NOTE]
> **GitHub CI/CD:** On every pull request and push to `main`, GitHub Actions (`.github/workflows/fly.yml`) installs from the reproducible lockfile via `uv sync --frozen --extra dev`, executes `ruff check .` and `ruff format --check .`, and runs the test suite. The Fly.io deploy job is disabled (`if: false`) for the public archive so pushes only run linting, formatting, and tests. Scraper lifecycle and integration tests are mocked to prevent browser and credential authorization failures inside headless environments like GitHub Actions runners. Real Facebook browser testing is not performed in CI or local automated test suites.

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
  curl -b "session_token=YOUR_HASH" https://<your-app>.fly.dev/api/debug/login/bundles
  ```
* **Get detail of a specific bundle (metadata + manifest JSON):**
  ```bash
  curl -b "session_token=YOUR_HASH" https://<your-app>.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID
  ```
* **View the manifest of a bundle:**
  ```bash
  curl -b "session_token=YOUR_HASH" https://<your-app>.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID/manifest
  ```
* **Download the zip file of a bundle:**
  ```bash
  curl -b "session_token=YOUR_HASH" https://<your-app>.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID/download --output login_bundle.zip
  ```
* **Delete a bundle:**
  ```bash
  curl -X DELETE -b "session_token=YOUR_HASH" https://<your-app>.fly.dev/api/debug/login/bundles/YOUR_ATTEMPT_ID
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

## Process split (web + worker)

In production (Fly), the web dashboard and the scraper loop run as two separate, supervised OS processes inside the same container/Machine, instead of the scraper running as a background thread of the web process:

- **`main.py`** — the FastAPI/uvicorn web process (dashboard + API).
- **`worker.py`** — a standalone entrypoint that runs `scraper.jobs.main_loop()` directly, with `SIGTERM`/`SIGINT` triggering the same cooperative, cycle-boundary-aware shutdown the in-thread runner has always used.
- **`supervisor.py`** — a small, dependency-free process supervisor (stdlib only) that `entrypoint.sh` execs. It starts both processes, forwards shutdown signals to both, and restarts either process in place if it exits (the scrape loop already has its own internal per-cycle error handling/backoff, so a worker *process* exit indicates something more fundamental, e.g. an uncaught startup error or an OOM kill). Restarting the web process in place avoids rebooting the whole Machine and interrupting an in-flight scrape when only the dashboard crashes.

This is a deliberate alternative to Fly's native "process groups" feature: process groups provision a *separate Machine* per group, which would double compute billing and doesn't work here anyway, since the Fly volume holding the SQLite DB and Chrome profile can only be attached to one Machine at a time. Two OS processes supervised from one entrypoint keeps everything on the single Machine/volume this app already uses, at no extra infrastructure cost.

The `RUN_WORKER_IN_WEB_PROCESS` bootstrap setting (default `true`) controls which mode `main.py` runs in:
- **`true`** (local dev default) — `python main.py` alone starts the web server *and* the scraper loop as a background thread (`scraper.runner.ScraperRunner`), exactly like before this split existed. Nothing changes for local development.
- **`false`** (set in `fly.toml`'s `[env]`) — the web process only serves the dashboard/API; `worker.py` is expected to be running the scrape loop as its own process. Leaving this `true` while also running `worker.py` would run the scrape loop twice.

**Cross-process state:** `scraper.state.health_state` and `scraper.runtime_state.runtime_state` are in-memory, per-process singletons (used by `/api/health`, `/api/status`, and the dashboard's live log tail/session banner). Splitting into two processes means the web process's own copies are never mutated directly anymore. Rather than adding new infrastructure to bridge that gap, the worker process publishes small, best-effort JSON/log files onto the same data volume the SQLite DB already lives on (`scraper/worker_status.py`); the web process reads from those files, falling back to its own in-memory state if nothing has been published yet (e.g. right at boot, or when running as a single process). Both `health_state` and `runtime_state` write through to these files on every update, so this works transparently whether the app is split into two processes, run as one (local dev), or under test.

**Migration safety:** both processes call `init_db()` (and therefore `run_migrations()`) independently at startup. Since all migrations are idempotent `CREATE ... IF NOT EXISTS` DDL, the only real risk is both processes racing to record the same migration as applied; `run_migrations()` treats the resulting `schema_migrations` primary-key conflict as a benign "already applied by the other process" case rather than a hard failure.

---

## Health Check and Status Endpoints

The application provides dedicated health check and liveness endpoints for deployment monitoring (e.g. Fly.io, Kubernetes, Docker):
- **`/healthz`** (Liveness): Unauthenticated endpoint verifying web dashboard event loop responsiveness (`{"status": "healthy"}`). Wired to Fly's `[[http_service.checks]]`.
- **`/readyz`** (Readiness): Unauthenticated endpoint verifying connectivity to the SQLite database. Returns `{"status": "ready"}` or HTTP 503 if the database is unreachable.
- **`/api/health`** (Authenticated Observability API): Returns comprehensive system state metadata including:
  - `overall_status`: Top-level system health (`healthy`, `degraded`, `unhealthy`).
  - `web_alive`: HTTP server status.
  - `db_reachable`: Database connection status.
  - `scraper_loop_alive`: Scraper worker liveness (automatically flips to `false` when heartbeats are stale or worker PID exits).
  - `worker_status`: Current lifecycle phase (`running`, `scraping`, `sleeping`, `shutting_down`, `stopped`, `stale`, `crashed`).
  - `worker_pid` / `is_stale` / `heartbeat_age_seconds`: Real-time process liveness and heartbeat telemetry.
  - `components`: Differentiated status for `web`, `database`, `worker`, `scraper`, and `supervisor`.
  - `trends`: Long-term operational diagnostics:
    - `browser_starts_total` / `browser_restarts_total` / `browser_clean_exits_total`
    - `cycles_completed_total` / `cycles_failed_total`
    - `peak_open_fds`
    - `process_restarts_total` (tracked by supervisor)
  - Failure counters, circuit breaker states, and scraper parse metrics.

---

## Disclaimer

This codebase is published strictly for educational and archival purposes. Automated scraping or browser automation may violate Facebook's Terms of Service and can result in account checkpoints, rate limiting, or suspension.

## License

Released under the [MIT License](LICENSE). See [SECURITY.md](SECURITY.md) for archive security notes.
