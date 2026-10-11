# app/routers/__init__.py
from fastapi import APIRouter

from app.routers import debug, groups, health, keywords, pages, posts, settings

router = APIRouter()
router.include_router(pages.router)
router.include_router(health.router)
router.include_router(groups.router)
router.include_router(keywords.router)
router.include_router(posts.router)
router.include_router(settings.router)
router.include_router(debug.router)

__all__ = ["router"]
