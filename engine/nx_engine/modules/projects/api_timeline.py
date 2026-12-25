"""The route of the timeline of a model line."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from nx_engine.core.types import Id

from . import timeline
from .service import current
from .timeline.views import Timeline

router = APIRouter()

Days = Annotated[int, Query(ge=7, le=366, description="How many whole days.")]


@router.get("/lines/{line_id}/timeline", openapi_extra={"x-right": "look"})
def get_line_timeline(
    line_id: Id,
    days: Days = 90,
    last_day: Annotated[date | None, Query(description="In UTC. Empty for now.")] = None,
) -> Timeline:
    """Return quality, drift, share of the traffic and net savings day by day, with every change."""
    return timeline.read(current(), line_id, days=days, last_day=last_day)
