# Architecture Overview

This document explains how `fb-watcher` is structured, how the single-container process split works, how posts flow through the match-first scrape funnel, and how operational resilience and database migrations are implemented.

## High-Level System Architecture

In production (Fly.io), `entrypoint.sh` raises the open-file limit (`ulimit -n 65535`) and execs `supervisor.py`, a dependency-free stdlib supervisor that runs the web server (`main.py`) and the scraper loop (`worker.py`) as two separate OS processes sharing a single persistent volume (`/data`). Keeping both processes in one container avoids Fly's native multi-Machine process groups, since a Fly volume can only attach to one Machine at a time.

```mermaid
flowchart TD
    Entry["entrypoint.sh (ulimit + exec)"] --> Sup["supervisor.py (stdlib supervisor)"]
    Sup --> Web["main.py (FastAPI + Uvicorn)"]
    Sup --> Worker["worker.py (scraper.jobs.main_loop)"]

    Web <--> DB[("SQLite DB (/data/posts.db)")]
    Worker <--> DB
    Worker <--> Status["File-backed state JSON + logs (worker_status.py)"]
    Status --> Web

    Worker --> Chrome["undetected-chromedriver + Chrome"]
    Chrome <--> Profile["Chrome profile + cookies.json"]
    Chrome --> FB["m.facebook.com / www.facebook.com"]

    Worker --> Vision["Azure Vision / Google Cloud Vision"]
    Worker --> Alerts["Pushover API / SMTP Email"]
    Web --> HB["Honeybadger Error Reporting"]
    Worker --> HB
```

For local development, `RUN_WORKER_IN_WEB_PROCESS` defaults to `true`, so running `python main.py` launches the FastAPI app along with an in-process background thread (`scraper.runner.ScraperRunner`). Setting `RUN_WORKER_IN_WEB_PROCESS=false` disables that thread so `worker.py` can run independently under `supervisor.py`.

## Repository Module Map

| Path | Responsibility |
| --- | --- |
| `main.py`, `app/main.py` | FastAPI application setup, lifespan (`init_db()` + optional `ScraperRunner`), static mount, global exception handler |
| `app/auth.py` | Password login, HMAC session cookies, double-submit `X-CSRF-Token` validation, per-IP login rate limiting |
| `app/health.py`, `app/routers/health.py` | Unauthenticated `/healthz` and `/readyz` probes plus authenticated `/api/health` and `/api/status` diagnostics |
| `app/routers/` | Modular API routers (`pages.py`, `groups.py`, `keywords.py`, `posts.py`, `settings.py`, `debug.py`, `health.py`) |
| `app/services/` | Dashboard metrics aggregation (`metrics.py`) and notification test helpers (`notification_test.py`) |
| `supervisor.py` | Stdlib-only process supervisor for `main.py` and `worker.py`, signal forwarding, restart backoff, `supervisor_status.json` |
| `worker.py` | Standalone worker entrypoint handling `SIGTERM`/`SIGINT` and driving `scraper.jobs.main_loop()` |
| `scraper/config.py`, `scraper/settings.py` | Three-layer configuration: `BootstrapSettings` (env at boot), environment secrets, and SQLite-backed `RuntimeSettings` |
| `scraper/jobs.py` | Main scrape scheduling loop (`main_loop()`), cycle backoff with jitter, group iteration, and `scrape_once()` orchestration |
| `scraper/scrape_phases.py` | Modular funnel stages (`build_scrape_context`, `repair_session_if_needed`, `scroll_and_prepare_feed`, `load_funnel_state`, `run_match_funnel`, `finalize_scrape`) |
| `scraper/scrape_types.py` | Typed dataclasses (`ScrapedCandidate`, `TextMatchResult`, `ScrapedMatch`) passed between funnel stages |
| `scraper/html_parser.py`, `scraper/facebook_parser.py` | Local outerHTML snapshot parsing (`_extract_post_from_html_snapshot`), body validation, and keyword filter checks |
| `scraper/matching_rules.py`, `scraper/freecycle.py` | Deterministic `matching_rules_fingerprint()` hashing and regex-based freecycle/buy-nothing classification (`classify_freecycle_post`) |
| `scraper/vision.py` | Azure Vision and Google Cloud Vision OCR/label/object analysis on candidate post images |
| `scraper/permalink_resolver.py` | Copy-link hook injection, fallback card menu click, permalink navigation, and `inspect_post_link_validity()` redirect verification |
| `scraper/browser.py`, `scraper/fb_config.py` | `undetected-chromedriver` setup, cookie injection, stale lock cleanup, `reap_zombie_children()`, login page classification |
| `scraper/login_debug.py` | Captures and sanitizes failed login DOM/screenshot/probe data into SQLite-stored zip bundles (`login_debug_bundles`) |
| `scraper/db*.py`, `scraper/migrations/` | SQLite connection helper, transactional migration runner (`db_migrations.py`), dedup queries, post storage, stats, vision cache |
| `scraper/notifications.py`, `scraper/pushover.py` | Dispatching alerts via Pushover or SMTP email with permalink fallback to watched group URL |
| `scraper/resilience.py`, `scraper/resources.py` | `CircuitBreaker` state machine, file-descriptor monitoring (`get_open_fd_count()`), and Honeybadger rate-limited alerts |
| `scraper/worker_status.py` | Atomic JSON + rotating log tail files (`worker_activity.log`) sharing state between `worker.py` and `main.py` |
| `scraper/login_once.py`, `scraper/export_cookies.py`, `scripts/sync_cookies_to_fly.sh` | Local interactive login, cookie export to `cookies.json`, and Fly volume sync workflow |
| `static/`, `templates/` | Dark-mode Stitch dashboard UI (`index.html`, `login.html`, modular vanilla JS in `static/js/`) |
| `tests/` | Unit and mocked lifecycle tests (`FB_WATCHER_TESTING=1`) runnable without Chrome or Facebook credentials |

