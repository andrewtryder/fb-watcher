# scraper/blob_store.py
"""Disk-backed storage for large binary artifacts that used to live inline
in SQLite (post screenshots, login-debug bundle zips).

Both artifact types are written under a directory next to the SQLite
database file (so they live on the same Fly volume, no new infra needed):

    <dirname(DB_PATH)>/screenshots/<uuid>.png
    <dirname(DB_PATH)>/login_bundles/<attempt_id>.zip

The DB keeps a *path* column (`posts.screenshot_path`,
`login_debug_bundles.zip_path`) instead of the blob itself. Rows written
before this change still have their data inline in the legacy
`posts.screenshot` / `login_debug_bundles.zip_blob` columns -- callers
should fall back to those when the path column is empty, which is what
the `load_*` helpers here do.
"""

import base64
import os
import uuid

from scraper.logging import log


def _data_dir(subdir: str) -> str:
    from scraper.config import get_settings

    db_path = get_settings().DB_PATH
    base_dir = os.path.dirname(os.path.abspath(db_path)) or "."
    return os.path.join(base_dir, subdir)


def get_screenshots_dir() -> str:
    return _data_dir("screenshots")


def get_login_bundles_dir() -> str:
    return _data_dir("login_bundles")


def save_post_screenshot(screenshot_b64: str | None) -> str | None:
    """Decode a base64 PNG and write it to disk, returning the path to store
    in posts.screenshot_path, or None if there's nothing to save or the
    write fails (callers should treat that the same as "no screenshot").
    """
    if not screenshot_b64:
        return None
    try:
        image_bytes = base64.b64decode(screenshot_b64)
    except Exception as e:
        log(f"[blob_store] Failed to decode screenshot base64: {e}")
        return None

    screenshots_dir = get_screenshots_dir()
    try:
        os.makedirs(screenshots_dir, exist_ok=True)
        full_path = os.path.join(screenshots_dir, f"{uuid.uuid4().hex}.png")
        with open(full_path, "wb") as f:
            f.write(image_bytes)
        return full_path
    except OSError as e:
        log(f"[blob_store] Failed to write screenshot to disk: {e}")
        return None


def load_post_screenshot_bytes(screenshot_path: str | None) -> bytes | None:
    if not screenshot_path:
        return None
    try:
        with open(screenshot_path, "rb") as f:
            return f.read()
    except OSError as e:
        log(f"[blob_store] Failed to read screenshot from {screenshot_path}: {e}")
        return None


def load_post_screenshot_base64(screenshot_path: str | None, legacy_screenshot_b64: str | None) -> str | None:
    """Resolve a post's screenshot to base64, preferring the on-disk file and
    falling back to the legacy inline base64 column for rows written before
    screenshots moved to disk.
    """
    if screenshot_path:
        image_bytes = load_post_screenshot_bytes(screenshot_path)
        if image_bytes is not None:
            return base64.b64encode(image_bytes).decode("utf-8")
    return legacy_screenshot_b64


def delete_post_screenshot_file(screenshot_path: str | None) -> None:
    if not screenshot_path:
        return
    try:
        os.remove(screenshot_path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log(f"[blob_store] Failed to delete screenshot file {screenshot_path}: {e}")


def save_login_bundle_zip(zip_bytes: bytes, attempt_id: str) -> str | None:
    bundles_dir = get_login_bundles_dir()
    try:
        os.makedirs(bundles_dir, exist_ok=True)
        full_path = os.path.join(bundles_dir, f"{attempt_id}.zip")
        with open(full_path, "wb") as f:
            f.write(zip_bytes)
        return full_path
    except OSError as e:
        log(f"[blob_store] Failed to write login bundle zip to disk: {e}")
        return None


def load_login_bundle_zip_bytes(zip_path: str | None) -> bytes | None:
    if not zip_path:
        return None
    try:
        with open(zip_path, "rb") as f:
            return f.read()
    except OSError as e:
        log(f"[blob_store] Failed to read login bundle zip from {zip_path}: {e}")
        return None


def delete_login_bundle_zip_file(zip_path: str | None) -> None:
    if not zip_path:
        return
    try:
        os.remove(zip_path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log(f"[blob_store] Failed to delete login bundle zip file {zip_path}: {e}")


def prune_orphaned_screenshots(conn=None, max_age_seconds: float = 7 * 86400) -> int:
    """Bounded retention: remove screenshot files older than max_age_seconds that are
    not referenced in posts.screenshot_path, preventing unbounded disk growth on the volume.

    Safety:
    - Never deletes any files if conn is None or invalid.
    - Never deletes any files if the reference query fails or times out.
    - Normalizes paths with os.path.abspath to prevent path mismatch false-positives.
    """
    import time

    screenshots_dir = get_screenshots_dir()
    if not os.path.isdir(screenshots_dir):
        return 0

    if conn is None:
        log("[blob_store] Screenshot pruning skipped: database connection is required to determine references.")
        return 0

    try:
        cur = conn.cursor()
        cur.execute("SELECT screenshot_path FROM posts WHERE screenshot_path IS NOT NULL")
        rows = cur.fetchall()
        referenced_paths = {os.path.abspath(row[0]) for row in rows if row and row[0]}
    except Exception as e:
        log(f"[blob_store] Screenshot pruning aborted: failed to query referenced screenshot paths reliably: {e}")
        return 0

    now = time.time()
    deleted = 0
    try:
        for entry in os.listdir(screenshots_dir):
            if not entry.endswith(".png"):
                continue
            full_path = os.path.join(screenshots_dir, entry)
            abs_path = os.path.abspath(full_path)
            try:
                mtime = os.path.getmtime(full_path)
                if (now - mtime) > max_age_seconds and abs_path not in referenced_paths:
                    os.remove(full_path)
                    deleted += 1
            except OSError:
                pass
    except Exception as e:
        log(f"[blob_store] Error during screenshot pruning: {e}")

    if deleted > 0:
        log(f"[blob_store] Pruned {deleted} orphaned screenshot file(s) from {screenshots_dir}")
    return deleted
