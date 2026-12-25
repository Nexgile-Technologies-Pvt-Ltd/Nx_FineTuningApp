"""Routes for better answers that a teacher writes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import Field as Limits

from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.traces.api_shared import LOOK, service
from nx_engine.modules.traces.models import RewriteRow
from nx_engine.modules.traces.rewriting import (
    LONGEST_WISHES,
    MOST_TRACES,
    RewriteOutcome,
    RewriteWish,
)
from nx_engine.modules.traces.samples import picked_of
from nx_engine.modules.traces.work import TraceWorkState

router = APIRouter()

_Model = Annotated[str, Limits(min_length=1, max_length=300)]


class NewAnswerRewrite(ContractModel):
    """Which requests a teacher writes better answers to: some by their ID, or all of a sample or
    of a theme. Of a very large theme, those that stand best for it."""

    project_id: Id
    trace_ids: list[Id] = Limits(default_factory=list, max_length=MOST_TRACES)
    sample_id: Id | None = None
    theme_id: Id | None = None
    teacher_id: _Model
    """The ID of a model in the catalogue."""
    judge_id: _Model | None = None
    """Another model, which compares each new answer with the first one."""
    wishes: Annotated[str, Limits(max_length=LONGEST_WISHES)] = ""
    """What you want from the new answers. The teacher follows it."""


class AnswerRewrite(ContractModel):
    """One time that a teacher wrote better answers."""

    id: str
    project_id: str
    teacher_id: str
    judge_id: str | None
    wishes: str
    state: TraceWorkState
    problem: str | None
    next_step: str | None
    done: int
    total: int
    outcomes: dict[RewriteOutcome, int]
    cost_micros: int | None
    """Millionths of the currency. None when the price of a model is not known."""
    currency: str
    job_id: str | None
    made_by: str
    made_at: UtcDatetime
    done_at: UtcDatetime | None


@router.post(
    "/rewrites",
    openapi_extra={"x-right": "build", "x-audit": ["traces.rewriting_started"]},
)
def start_rewrite(body: NewAnswerRewrite) -> AnswerRewrite:
    """Let an approved teacher write better answers. They wait in the review, beside the first
    ones. `409 traces.model_not_allowed`: the licence gate says no. `409 registry.gate_open`: a
    person has to decide about this model first."""
    here = service()
    trace_ids = list(body.trace_ids)
    if body.sample_id is not None:
        trace_ids += [trace_id for _, trace_id in picked_of(here.samples.row(body.sample_id))]
    if body.theme_id is not None:
        trace_ids += here.themes.trace_ids(body.theme_id, MOST_TRACES - len(trace_ids))
    wish = RewriteWish(teacher_id=body.teacher_id, judge_id=body.judge_id, wishes=body.wishes)
    return _rewrite(here.rewriting.start(body.project_id, trace_ids, wish))


@router.get("/rewrites", openapi_extra=LOOK)
def list_rewrites(project_id: Id) -> list[AnswerRewrite]:
    """The last 100 times that a teacher wrote better answers, the newest first."""
    return [_rewrite(row) for row in service().rewriting.rows(project_id)]


@router.get("/rewrites/{rewrite_id}", openapi_extra=LOOK)
def get_rewrite(rewrite_id: Id) -> AnswerRewrite:
    """How far it is, and what became of the requests."""
    return _rewrite(service().rewriting.row(rewrite_id))


@router.post(
    "/rewrites/{rewrite_id}/stop",
    openapi_extra={"x-right": "build", "x-audit": ["traces.rewriting_ended"]},
)
def stop_rewrite(rewrite_id: Id) -> AnswerRewrite:
    """Ask for no more answers. Those that are written stay."""
    here = service()
    here.rewriting.stop(rewrite_id)
    return _rewrite(here.rewriting.row(rewrite_id))


def _rewrite(row: RewriteRow) -> AnswerRewrite:
    return AnswerRewrite(
        id=row.id,
        project_id=row.project_id,
        teacher_id=row.teacher_id,
        judge_id=row.judge_id,
        wishes=row.wishes,
        state=TraceWorkState(row.state),
        problem=row.problem,
        next_step=row.next_step,
        done=row.done,
        total=len(row.trace_ids),
        outcomes={RewriteOutcome(it): count for it, count in row.counts.items()},
        cost_micros=row.cost_micros,
        currency=row.currency,
        job_id=row.job_id,
        made_by=row.made_by,
        made_at=row.made_at,
        done_at=row.done_at,
    )
