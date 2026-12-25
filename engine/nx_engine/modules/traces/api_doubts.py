"""Routes for failures of a grader: somebody doubts it, and the owner of the tests answers."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import Field as Limits

from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.traces.api_shared import LOOK, READ, service
from nx_engine.modules.traces.api_themes import FailedRequest, failed_values
from nx_engine.modules.traces.doubts import LONGEST_NOTE, MOST
from nx_engine.modules.traces.failures import Failure, GraderDoubt

router = APIRouter()


class NewGraderDoubt(ContractModel):
    """The grades that somebody thinks are wrong: some by their trace, or all of a theme."""

    project_id: Id
    trace_ids: list[Id] = Limits(default_factory=list, max_length=MOST)
    theme_id: Id | None = None
    note: Annotated[str, Limits(max_length=LONGEST_NOTE)] = ""
    """Why. The owner of the tests reads it."""


class GraderDoubtsSent(ContractModel):
    sent: int
    """Those that were not sent before."""


class DoubtedAnswer(FailedRequest):
    """An answer that a grader found bad, and that somebody finds good."""

    note: str | None
    doubted_by: str | None
    doubted_at: UtcDatetime | None
    answered_by: str | None
    answered_at: UtcDatetime | None


class DoubtedGrader(ContractModel):
    """How often people doubted one grader."""

    grader: str
    name: str
    graded: int
    bad: int
    waiting: int
    wrong: int
    right: int


class GraderDoubtAnswer(ContractModel):
    project_id: Id
    trace_ids: list[Id] = Limits(min_length=1, max_length=MOST)
    is_wrong: bool
    """The grader was wrong. Then these answers are no failures any more."""


@router.post(
    "/grader-doubts",
    openapi_extra={"x-right": "build", "x-audit": ["traces.grader_doubted"]},
)
def doubt_grader(body: NewGraderDoubt) -> GraderDoubtsSent:
    """Say that the grader is wrong, and not the model. It goes to the people who write the
    tests. `409 traces.nothing_to_doubt`: no grader found one of these answers bad."""
    here = service()
    trace_ids = list(body.trace_ids)
    if body.theme_id is not None:
        trace_ids += here.themes.trace_ids(body.theme_id, MOST - len(trace_ids))
    return GraderDoubtsSent(sent=here.doubts.doubt(body.project_id, trace_ids, body.note))


@router.get("/grader-doubts", openapi_extra=READ)
def list_grader_doubts(
    project_id: Id, page: PageQuery, state: GraderDoubt = GraderDoubt.WAITING
) -> Page[DoubtedAnswer]:
    """The answers whose grade somebody doubts, the newest first."""
    found, more = service().doubts.page(project_id, state, cursor=page.cursor, limit=page.limit)
    return Page(items=[_doubted(it) for it in found], next_cursor=more)


@router.get("/grader-doubts/graders", openapi_extra=LOOK)
def list_doubted_graders(project_id: Id) -> list[DoubtedGrader]:
    """The graders that looked at stored answers, the one with the most doubts first."""
    return [
        DoubtedGrader(
            grader=it.grader,
            name=it.name,
            graded=it.graded,
            bad=it.bad,
            waiting=it.waiting,
            wrong=it.wrong,
            right=it.right,
        )
        for it in service().doubts.numbers(project_id)
    ]


@router.post(
    "/grader-doubts/decisions",
    openapi_extra={"x-right": "set_rules", "x-audit": ["traces.grader_doubt_decided"]},
)
def decide_grader_doubts(body: GraderDoubtAnswer) -> list[DoubtedGrader]:
    """Say whether the grader was wrong about these answers. Gives the numbers of all graders."""
    service().doubts.answer(body.project_id, body.trace_ids, is_wrong=body.is_wrong)
    return list_doubted_graders(body.project_id)


def _doubted(failure: Failure) -> DoubtedAnswer:
    grade = failure.grade
    assert grade is not None
    return DoubtedAnswer(
        **failed_values(failure),
        note=grade.doubt_note,
        doubted_by=grade.doubted_by,
        doubted_at=grade.doubted_at,
        answered_by=grade.answered_by,
        answered_at=grade.answered_at,
    )