## Match-First Scrape Funnel

To minimize expensive browser navigation ("Copy link" / clicking into posts) and external Vision API calls, `run_match_funnel()` in `scraper/scrape_phases.py` evaluates feed cards in order through a filtering funnel:

```mermaid
flowchart LR
    Card["Feed Card Container"] --> Extract["extract_candidate() (HTML snapshot)"]
    Extract --> Dedup{"In posts, seen_posts, or cycle dedup?"}
    Dedup -- "Yes (same rules_fingerprint)" --> Skip["Skip candidate"]
    Dedup -- "No" --> TextCheck["evaluate_text_match() + classify_freecycle_post()"]
    TextCheck -- "Keyword match" --> Permalink["resolve_candidate_permalink() + save_posts() + alert"]
    TextCheck -- "No text match" --> VisionCache{"Images cached as miss for fingerprint?"}
    VisionCache -- "Yes" --> SeenOnly["record_seen_post() (no Vision call)"]
    VisionCache -- "No" --> VisionAPI["analyze_post_images_with_vision()"]
    VisionAPI -- "Match" --> Permalink
    VisionAPI -- "No match" --> SeenOnly
```

Key design details in this pipeline:
- **Snapshot parsing prevents stale DOM errors:** `extract_candidate()` grabs `outerHTML` once and parses author, timestamp, body text, and image URLs locally via BeautifulSoup in `scraper/html_parser.py`, avoiding `StaleElementReferenceException` during dynamic Facebook feed updates.
- **Rule-fingerprinted deduplication:** `matching_rules_fingerprint()` (`scraper/matching_rules.py`) hashes sorted include, exclude, required keywords, and `vision_on_text_miss`. Storing that fingerprint on `seen_posts` and `vision_image_cache` means changing rules immediately invalidates old non-matches without wiping history.
- **Decoupled scan depth vs alert cap:** `scan_target_candidates` (default `25`) bounds how deeply the feed is scrolled, while `max_matches_per_cycle` (default `5`) limits saved/notified matches per group scrape.
- **Best-effort permalinks:** If `resolve_candidate_permalink()` cannot confirm a valid post URL, the match is still saved with `url = NULL` and notifications fall back to the watched group URL so alerts are not dropped.

## Database & Migrations

`scraper/db_migrations.py` implements a transactional SQLite migration runner (`run_migrations()`) executed by `init_db()` on startup in both `main.py` and `worker.py`:
- Uses `BEGIN IMMEDIATE` transactions so concurrent web and worker startups wait on SQLite's lock manager instead of racing.
- Tracks applied versions in `schema_migrations`.
- Guards `ALTER TABLE ... ADD COLUMN` statements with `PRAGMA table_info` checks for idempotency on legacy schemas.

Migration history under `scraper/migrations/`:
- `0001_initial_schema.sql` — core `groups`, `keywords`, `posts`, and `settings` tables
- `0002_vision_and_seen_posts.sql` — `seen_posts` and `vision_image_cache`
- `0003_post_processing_logs.sql` — per-post decision audit trail (`post_processing_logs`)
- `0004_login_debug_bundles.sql` — `login_debug_bundles` table for failed login diagnostics
- `0005_posts_screenshot_path.sql` — screenshot path tracking on matched posts
- `0006_login_debug_bundles_zip_path.sql` — external zip path support for debug bundles
- `0007_matching_rules_fingerprint.sql` — `rules_fingerprint`, `keywords`, and `structured_fields` columns for rule invalidation and diagnostics
- `0008_post_link_diagnostics.sql` — permalink validity and resolution diagnostics on `posts`

## Operational Resilience & Observability

- **Circuit Breakers (`scraper/resilience.py`):** Independent `CircuitBreaker` instances (`CLOSED` / `OPEN` / `HALF_OPEN` with exponential backoff and jitter) isolate failures across Facebook sessions, Vision APIs, SMTP alerting, and individual groups.
- **Process & FD Hygiene (`scraper/browser.py`, `scraper/resources.py`):** Tracks open file descriptors (`/proc/self/fd`, `/dev/fd`, `psutil`), recycles Chrome drivers proactively (`should_recycle_browser()`), cleans up stale profile lockfiles, and reaps orphaned `chromedriver` zombie child processes (`reap_zombie_children()`).
- **Cross-Process Telemetry (`scraper/worker_status.py`):** Because `health_state` and `runtime_state` are in-memory singletons, the worker writes atomic JSON snapshots and a trimmed `worker_activity.log` onto the shared data volume so the web dashboard can display live worker heartbeats, stale detection, and log tails without Redis or a message broker.
- **Login Recovery & Debug Bundles (`scraper/login_debug.py`):** When automated login hits a checkpoint or fails, `record_login_debug_stage()` and `finalize_login_debug_bundle()` store a sanitized zip (redacting scripts, tokens, emails, and cookie values) in SQLite for inspection via `/api/debug/login/bundles`.
