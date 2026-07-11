-- Match-rule-aware cache and decision diagnostics.

ALTER TABLE seen_posts ADD COLUMN rules_fingerprint TEXT;
ALTER TABLE vision_image_cache ADD COLUMN rules_fingerprint TEXT;
ALTER TABLE post_processing_logs ADD COLUMN rules_fingerprint TEXT;
ALTER TABLE post_processing_logs ADD COLUMN keywords TEXT;
ALTER TABLE post_processing_logs ADD COLUMN structured_fields TEXT;

CREATE INDEX IF NOT EXISTS idx_seen_posts_rules
    ON seen_posts(group_url, rules_fingerprint, seen_at);
CREATE INDEX IF NOT EXISTS idx_vision_cache_rules
    ON vision_image_cache(image_url_hash, rules_fingerprint);
CREATE INDEX IF NOT EXISTS idx_post_proc_logs_post_id
    ON post_processing_logs(fb_post_id);
CREATE INDEX IF NOT EXISTS idx_post_proc_logs_keyword
    ON post_processing_logs(matched_keyword);
