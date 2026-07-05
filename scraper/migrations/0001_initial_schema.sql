-- Baseline schema: posts, groups, keywords, settings.
--
-- This mirrors the schema that the old hand-rolled init_db() already
-- converged every existing deployment to (base CREATE TABLE plus its ad hoc
-- ALTER TABLE / CREATE INDEX statements). It is written with IF NOT EXISTS
-- guards purely as a safety net; in the normal case it only ever runs once
-- per database, tracked via schema_migrations.

CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    author       TEXT,
    body         TEXT,
    url          TEXT,
    image_urls   TEXT,
    fb_post_id   TEXT,
    fb_post_time TEXT,
    signature    TEXT,
    group_url    TEXT,
    matched_keyword TEXT,
    alert_sent   INTEGER DEFAULT 0,
    screenshot   TEXT,
    link_valid   INTEGER
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_url_group ON posts(url, group_url);
CREATE INDEX IF NOT EXISTS idx_posts_matched_keyword ON posts(matched_keyword);
CREATE INDEX IF NOT EXISTS idx_posts_matched_created ON posts(matched_keyword, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_posts_matched_only_created
    ON posts(created_at DESC) WHERE matched_keyword IS NOT NULL;

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
