"""Routes of the probe. The app adds `/api/v1/fit` in front."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Query
from pydantic import Field, StringConstraints

from nx_engine.contracts import pricing
from nx_engine.contracts.datasets import VersionState
from nx_engine.contracts.fit import Fit
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Money, UtcDatetime

from ..service import FitService
from .groups import FitFactGroup, FitFactResult, FitProbeAnswer
from .service import (
    MOST_ANSWERS,
    MOST_ROWS,
    USUAL_ANSWERS,
    USUAL_ROWS,
    AskedRow,
    FitProbeState,
    Probe,
    ProbeMark,
    ProbePlan,
    ProbeRequest,
)

router = APIRouter()

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
_PAGE = 25


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


# --- before the start ---------------------------------------------------------------------------------


class FitProbeDataset(ContractModel):
    id: Id
    name: str
    version: int
    is_draft: bool
    training_rows: int


class FitProbeModel(ContractModel):
    """A base model that could be tuned."""

    id: str
    name: str
    can_answer: bool
    detail: str = Field(description="Where it answers, or what is missing.")


class FitProbeTestSet(ContractModel):
    id: Id
    name: str
    version: int


class FitProbeSetup(ContractModel):
    datasets: list[FitProbeDataset]
    models: list[FitProbeModel]
    test_sets: list[FitProbeTestSet] = Field(description="Their graders decide what is right.")
    can_grade: bool = Field(
        description="False while the app cannot use the graders of a test set for single answers."
    )
    usual_rows: int
    most_rows: int
    usual_answers: int
    most_answers: int


@router.get("/probes/setup")
def get_probe_setup(line_id: Id) -> FitProbeSetup:
    """Return what can be asked for a line."""
    found = _fit().probes.setup(line_id)
    return FitProbeSetup(
        datasets=[
            FitProbeDataset(
                id=one.id,
                name=one.dataset_name,
                version=one.number,
                is_draft=one.state is not VersionState.FROZEN,
                training_rows=sum(n for split, n in one.rows_by_split.items() if split == "train"),
            )
            for one in found.datasets
        ],
        models=[
            FitProbeModel(id=one.id, name=one.name, can_answer=one.can_answer, detail=one.detail)
            for one in found.models
        ],
        test_sets=[
            FitProbeTestSet(id=one.id, name=one.name, version=one.version)
            for one in found.test_sets
        ],
        can_grade=found.can_grade,
        usual_rows=USUAL_ROWS,
        most_rows=MOST_ROWS,
        usual_answers=USUAL_ANSWERS,
        most_answers=MOST_ANSWERS,
    )


class FitProbeInput(ContractModel):
    line_id: Id
    dataset_version_id: Id
    model_id: Name = Field(description="The base model that would be tuned.")
    test_set_id: Id = Field(description="Its graders decide what is right.")
    rows: int = Field(default=USUAL_ROWS, ge=1, le=MOST_ROWS)
    answers: int = Field(
        default=USUAL_ANSWERS, ge=2, le=MOST_ANSWERS, description="How often each row is asked."
    )


class FitProbeStart(FitProbeInput):
    seen_cost: Money | None = Field(
        description="The highest cost that the user has seen. Empty when it is not known."
    )


class FitLeftOut(ContractModel):
    """Rows that cannot be asked."""

    reason: str
    rows: int


class FitProbePlan(ContractModel):
    """What a probe would do. Nothing has started."""

    rows: int
    can_ask: int = Field(description="Rows of the dataset version that can be asked.")
    left_out: list[FitLeftOut]
    questions: int = Field(description="How often the base model is asked.")
    where: str
    judges: list[str] = Field(description="Models that the graders ask, once for each answer.")
    most_cost: Money | None = Field(description="Empty when it is not known.")
    cost_note: str
    allowed: bool = Field(description="Whether the budget allows it.")
    budget_reason: str
    budget_next_step: str


@router.post("/probes/plan", openapi_extra={"x-audit": "It works out the cost and starts nothing."})
def plan_probe(body: FitProbeInput) -> FitProbePlan:
    """Say how much is asked, where, and what it costs at most."""
    return _plan(_fit().probes.plan(_request(body)))


def _request(body: FitProbeInput) -> ProbeRequest:
    return ProbeRequest(
        line_id=body.line_id,
        dataset_version_id=body.dataset_version_id,
        model_id=body.model_id,
        test_set_id=body.test_set_id,
        rows=body.rows,
        answers=body.answers,
    )


def _plan(one: ProbePlan) -> FitProbePlan:
    cost = one.most_cost
    return FitProbePlan(
        rows=len(one.drawn.questions),
        can_ask=one.drawn.can_ask,
        left_out=_left_out(one.drawn.left_out),
        questions=one.questions,
        where=one.route.detail,
        judges=list(one.judges),
        most_cost=Money(amount_micros=cost.micros, currency=cost.currency) if cost else None,
        cost_note=one.cost_note,
        allowed=one.budget.allowed,
        budget_reason=one.budget.reason,
        budget_next_step=one.budget.next_step or "",
    )


def _left_out(found: dict[str, int]) -> list[FitLeftOut]:
    return [FitLeftOut(reason=reason, rows=rows) for reason, rows in found.items()]


# --- a probe ------------------------------------------------------------------------------------------


class FitProbe(ContractModel):
    """What a base model knows about the questions of one dataset version."""

    id: Id
    line_id: Id
    dataset_version_id: Id
    dataset_name: str
    model_id: str
    model_name: str
    test_set_name: str
    test_set_version: int
    answers: int = Field(description="How often each row is asked.")
    state: FitProbeState
    started_at: UtcDatetime
    started_by: str
    ended_at: UtcDatetime | None
    problem: str | None
    next_step: str | None
    can_ask: int
    left_out: list[FitLeftOut]
    drawn: int = Field(description="Rows of the sample.")
    asked: int = Field(description="Rows of the sample that have a group.")
    result: FitFactResult


@router.post("/probes", status_code=202, openapi_extra={"x-audit": ["fit.probe_started"]})
def start_probe(body: FitProbeStart) -> FitProbe:
    """Ask a sample. When it can cost something, `seen_cost` has to be the cost of the plan."""
    seen = body.seen_cost
    return _probe(
        _fit().probes.start(
            _request(body),
            seen_cost=pricing.Money(seen.amount_micros, seen.currency) if seen else None,
        )
    )


@router.get("/probes")
def list_probes(line_id: Id) -> list[FitProbe]:
    """Return the newest 20 probes of a line, the newest first."""
    return [_probe(one) for one in _fit().probes.of_line(line_id)]


@router.get("/probes/{probe_id}")
def get_probe(probe_id: Id) -> FitProbe:
    """Return one probe with its result so far."""
    return _probe(_fit().probes.get(probe_id))


@router.post("/probes/{probe_id}/stop", openapi_extra={"x-audit": ["fit.probe_stopped"]})
def stop_probe(probe_id: Id) -> FitProbe:
    """Stop asking. The rows so far keep their groups."""
    return _probe(_fit().probes.stop(probe_id))


@router.post("/probes/{probe_id}/continue", openapi_extra={"x-audit": ["fit.probe_continued"]})
def continue_probe(probe_id: Id) -> FitProbe:
    """Ask the rows of the sample that have no group yet."""
    return _probe(_fit().probes.go_on_with(probe_id))


def _probe(one: Probe) -> FitProbe:
    return FitProbe(
        id=one.id,
        line_id=one.line_id,
        dataset_version_id=one.dataset_version_id,
        dataset_name=one.dataset_name,
        model_id=one.model_id,
        model_name=one.model_name,
        test_set_name=one.test_set_name,
        test_set_version=one.test_set_version,
        answers=one.answers,
        state=one.state,
        started_at=one.started_at,
        started_by=one.started_by,
        ended_at=one.ended_at,
        problem=one.problem,
        next_step=one.next_step,
        can_ask=one.can_ask,
        left_out=_left_out(one.left_out),
        drawn=one.drawn,
        asked=one.asked,
        result=one.result,
    )


# --- its rows -----------------------------------------------------------------------------------------


class FitProbeRowAnswer(ContractModel):
    """One answer of the base model."""

    text: str
    outcome: FitProbeAnswer
    reason: str


class FitProbeRow(ContractModel):
    row_id: Id
    group: FitFactGroup
    question: str | None = Field(description="Empty when the row has left the dataset version.")
    reference: str | None = Field(description="The answer in the dataset.")
    category: str | None
    right: int
    answers: list[FitProbeRowAnswer]


class FitProbeRows(ContractModel):
    items: list[FitProbeRow]
    next_after: int | None = Field(description="Give it as `after` for the next page.")


@router.get("/probes/{probe_id}/rows")
def list_probe_rows(
    probe_id: Id,
    group: FitFactGroup | None = None,
    after: Annotated[int, Query(ge=-1)] = -1,
    limit: Annotated[int, Query(ge=1, le=100)] = _PAGE,
) -> FitProbeRows:
    """Return the rows of one group or of all groups, with what the base model said."""
    rows, next_after = _fit().probes.rows(probe_id, group, after=after, limit=limit)
    return FitProbeRows(items=[_row(one) for one in rows], next_after=next_after)


def _row(one: AskedRow) -> FitProbeRow:
    return FitProbeRow(
        row_id=one.row_id,
        group=one.group,
        question=one.question.text if one.question else None,
        reference=one.question.reference if one.question else None,
        category=one.question.category if one.question else None,
        right=sum(answer.outcome is FitProbeAnswer.RIGHT for answer in one.answers),
        answers=[
            FitProbeRowAnswer(text=answer.text, outcome=answer.outcome, reason=answer.reason)
            for answer in one.answers
        ],
    )


@router.get("/probes/{probe_id}/row-ids")
def list_probe_row_ids(probe_id: Id, group: FitFactGroup) -> list[Id]:
    """Return the IDs of all rows of a group, to take them out of the dataset."""
    return _fit().probes.row_ids(probe_id, group)


# --- "not relevant here" ------------------------------------------------------------------------------


class FitProbeMark(ContractModel):
    """Why new facts do not matter for a model line."""

    reason: str
    by: str
    at: UtcDatetime


class FitProbeMarkState(ContractModel):
    mark: FitProbeMark | None


class FitProbeMarkInput(ContractModel):
    line_id: Id
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)]


@router.get("/probe-mark")
def get_probe_mark(line_id: Id) -> FitProbeMarkState:
    """Say whether somebody has set the probe aside for this line."""
    return _mark(_fit().probes.mark(line_id))


@router.put("/probe-mark", openapi_extra={"x-audit": ["fit.probe_set_aside"]})
def set_probe_mark(body: FitProbeMarkInput) -> FitProbeMarkState:
    """Set the probe aside for this line, for example because the task is about style."""
    return _mark(_fit().probes.set_mark(body.line_id, body.reason))


@router.delete("/probe-mark", openapi_extra={"x-audit": ["fit.probe_counts_again"]})
def end_probe_mark(line_id: Id) -> FitProbeMarkState:
    """Let the probe count again."""
    _fit().probes.end_mark(line_id)
    return FitProbeMarkState(mark=None)


def _mark(one: ProbeMark | None) -> FitProbeMarkState:
    return FitProbeMarkState(
        mark=FitProbeMark(reason=one.reason, by=one.by, at=one.at) if one else None
    )
