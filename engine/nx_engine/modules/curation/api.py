"""Routes of `curation`. The app adds `/api/v1/curation` in front of each path."""

from __future__ import annotations

from fastapi import APIRouter

from nx_engine.core.types import Id

from . import api_categories, api_chunks, api_duplicates, api_privacy
from .api_shared import CurationRun, run_info, service

router = APIRouter()
router.include_router(api_privacy.router, prefix="/privacy")
router.include_router(api_categories.router)
router.include_router(api_duplicates.router, prefix="/duplicates")
router.include_router(api_chunks.router, prefix="/chunks")


@router.get("/runs/{run_id}")
def get_run(run_id: Id) -> CurationRun:
    """How far a piece of slow work is."""
    return run_info(service().runs.get(run_id))


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: Id) -> CurationRun:
    """Stop a piece of slow work. What is finished stays."""
    return run_info(service().runs.cancel(run_id))
