"""Routes of `fit`. The app adds `/api/v1/fit` in front of each path."""

from __future__ import annotations

from fastapi import APIRouter

from .usage.api import router as usage_router

router = APIRouter()
router.include_router(usage_router, prefix="/usage")
