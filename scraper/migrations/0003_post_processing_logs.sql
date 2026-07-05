-- Per-candidate decision log used by the Diagnostics tab.

CREATE TABLE IF NOT EXISTS post_processing_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    scraped_at TEXT NOT NULL,
    group_url TEXT NOT NULL,
    author TEXT,
    post_time TEXT,
    body TEXT,
    image_urls TEXT,
    fb_post_id TEXT,
    signature TEXT,
    matched INTEGER NOT NULL,
    matched_keyword TEXT,
    skip_reason TEXT,
    process_log TEXT,
    vision_run INTEGER NOT NULL DEFAULT 0,
    vision_results TEXT
);
CREATE INDEX IF NOT EXISTS idx_post_proc_logs_run ON post_processing_logs(run_id);
CREATE INDEX IF NOT EXISTS idx_post_proc_logs_scraped ON post_processing_logs(scraped_at DESC);
