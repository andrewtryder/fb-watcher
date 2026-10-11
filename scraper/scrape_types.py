# scraper/scrape_types.py
"""Typed data structures shared by the scrape funnel (scrape_phases.py) and
its consumers (jobs.py). Introduced to replace the ad hoc, positional
tuples that used to flow between `extract_post_from_container()`,
`run_match_funnel()`, and `save_posts()` -- those tuples had no single
source of truth for field order/count and `save_posts()` had to guess a
post's shape from `len(post_tuple)`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ScrapedCandidate:
    """One post container's extracted content, prior to any keyword/vision
    matching. Produced by `extract_candidate()`."""

    author: Optional[str]
    fb_post_time: Optional[str]
    body: Optional[str]
    image_urls: list[str]
    fb_post_id: Optional[str]
    element: Any
    candidate_url: Optional[str] = None


@dataclass
class TextMatchResult:
    """Outcome of running keyword filtering + freecycle classification
    against a candidate's post body. Produced by `evaluate_text_match()`."""

    matched_keyword: Optional[str]
    skip_reason: Optional[str]
    freecycle: Optional[dict] = None
    freecycle_error: Optional[Exception] = None


@dataclass
class ScrapedMatch:
    """A post that matched (via keyword or vision) and is ready to be
    persisted by `save_posts()`."""

    signature: str
    fb_post_id: Optional[str]
    url: Optional[str]
    fb_post_time: Optional[str]
    author: Optional[str]
    body: Optional[str]
    image_urls: list[str]
    group_url: Optional[str]
    screenshot_b64: Optional[str]
    matched_keyword: Optional[str]
    match_rationale: Optional[str] = None
    alert_images_b64: list[str] = field(default_factory=list)
    link_status: str = "unavailable"
    link_source: str = "unavailable"
    link_error: Optional[str] = None
