"""Routes of `fit`. The app adds `/api/v1/fit` in front of each path."""

from __future__ import annotations

from datetime import date
from typing import Annotated, cast

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from nx_engine.contracts.fit import Fit, Override, OverrideReason, RunKind, StartDecision, Verdict
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .estimate.api import router as estimate_router
from .options.api import router as options_router
from .probe.api import router as probe_router
from .review.api import router as review_router
from .service import FitService
from .usage.api import router as usage_router
from .verdict.api import router as verdict_router
from .watch.api import router as watch_router

router = APIRouter()
router.include_router(usage_router, prefix="/usage")
router.include_router(estimate_router, prefix="/estimates")
router.include_router(options_router)
router.include_router(probe_router)
router.include_router(verdict_router)
router.include_router(watch_router)
router.include_router(review_router)

Sentence = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)]


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


# --- the lines ----------------------------------------------------------------------------------------


class FitLine(ContractModel):
    """A model line that can be checked."""

    id: Id
    name: str
    is_archived: bool = Field(description="Then nothing can be changed.")


@router.get("/lines")
def list_fit_lines(project_id: Id) -> list[FitLine]:
    """Return the model lines of a project, for the choice on the screens of the fit check."""
    lines = registry.get(Projects).list_lines(project_id, include_archived=True)
    lines = sorted(lines, key=lambda line: line.is_archived)
    return [FitLine(id=line.id, name=line.name, is_archived=line.is_archived) for line in lines]


# --- may a run start? ---------------------------------------------------------------------------------


class FitStartView(ContractModel):
    """Whether a run may start now. The sentences are written for the user."""

    allowed: bool
    code: str
    reason: str
    next_step: str
    verdict_id: str | None
    override_id: str | None
    estimate_id: str | None
    notes: list[str]


@router.get("/start-check")
def get_start_check(line_id: Id, kind: RunKind = RunKind.TUNE) -> FitStartView:
    """Say whether a run of this line may start, and why."""
    return start_view(_fit().may_start(line_id, kind))


def start_view(found: StartDecision) -> FitStartView:
    return FitStartView(
        allowed=found.allowed,
        code=found.code,
        reason=found.reason,
        next_step=found.next_step,
        verdict_id=found.verdict_id,
        override_id=found.override_id,
        estimate_id=found.estimate_id,
        notes=list(found.notes),
    )


# --- overrides ----------------------------------------------------------------------------------------


class FitOverrideView(ContractModel):
    """A named person overruled a "no"."""

    id: Id
    line_id: Id
    overrules: Verdict
    verdict_id: str | None
    estimate_id: str | None
    approver: str
    kind: OverrideReason
    reason: str
    created_at: UtcDatetime
    ends_on: date = Field(description="The last day on which it counts, in UTC.")
    closed_at: UtcDatetime | None
    closed_because: str | None
    active: bool


class FitOverrideInput(ContractModel):
    line_id: Id
    approver: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
    kind: OverrideReason
    reason: Sentence
    ends_on: date


class FitOverrideEnd(ContractModel):
    reason: Sentence


@router.get("/overrides")
def list_fit_overrides(line_id: Id) -> list[FitOverrideView]:
    """Return every override of a line, the newest first. Ended ones stay in the list."""
    active = _fit().active_override(line_id)
    return [_view(one, active) for one in _fit().overrides(line_id)]


class FitActiveOverride(ContractModel):
    """For the top bar, which every screen of the line shows (FIT-12)."""

    line_id: Id
    line_name: str
    approver: str
    ends_on: date


@router.get("/overrides/active")
def list_active_overrides(project_id: Id) -> list[FitActiveOverride]:
    """Return the overrides that count now, for all model lines of a project."""
    active = _fit().active_overrides(project_id)
    return [
        FitActiveOverride(
            line_id=line.id, line_name=line.name, approver=one.approver, ends_on=one.ends_on
        )
        for line in registry.get(Projects).list_lines(project_id)
        if (one := active.get(line.id)) is not None
    ]


@router.post("/overrides", status_code=201, openapi_extra={"x-audit": ["fit.override_recorded"]})
def record_fit_override(body: FitOverrideInput) -> FitOverrideView:
    """Overrule the "no" of a line, with a name, a reason and an end date."""
    found = _fit().overrule(
        body.line_id,
        approver=body.approver,
        kind=body.kind,
        reason=body.reason,
        ends_on=body.ends_on,
    )
    return _view(found, found)


@router.post("/overrides/{override_id}/end", openapi_extra={"x-audit": ["fit.override_closed"]})
def end_fit_override(override_id: Id, body: FitOverrideEnd) -> FitOverrideView:
    """End an override before its last day. It stays on the record."""
    return _view(_fit().end_override(override_id, body.reason), None)


def _view(one: Override, active: Override | None) -> FitOverrideView:
    return FitOverrideView(
        id=one.id,
        line_id=one.line_id,
        overrules=one.overrules,
        verdict_id=one.verdict_id,
        estimate_id=one.estimate_id,
        approver=one.approver,
        kind=one.kind,
        reason=one.reason,
        created_at=one.created_at,
        ends_on=one.ends_on,
        closed_at=one.closed_at,
        closed_because=one.closed_because,
        active=active is not None and active.id == one.id,
    )
