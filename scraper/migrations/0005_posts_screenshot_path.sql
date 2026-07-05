-- Screenshots move from the inline `screenshot` base64 TEXT column to a
-- file on disk under <data dir>/screenshots/, referenced by this new
-- column. `screenshot` is kept (nullable, unused for new rows) so existing
-- rows written before this migration keep working via a read-time fallback.
ALTER TABLE posts ADD COLUMN screenshot_path TEXT;
