"""Routes for a refresh: rebuild a model when its documents change (MON-4, MON-5, MON-8)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.monitoring import Refresh, RefreshPlan, RefreshRules, RefreshWatch
from nx_engine.contracts.security import Actor, Security
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id
from nx_engine.modules.monitoring.service import the_service

router = APIRouter()

_LOOK = {
    "x-right": "look",
    "x-no-training-content": "what the app did in a refresh, in its own words and with counts",
}


def _who() -> Actor:
    return modules.get(Security).identity.current()


@router.get("/lines/{line_id}/refresh", openapi_extra=_LOOK)
def get_refresh_watch(line_id: Id) -> RefreshWatch:
    """Return the rules of a model line, and its refresh that runs or ran last."""
    return the_service().refresh(line_id)


@router.get("/lines/{line_id}/refresh/plan", openapi_extra={"x-right": "look"})
def plan_refresh(line_id: Id, from_the_start: bool = False) -> RefreshPlan:
    """Compare the documents with the live version, and say what a refresh would do. It reads
    every row behind the version, so it can take a while."""
    return the_service().plan_refresh(line_id, from_the_start=from_the_start)


@router.get("/lines/{line_id}/refreshes", openapi_extra=_LOOK)
def list_refreshes(line_id: Id, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[Refresh]:
    """List the refreshes of a model line without their logs, the newest first."""
    service = the_service()
    service.watch(line_id)
    return service.refreshes.list_of(line_id, limit=limit)


class StartRefreshRequest(ContractModel):
    reason: str = Field(default="", max_length=2000)
    from_the_start: bool = False
    """Train from the base model, and not on from the live version."""


@router.post(
    "/lines/{line_id}/refreshes",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.refresh_started"]},
)
def start_refresh(line_id: Id, body: StartRefreshRequest) -> Refresh:
    """Train a new candidate from what changed. It ends with a question about its release."""
    return the_service().start_refresh(
        line_id, reason=body.reason, from_the_start=body.from_the_start, actor=_who()
    )


@router.get("/refreshes/{refresh_id}", openapi_extra=_LOOK)
def get_refresh(refresh_id: Id) -> Refresh:
    """Return one refresh with its log."""
    return the_service().refreshes.get(refresh_id)


@router.post(
    "/refreshes/{refresh_id}/go-on",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.refresh_went_on"]},
)
def let_refresh_go_on(refresh_id: Id) -> Refresh:
    """Say that a refresh does not have to wait for you any longer."""
    return the_service().refreshes.go_on(refresh_id, actor=_who())


class CancelRefreshRequest(ContractModel):
    reason: str = Field(default="", max_length=2000)


@router.post(
    "/refreshes/{refresh_id}/cancel",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.refresh_ended"]},
)
def cancel_refresh(refresh_id: Id, body: CancelRefreshRequest) -> Refresh:
    """Stop a refresh, and the training or test that it has started."""
    return the_service().refreshes.cancel(refresh_id, reason=body.reason, actor=_who())


class RefreshRulesRequest(ContractModel):
    """When a refresh starts by itself, and how much it repeats."""

    is_automatic: bool
    wait_hours: int
    days_between: int
    keep_percent: int


@router.put(
    "/lines/{line_id}/refresh/rules",
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.refresh_rules_changed"]},
)
def set_refresh_rules(line_id: Id, body: RefreshRulesRequest) -> RefreshWatch:
    """Change when a refresh starts by itself, and the share of earlier rows that it repeats."""
    service = the_service()
    service.refreshes.set_rules(line_id, RefreshRules(**body.model_dump()), actor=_who())
    return service.refresh(line_id)


class GoesLiveAloneRequest(ContractModel):
    is_on: bool
    reason: str = Field(min_length=1, max_length=2000)


@router.put(
    "/lines/{line_id}/refresh/goes-live-alone",
    openapi_extra={
        "x-right": "approve",
        "x-audit": ["monitoring.refresh_goes_live_alone", "monitoring.refresh_asks_again"],
    },
)
def let_refresh_go_live_alone(line_id: Id, body: GoesLiveAloneRequest) -> RefreshWatch:
    """Let a candidate that passes everything go live without a question, or ask again."""
    service = the_service()
    service.refreshes.let_go_live_alone(line_id, body.is_on, reason=body.reason, actor=_who())
    return service.refresh(line_id)
