# Lessons Learned & Why This Project Is Archived

`fb-watcher` was built and iterated on as a production self-hosted scraper and dashboard on Fly.io. While the architecture matured into a well-tested, resilient Python service, I am **open-sourcing and publicly archiving** this repository for two practical reasons — and sharing the engineering lessons that are still worth reusing elsewhere.

## Why This Project Was Archived

### 1. AI Agents Are More Effective for the Same Purpose

`fb-watcher` tried to solve an inherently messy, semantic problem with deterministic rules and brittle browser plumbing:
- **Fragile DOM extraction:** Keeping post containers, "See more" expansion, author/timestamp parsing, and permalink extraction working across Facebook mobile/desktop layout shifts required layered XPath/CSS fallbacks (`scraper/html_parser.py`, `scraper/permalink_resolver.py`) and constant maintenance.
- **Brittle matching logic:** Keyword lists, exclude terms, required terms, regex-based freecycle classification (`scraper/freecycle.py`), and separate OCR/label calls (`scraper/vision.py`) are rigid approximations of intent. Telling a "giving away a kids bike" post apart from an "ISO a kids bike" post or interpreting a photo without clear captions is still hard with static keyword rules.

Modern **AI Agents** with native browser interaction and multimodal vision/reasoning handle layout changes gracefully, judge post intent and images directly in one pass, and adapt without maintaining dozens of custom selectors and regex tables.

### 2. Challenges Keeping the Automated Bot Logged In

Even with `undetected-chromedriver`, mobile user-agent spoofing, and cookie persistence, keeping a headless scraper logged into Facebook from cloud infrastructure (Fly.io) proved to be an ongoing operational bottleneck:
- Cloud datacenter IPs frequently trigger **SMS, identity checkpoints, or CAPTCHAs** even on accounts without 2FA.
- Headless containers cannot solve interactive risk challenges automatically, meaning sessions periodically broke until a human ran `scraper.login_once` locally on a residential IP and pushed fresh cookies (`scripts/sync_cookies_to_fly.sh`).
- Despite building a multi-step login recovery ladder and SQLite-backed debug zip bundles (`scraper/login_debug.py`) to diagnose why sessions dropped, the fundamental constraint remained: **maintaining long-lived unattended bot sessions on Facebook is fragile and high-friction.**

---

## Engineering Patterns Worth Reusing

Even though the target use case is better served by AI agents today, several patterns in this codebase worked very well in production and are useful references for other small self-hosted systems:

1. **Match-First Scraping Funnel (`scraper/scrape_phases.py`)**
   Expensive operations (Vision API calls, clicking into post menus to extract permalinks) are pushed to the very end of the pipeline. Cheap deduplication and local text checks filter out ~90%+ of noise first, and unmatched posts are recorded in a lightweight `seen_posts` table rather than bloating `posts`.

2. **Rule-Fingerprinted Deduplication (`scraper/matching_rules.py`)**
   Hashing the active matching rules (`matching_rules_fingerprint()`) and storing that hash alongside `seen_posts` and `vision_image_cache` solved a classic scraper annoyance: editing keywords immediately invalidates stale misses without requiring manual cache clears.

3. **Stdlib Single-Container Supervisor + File-Backed State (`supervisor.py`, `scraper/worker_status.py`)**
   Running a web server and a stateful Chrome worker on a single persistent volume (without doubling Fly Machine costs or adding Redis) worked cleanly using a ~190-line stdlib process supervisor and atomic `tempfile` + `os.replace()` JSON status files.

4. **HTML Snapshot Parsing Over Live WebElements (`scraper/html_parser.py`)**
   Extracting `outerHTML` once and parsing with BeautifulSoup eliminated `StaleElementReferenceException` errors that otherwise plagued Selenium loops on dynamic React feeds.

5. **Three-Layer Configuration & Strict Production Guards (`scraper/config.py`, `scraper/settings.py`, `app/auth.py`)**
   Separating immutable boot settings (`BootstrapSettings`), environment-only secrets (`WEB_PASSWORD`, `SESSION_SECRET`, API keys), and UI-editable SQLite `RuntimeSettings` kept secrets out of the database while still allowing live tuning from the dashboard. Enforcing hard startup failures in production when `WEB_PASSWORD` or `SESSION_SECRET` is unset prevented accidental insecure deploys.

6. **Transactional Concurrent SQLite Migrations (`scraper/db_migrations.py`)**
   Using `BEGIN IMMEDIATE` locks plus `PRAGMA table_info` column guards made it safe for both `main.py` and `worker.py` to call `init_db()` simultaneously on container boot.

7. **Sanitized Debug Bundles for Remote Failures (`scraper/login_debug.py`)**
   When a headless browser fails in the cloud, stdout logs are rarely enough. Capturing DOM + screenshots + selector probes, stripping `<script>` tags and credentials/cookies, and saving a downloadable zip bundle directly in SQLite made remote debugging dramatically faster.

8. **Testability Without Live Browsers (`tests/`)**
   Keeping pure parsing/matching/identity logic separate from Selenium driver calls allowed the full `pytest` suite to run deterministically in CI in seconds with `FB_WATCHER_TESTING=1`.
