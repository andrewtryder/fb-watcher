# scraper/scraper.py
"""Backward-compatibility façade and aggregator module.

Wildcard imports have been replaced with explicit module-level dependencies.
Production modules should import directly from the canonical module owning the functionality:
- scraper.browser
- scraper.facebook_parser
- scraper.notifications
- scraper.vision
- scraper.db
- scraper.jobs
- scraper.scrape_phases
- scraper.logging
- scraper.state
- scraper.resilience
- scraper.config
"""

from __future__ import annotations

import sys
from types import ModuleType

# 1. Configuration
import scraper.config as _config
from scraper.config import get_settings, override_settings

# 2. Logging
import scraper.logging as _logging
from scraper.logging import LOG_BUFFER, get_log_buffer, log, log_event, redact_dict, redact_message

# 3. State & Runtime
import scraper.state as _state
from scraper.state import HealthState, ThreadSafeHealthState, health_state
import scraper.runtime_state as _runtime_state
from scraper.runtime_state import runtime_state

# 4. Resilience
import scraper.resilience as _resilience
from scraper.resilience import (
    CircuitBreaker,
    get_all_breakers_status,
    get_group_breaker,
    get_next_sleep_seconds,
    session_breaker,
    smtp_breaker,
    vision_breaker,
)

# 5. Database
import scraper.db as _db
from scraper.db import (
    _current_vision_month,
    all_images_cached_with_no_match,
    configure_sqlite_connection,
    connection_scope,
    get_activity_timeseries,
    get_connection,
    get_db_path,
    get_exclude_keywords,
    get_image_stats,
    get_keywords,
    get_parse_stats,
    get_pending_alerts,
    get_required_keywords,
    get_setting,
    get_target_urls,
    get_vision_image_cache,
    get_vision_max_images_per_post,
    get_vision_usage,
    get_vision_usage_stats,
    hash_image_url,
    increment_images_processed_total,
    increment_parsed_posts_total,
    increment_vision_usage,
    init_db,
    insert_post_processing_log,
    load_db_keywords,
    load_existing_fb_post_ids,
    load_existing_signatures,
    load_expired_seen_signatures,
    mark_alert_sent,
    prune_old_posts,
    record_seen_post,
    record_vision_image_event,
    save_posts,
    seed_default_settings,
    set_setting,
    transaction,
    upsert_vision_image_cache,
)

# 6. Browser Automation & Lifecycle
import scraper.browser as _browser
from scraper.browser import (
    CHECKPOINT_PHRASES,
    FACEBOOK_MOBILE_URL,
    MOBILE_USER_AGENT,
    UI_NOISE_TOKENS,
    attempt_auto_login,
    attempt_desktop_login,
    attempt_mobile_login,
    capture_element_screenshot_base64,
    capture_login_debug,
    check_session_status,
    classify_login_page,
    cleanup_chrome_profile_locks,
    cleanup_temp_files,
    detect_risk_checkpoint,
    dismiss_continue_as_dialog,
    dismiss_safe_overlays,
    dump_dom_via_js,
    dump_screenshot_for_debug,
    ensure_driver,
    ensure_on_group_feed,
    get_chrome_major_version,
    get_chrome_profile_path,
    get_cookies_json_path,
    get_fb_email,
    get_fb_password,
    get_headless,
    get_login_debug_dir,
    inject_cookies_from_file,
    is_browser_responsive,
    is_chrome_lock_stale,
    reinject_cookies_and_refresh,
    safe_quit_driver,
    save_cookies_after_login,
    scroll_feed,
    scroll_feed_adaptive,
    set_input_value_react_compat,
    should_recycle_browser,
)

# 7. Facebook DOM Parser & Text Processing
import scraper.facebook_parser as _facebook_parser
from scraper.facebook_parser import (
    POST_ID_RE,
    canonicalize_url,
    check_keyword_filters,
    check_post_link_validity,
    clean_body,
    clean_time,
    click_into_post,
    collect_post_containers,
    container_matches_identity,
    expand_post_text,
    expand_signature_aliases,
    extract_media_urls_from_html_snapshot,
    extract_post_from_container,
    extract_post_id,
    filter_display_media_urls,
    find_matching_keyword,
    find_matching_keyword_in_labels,
    get_permalink_via_copy_link,
    install_copy_link_hook,
    is_valid_post_body_candidate,
    looks_like_timestamp_only,
    make_container_identity,
    make_post_signature,
    normalize_fb_ui_text,
    normalize_for_signature,
    normalize_image_url_for_signature,
    normalize_media_url,
    refresh_container_after_dom_change,
    repeated_weak_media_norms_from_html_snapshots,
    suppress_repeated_media_urls,
    suppress_repeated_weak_media_urls,
    verify_matched_links_validity,
)

# 8. Notifications
import scraper.notifications as _notifications
from scraper.notifications import (
    NotificationResult,
    dispatch_pending_alerts,
    get_alert_recipient,
    get_smtp_password,
    get_smtp_password_from_env,
    get_smtp_port,
    get_smtp_server,
    get_smtp_user,
    load_post_screenshot_base64,
    send_alert,
)

# 9. Vision
import scraper.vision as _vision
from scraper.vision import (
    AZURE_VISION_MONTHLY_LIMIT,
    GOOGLE_VISION_MONTHLY_LIMIT,
    _parse_azure_vision_response,
    analyze_post_images_with_vision,
    download_images_base64,
)

# 10. Jobs & Execution
import scraper.jobs as _jobs
from scraper.jobs import main_loop, scrape_once
import scraper.scrape_phases as _scrape_phases
import scraper.post_identity as _post_identity
import scraper.media_parser as _media_parser
import scraper.html_parser as _html_parser
import scraper.permalink_resolver as _permalink_resolver
import scraper.matching_rules as _matching_rules
from scraper.error_reporting import notify_exception
from scraper.scrape_types import ScrapedMatch

# Delegate module list for monkeypatch synchronization
_DELEGATE_MODULES = [
    _browser,
    _facebook_parser,
    _post_identity,
    _media_parser,
    _html_parser,
    _permalink_resolver,
    _matching_rules,
    _notifications,
    _vision,
    _db,
    _jobs,
    _scrape_phases,
    _logging,
    _state,
    _resilience,
    _config,
    _runtime_state,
]


class _CompatibilityModule(ModuleType):
    """Compatibility module proxy.

    When tests or callers monkeypatch functions through `scraper.scraper.<name>` (e.g. via
    `unittest.mock.patch`), this proxy mirrors the attribute write to the canonical owner
    module(s) so that the patch transparently affects runtime execution, and restores cleanly.
    """

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        if name.startswith("__"):
            return
        for target_mod in _DELEGATE_MODULES:
            if hasattr(target_mod, name):
                setattr(target_mod, name, value)


sys.modules[__name__].__class__ = _CompatibilityModule
