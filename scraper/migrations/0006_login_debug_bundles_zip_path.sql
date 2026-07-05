-- Login debug bundle zips move from the inline `zip_blob` BLOB column to a
-- file on disk under <data dir>/login_bundles/, referenced by this new
-- column. `zip_blob` is kept (nullable, unused for new rows) so existing
-- rows written before this migration keep working via a read-time fallback.
ALTER TABLE login_debug_bundles ADD COLUMN zip_path TEXT;
