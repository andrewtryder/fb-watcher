-- Login debug bundle capture (zipped DOM/screenshot artifacts for failed logins).

CREATE TABLE IF NOT EXISTS login_debug_bundles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    status TEXT NOT NULL DEFAULT 'in_progress',
    trigger TEXT,
    failure_stage TEXT,
    login_classification TEXT,
    session_status_reason TEXT,
    target_group_url TEXT,
    current_url TEXT,
    manifest_json TEXT,
    zip_blob BLOB,
    zip_size_bytes INTEGER,
    zip_sha256 TEXT,
    expires_at TEXT
);
