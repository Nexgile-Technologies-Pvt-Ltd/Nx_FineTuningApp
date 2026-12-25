"""Routes of the baselines and of the repeated checks. The app adds `/api/v1/fit` in front."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from nx_engine.contracts.fit import Fit, FitError
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from ..service import FitService
from .baseline import FitBaselineContent, Frozen
from .changes import FitWatchedValue
from .service import FitAlert, FitCheck

router = APIRouter()

Sentence = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)]


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


# --- baselines ----------------------------------------------------------------------------------------


class FitBaseline(ContractModel):
    """What the work cost before. It never changes."""

    id: Id
    line_id: Id
    number: int
    frozen_at: UtcDatetime
    frozen_by: str
    reason: str = Field(description="Why a newer one was needed. Empty for the first one.")
    content: FitBaselineContent
    notes: list[str] = Field(description="What is different today. The baseline still counts.")


class FitBaselines(ContractModel):
    """The baselines of a line, the newest first, and what a new one would hold."""

    items: list[FitBaseline]
    proposal: FitBaselineContent | None
    why_not: str = Field(description="Why nothing can be frozen now.")
    next_step: str


class FitBaselineInput(ContractModel):
    line_id: Id
    reason: Sentence = Field(default="", description="Needed when the line has a baseline.")


@router.get("/baselines")
def list_baselines(line_id: Id) -> FitBaselines:
    """Return the frozen cost baselines of a line, and what would be frozen now."""
    service = _fit().baselines_service
    items = [_baseline(one) for one in service.of_line(line_id)]
    try:
        return FitBaselines(
            items=items, proposal=service.propose(line_id), why_not="", next_step=""
        )
    except FitError as refusal:
        return FitBaselines(
            items=items, proposal=None, why_not=refusal.detail, next_step=refusal.next_step or ""
        )


@router.post("/baselines", status_code=201, openapi_extra={"x-audit": ["fit.baseline_frozen"]})
def freeze_baseline(body: FitBaselineInput) -> FitBaseline:
    """Freeze what the work costs today. Nobody can change it later. A newer one needs a reason."""
    return _baseline(_fit().baselines_service.freeze(body.line_id, body.reason))


def _baseline(found: Frozen) -> FitBaseline:
    one = found.baseline
    return FitBaseline(
        id=one.id,
        line_id=one.line_id,
        number=one.number,
        frozen_at=one.frozen_at,
        frozen_by=one.frozen_by,
        reason=one.reason,
        content=found.content,
        notes=list(found.notes),
    )


# --- checks -------------------------------------------------------------------------------------------


class FitWatch(ContractModel):
    """What the answer of a line rests on, then and now."""

    has_answer: bool
    limit_percent: int = Field(description="A change by more than this starts a new check.")
    looked_at: UtcDatetime | None = Field(description="When the app last compared all lines.")
    values: list[FitWatchedValue]
    volume_note: str
    alert: FitAlert | None


class FitCheckInput(ContractModel):
    line_id: Id


class FitCheckSeen(ContractModel):
    note: Sentence = ""


class FitWatchLimit(ContractModel):
    """The change in percent from which an answer is worked out again."""

    change_percent: int = Field(ge=1, le=100)


class FitWatchLimitInput(ContractModel):
    project_id: Id
    change_percent: int = Field(ge=1, le=100)


@router.get("/watch")
def get_watch(line_id: Id) -> FitWatch:
    """Compare what the newest answer rests on with today. It changes nothing."""
    service = _fit().watch
    project_id = registry.get(Projects).get_line(line_id).project_id
    found = service.compare(line_id)
    return FitWatch(
        has_answer=found is not None,
        limit_percent=service.limit(project_id),
        looked_at=service.looked_at,
        values=found.values if found else [],
        volume_note=found.volume_note if found else "",
        alert=service.alert(line_id),
    )


@router.get("/watch/limit")
def get_watch_limit(project_id: Id) -> FitWatchLimit:
    """Return the limit of a project."""
    return FitWatchLimit(change_percent=_fit().watch.limit(project_id))


@router.post("/watch/limit", openapi_extra={"x-audit": ["fit.watch_changed"]})
def set_watch_limit(body: FitWatchLimitInput) -> FitWatchLimit:
    """Change the limit of a project."""
    percent = _fit().watch.set_limit(body.project_id, body.change_percent)
    return FitWatchLimit(change_percent=percent)


@router.get("/alerts")
def list_fit_alerts(project_id: Id) -> list[FitAlert]:
    """Return what nobody has seen yet, at most one for each model line."""
    return _fit().watch.alerts(project_id)


@router.get("/checks")
def list_checks(line_id: Id) -> list[FitCheck]:
    """Return the repeated checks of a line, the newest first."""
    return _fit().watch.of_line(line_id)


@router.post(
    "/checks",
    status_code=201,
    openapi_extra={
        "x-audit": [
            "fit.line_checked",
            "fit.estimate_saved",
            "fit.verdict_decided",
            "fit.override_closed",
        ]
    },
)
def check_again(body: FitCheckInput) -> FitCheck:
    """Work out the answer of a line again, with the prices and the volume of today."""
    return _fit().watch.check_now(body.line_id)


@router.post("/checks/{check_id}/seen", openapi_extra={"x-audit": ["fit.check_seen"]})
def see_check(check_id: Id, body: FitCheckSeen) -> FitCheck:
    """Say that somebody has read what a check found. This closes the alert and nothing else."""
    return _fit().watch.see(check_id, body.note)
