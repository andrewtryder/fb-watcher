# Security Policy

## Archive Status

**This repository is publicly archived for educational and reference purposes.** It is no longer actively maintained and will not receive security patches, dependency updates, or vulnerability fixes.

If you find a vulnerability, please do not expect an upstream patch. Anyone forking or adapting patterns from this codebase is responsible for maintaining and securing their own fork.

## Security Controls Built Into This Codebase

For learners studying how this application approaches self-hosted web and scraper security, the following controls are implemented:

- **Mandatory Production Secrets (`app/auth.py`):** When `FLY_APP_NAME` or `ENVIRONMENT=production` is set, the application refuses to start unless both `WEB_PASSWORD` and `SESSION_SECRET` are explicitly provided. Ephemeral secrets and default development passwords are only allowed locally.
- **Hardened Session Cookies (`app/auth.py`):** Dashboard sessions are HMAC-signed using `SESSION_SECRET` (`HttpOnly`, `SameSite=Lax`, and `Secure` in production), with a 30-day max age.
- **Double-Submit CSRF Protection (`app/auth.py`):** Mutating API requests (`POST`, `PUT`, `DELETE`) must echo the `csrf_token` cookie value in the `X-CSRF-Token` header.
- **Per-IP Login Rate Limiting (`app/auth.py`):** The `/login` endpoint applies in-memory per-client-IP rate limiting to slow down password brute-forcing.
- **Separation of Secrets from SQLite (`scraper/config.py`, `scraper/settings.py`):** Passwords and API tokens (`FB_PASSWORD`, `SMTP_PASSWORD`, `PUSHOVER_APP_KEY`, `PUSHOVER_USER_KEY`, Vision keys, `HONEYBADGER_API_KEY`, `SESSION_SECRET`, `WEB_PASSWORD`) are read from environment variables / Fly secrets and are never persisted into the SQLite `settings` table.
- **Automated Log & Debug Bundle Sanitization (`scraper/logging.py`, `scraper/login_debug.py`):** Logging helpers redact cookie headers (`c_user`, `xs`, `fr`, `datr`, `sb`, `session_token`), bearer tokens, secret keys, and configured credentials. Login debug zip bundles strip `<script>` tags, tokens, emails, and cookie values before saving to SQLite.

## Guidance for Forks

If you fork this repository for active use:

1. **Enable Dependabot:** [`.github/dependabot.yml`](.github/dependabot.yml) is included and ready to manage `uv`, `docker`, and `github-actions` updates on unarchived forks.
2. **Rotate All Credentials:** Generate a fresh `SESSION_SECRET` (`python -c "import secrets; print(secrets.token_hex(32))"`) and use dedicated credentials for dashboard login, SMTP/Pushover, Vision APIs, and error monitoring.
3. **Never Commit Runtime State:** Keep `.env`, `cookies.json`, `chrome-profile/`, `*.db`, and debug dumps out of version control (already listed in [`.gitignore`](.gitignore)).
4. **Review Debug Bundles Before Sharing:** Even with sanitization in `scraper/login_debug.py`, captured HTML snapshots can still contain visible page text or user-generated group content.
