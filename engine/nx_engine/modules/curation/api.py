"""Routes of `curation`. The app adds `/api/v1/curation` in front of each path."""

from __future__ import annotations

from fastapi import APIRouter

from nx_engine.core.types import Id

from . import (
    api_categories,
    api_chunks,
    api_duplicates,
    api_lines,
    api_map,
    api_one_chunk,
    api_privacy,
    api_versions,
)
from .api_shared import CurationRun, run_info, service

router = APIRouter()
router.include_router(api_privacy.router, prefix="/privacy")
router.include_router(api_categories.router)
router.include_router(api_duplicates.router, prefix="/duplicates")
router.include_router(api_versions.router, prefix="/versions")
router.include_router(api_chunks.router, prefix="/chunks")
router.include_router(api_one_chunk.router, prefix="/chunks")
router.include_router(api_map.router, prefix="/map")
router.include_router(api_lines.router, prefix="/map")


@router.get("/runs/{run_id}")
def get_run(run_id: Id) -> CurationRun:
    """How far a piece of slow work is."""
    return run_info(service().runs.get(run_id))
