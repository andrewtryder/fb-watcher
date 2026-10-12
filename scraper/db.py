# scraper/db.py
"""Unified database façade re-exporting connection, settings, dedup, vision, posts, and stats modules."""

from __future__ import annotations

# 1. Connection management, transaction scoping, and initialization
from scraper.db_connection import (
    configure_sqlite_connection,
    connection_scope,
    get_connection,
    get_db_path,
    get_keywords,
    get_target_urls,
    init_db,
    transaction,
)

# 2. Runtime settings and keyword management
from scraper.db_settings import (
    clear_db_pushover_credentials,
    get_exclude_keywords,
    get_required_keywords,
    get_setting,
    load_db_keywords,
    seed_default_settings,
    set_setting,
)

# 3. Deduplication and seen-identity tracking
from scraper.db_dedup import (
    _unmatched_seen_cutoff_iso,
    load_existing_fb_post_ids,
    load_existing_signatures,
    load_expired_seen_signatures,
    record_seen_post,
)

# 4. Vision cache, OCR tracking, and provider quotas
from scraper.db_vision import (
    IMAGES_PROCESSED_TOTAL_KEY,
    VISION_USAGE_KEYS,
    _current_vision_month,
    all_images_cached_with_no_match,
    get_image_stats,
    get_vision_image_cache,
    get_vision_usage,
    get_vision_usage_stats,
    hash_image_url,
    increment_images_processed_total,
    increment_vision_usage,
    record_vision_image_event,
    upsert_vision_image_cache,
)

# 5. Statistics, activity timeseries, and diagnostics
from scraper.db_stats import (
    PARSED_POSTS_TOTAL_KEY,
    _hour_bucket_key,
    _parse_iso_timestamp,
    get_activity_timeseries,
    get_parse_stats,
    increment_parsed_posts_total,
    insert_post_processing_log,
)

# 6. Post persistence, batch insertion, alert status, and pruning
from scraper.db_posts import (
    get_pending_alerts,
    link_valid_from_status,
    mark_alert_sent,
    prune_old_posts,
    save_posts,
)


def get_vision_max_images_per_post() -> int:
    """Return maximum images to analyze per candidate post."""
    from scraper.config import get_settings

    return get_settings().VISION_MAX_IMAGES_PER_POST


__all__ = [
    "configure_sqlite_connection",
    "connection_scope",
    "get_connection",
    "get_db_path",
    "get_keywords",
    "get_target_urls",
    "init_db",
    "transaction",
    "get_exclude_keywords",
    "get_required_keywords",
    "get_setting",
    "load_db_keywords",
    "seed_default_settings",
    "set_setting",
    "clear_db_pushover_credentials",
    "_unmatched_seen_cutoff_iso",
    "load_existing_fb_post_ids",
    "load_existing_signatures",
    "load_expired_seen_signatures",
    "record_seen_post",
    "IMAGES_PROCESSED_TOTAL_KEY",
    "VISION_USAGE_KEYS",
    "_current_vision_month",
    "all_images_cached_with_no_match",
    "get_image_stats",
    "get_vision_image_cache",
    "get_vision_usage",
    "get_vision_usage_stats",
    "hash_image_url",
    "increment_images_processed_total",
    "increment_vision_usage",
    "record_vision_image_event",
    "upsert_vision_image_cache",
    "PARSED_POSTS_TOTAL_KEY",
    "_hour_bucket_key",
    "_parse_iso_timestamp",
    "get_activity_timeseries",
    "get_parse_stats",
    "increment_parsed_posts_total",
    "insert_post_processing_log",
    "get_pending_alerts",
    "mark_alert_sent",
    "prune_old_posts",
    "save_posts",
    "link_valid_from_status",
    "get_vision_max_images_per_post",
]
