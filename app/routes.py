# app/routes.py
"""Backward-compatible aggregate router.

The route handlers used to all live in this single module. They have been
split into focused modules under app/routers/ (auth pages, groups, keywords,
posts, settings, debug, dashboard status) and app/services/ (notification
test-send, system metrics) to reduce coupling and make each area testable in
isolation.

This module is kept as a thin compatibility shim: `app/main.py` still does
`from app.routes import router`, and a couple of tests/scripts still import
`canonicalize_group_url` and `get_system_metrics` from here.
"""
from fastapi import APIRouter

from app.routers import debug, groups, health, keywords, pages, posts, settings
from app.routers.groups import canonicalize_group_url
from app.services.metrics import get_system_metrics

router = APIRouter()
router.include_router(pages.router)
router.include_router(health.router)
router.include_router(groups.router)
router.include_router(keywords.router)
router.include_router(posts.router)
router.include_router(settings.router)
router.include_router(debug.router)

__all__ = ["router", "canonicalize_group_url", "get_system_metrics"]
