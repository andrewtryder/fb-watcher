-- Vision cache/usage tracking and the seen_posts dedupe table.

CREATE TABLE IF NOT EXISTS vision_image_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processed_at TEXT NOT NULL,
    image_url_hash TEXT NOT NULL,
    image_url TEXT,
    cache_hit INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_vision_events_processed_at ON vision_image_events(processed_at);
CREATE INDEX IF NOT EXISTS idx_vision_events_url_hash ON vision_image_events(image_url_hash);

CREATE TABLE IF NOT EXISTS vision_image_cache (
    image_url_hash TEXT PRIMARY KEY,
    image_url TEXT,
    matched_keyword TEXT,
    match_rationale TEXT,
    image_b64 TEXT,
    processed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS seen_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signature TEXT NOT NULL,
    fb_post_id TEXT,
    group_url TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    UNIQUE(signature, group_url)
);
CREATE INDEX IF NOT EXISTS idx_seen_posts_fb_post_id ON seen_posts(fb_post_id, group_url);
CREATE INDEX IF NOT EXISTS idx_seen_posts_group_seen ON seen_posts(group_url, seen_at);
