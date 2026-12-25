"""Routes of `curation`. The app adds `/api/v1/curation` in front of each path."""

from __future__ import annotations

from fastapi import APIRouter

from nx_engine.core.types import Id

from . import api_privacy
from .api_shared import RunInfo, run_info, service

router = APIRouter()
router.include_router(api_privacy.router, prefix="/privacy")


@router.get("/runs/{run_id}")
def get_run(run_id: Id) -> RunInfo:
    """How far a piece of slow work is."""
    return run_info(service().runs.get(run_id))


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: Id) -> RunInfo:
    """Stop a piece of slow work. What is finished stays."""
    return run_info(service().runs.cancel(run_id))
