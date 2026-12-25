"""Routes for what people think of the answers, for better answers, and for their review."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Request
from fastapi.responses import JSONResponse
from pydantic import Field as Limits

from nx_engine.contracts.datasets import RowKind
from nx_engine.contracts.security import Security
from nx_engine.contracts.traces import Opinion
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery, problem_from
from nx_engine.modules.traces.api_shared import (
    LOOK,
    READ,
    TraceSummary,
    service,
    summary_of,
)
from nx_engine.modules.traces.better import LONGEST_ANSWER, BetterState, BetterWriter
from nx_engine.modules.traces.failures import GraderDoubt
from nx_engine.modules.traces.feedback import (
    LONGEST_NAME,
    NewFeedback,
    Said,
    Sender,
    TooMuchFeedbackError,
    UnusualFeedback,
)
from nx_engine.modules.traces.models import BetterRow, GradeRow, TraceRow
from nx_engine.modules.traces.to_dataset import DatasetWish, WhyNotAdded

router = APIRouter()

KEY_HEADER = "x-nx-key-id"
"""The address for scripts can say in it which key a call came with. See `docs/decisions/E09.3.md`."""

_Answer = Annotated[str, Limits(max_length=LONGEST_ANSWER)]
_Digest = Annotated[str, Path(max_length=64)]
_Reason = Annotated[str, Limits(max_length=200)]


class FeedbackToGive(ContractModel):
    """What one person thinks of one answer. Send a score, a corrected answer, or both."""

    request_id: Annotated[str, Limits(max_length=200)] | None = None
    """The ID that came back with the answer of the gateway, in the header `x-nx-request-id`."""
    trace_id: Id | None = None
    """Or the ID of the stored trace."""
    score: Annotated[float, Limits(ge=0, le=1)] | None = None
    """From 0, the worst, to 1, the best."""
    corrected_answer: _Answer | None = None
    """The whole answer as it should have been."""
    given_by: Annotated[str, Limits(min_length=1, max_length=LONGEST_NAME)]
    """What your app calls the person, such as a number. The same person can change the feedback
    by sending it again."""


class FeedbackTaken(ContractModel):
    """The feedback was stored, and this is the answer that it belongs to."""

    id: str
    trace_id: str
    project_id: str
    agent_id: str
    model: str | None
    version_id: str | None
    """The tuned version that answered."""
    policy_version_id: str | None
    """The version of the routing that chose it."""
    corrected_answer_id: str | None
    counts: bool
    """False when the feedback of this person or key looks unusual. It is kept, and does not
    count until somebody has looked at it."""


class TraceFeedback(ContractModel):
    """What one person thinks of an answer."""

    id: str
    given_by: str
    score: float | None
    at: UtcDatetime
    counts: bool


class AnswerScores(ContractModel):
    """What a judge gave both answers, from 0 to 10. It saw them in both orders."""

    judge: str
    first: float
    """Of the answer that the agent got."""
    new: float


class BetterAnswer(ContractModel):
    """A new answer beside the one that the agent got."""

    id: str
    trace_id: str
    text: str
    writer: BetterWriter
    written_by: str
    made_at: UtcDatetime
    scores: AnswerScores | None
    """None when no judge has compared it."""
    is_worse: bool
    """A judge gave the answer of the agent a higher score."""
    state: BetterState
    decided_by: str | None
    decided_at: UtcDatetime | None
    reason: str | None
    dataset_version_id: str | None
    dataset_name: str | None


class GradeOfAnswer(ContractModel):
    """What a grader said about one answer."""

    grader: str
    is_good: bool
    at: UtcDatetime
    doubt: GraderDoubt | None
    """Whether the grader was wrong. None: nobody said so."""
    note: str | None
    doubted_by: str | None
    answered_by: str | None


class TraceOpinions(ContractModel):
    """Everything that people and graders said about one answer."""

    opinion: Opinion | None
    decided_by: str | None
    """The person who decided it. None: worked out from the feedback."""
    decided_at: UtcDatetime | None
    feedback: list[TraceFeedback]
    grade: GradeOfAnswer | None
    better_answers: list[BetterAnswer]


class NewOpinion(ContractModel):
    is_good: bool | None
    """None: those who gave feedback decide again."""


class NewBetterAnswer(ContractModel):
    text: Annotated[str, Limits(min_length=1, max_length=LONGEST_ANSWER)]
    accept: bool = False
    """It needs no other look before it can go into a dataset."""


class BetterAnswerDecision(ContractModel):
    state: BetterState
    reason: _Reason | None = None


class TraceToReview(ContractModel):
    """A stored request that waits for a person."""

    trace: TraceSummary
    waiting: int
    """New answers that nobody has accepted or rejected."""
    is_mixed: bool
    """People gave opposite feedback."""


class FeedbackSender(ContractModel):
    """A person or a key with feedback that looks unusual."""

    id: str
    is_key: bool
    name: str
    unusual: UnusualFeedback
    unusual_at: UtcDatetime
    scores: int
    counts: bool | None
    """None: nobody has decided yet, and until then it does not count."""
    decided_by: str | None
    decided_at: UtcDatetime | None


class LeftInDataset(ContractModel):
    """Traces were deleted after their better answers went into this dataset. The rows are still
    there, and a person has to decide about them."""

    version_id: str
    dataset_name: str
    number: int
    """The number of the version."""
    rows: int
    last_at: UtcDatetime


class BetterAnswersForDataset(ContractModel):
    """Where the accepted better answers of a project go."""

    project_id: Id
    kind: RowKind
    """`chat`: the better answer. `preference`: a pair with the answer that the agent gave."""
    name: Annotated[str, Limits(min_length=1, max_length=200)] | None = None
    """For a new dataset."""
    version_id: Id | None = None
    """Or a draft that is there."""
    line_id: Id | None = None


class AnswersAdded(ContractModel):
    version_id: str
    dataset_name: str
    rows: int
    left_out: dict[WhyNotAdded, int]
    """How many of them did not get in, and why."""


class VersionWithoutDeleted(ContractModel):
    version_id: str
    number: int


class ReviewOverview(ContractModel):
    """What waits for a person."""

    traces: int
    senders: list[FeedbackSender]
    ready: int
    """Accepted better answers that are in no dataset yet."""
    left_in_datasets: list[LeftInDataset]


class SenderDecision(ContractModel):
    project_id: Id
    counts: bool


# Feedback


@router.post(
    "/feedback",
    response_model=FeedbackTaken,
    openapi_extra={"x-right": "build", "x-audit": ["traces.feedback_given"]},
)
def give_feedback(body: FeedbackToGive, request: Request) -> FeedbackTaken | JSONResponse:
    """Say what a person thinks of an answer, from your own app.

    `404 traces.no_trace_for_feedback`: this request was not stored, or it was deleted. An answer
    is stored some seconds after it was given. `429 traces.too_much_feedback`: wait as long as the
    header `Retry-After` says. Personal data in the corrected answer and in the name is removed
    before anything is stored.
    """
    new = NewFeedback(
        trace_id=body.trace_id,
        request_id=body.request_id,
        score=body.score,
        better_answer=body.corrected_answer,
        given_by=body.given_by,
    )
    try:
        taken = service().feedback.give(new, _key(request))
    except TooMuchFeedbackError as error:
        refusal = problem_from(error)
        assert refusal is not None
        refusal.headers["Retry-After"] = str(error.wait_seconds)
        return refusal
    trace = taken.trace
    return FeedbackTaken(
        id=taken.row.id,
        trace_id=trace.id,
        project_id=trace.project_id,
        agent_id=trace.agent_id,
        model=trace.model,
        version_id=trace.version_id,
        policy_version_id=trace.policy_version_id,
        corrected_answer_id=taken.better_id,
        counts=taken.unusual is None,
    )


def _key(request: Request) -> str:
    """Who has the limit. On the team server each program has an account of its own. In the
    desktop app every call comes from the person at the computer."""
    security: Security = registry.get(Security)
    return security.identity.current().id or request.headers.get(KEY_HEADER) or "this computer"


@router.put(
    "/feedback/senders/{sender_id}",
    openapi_extra={"x-right": "build", "x-audit": ["traces.feedback_decided"]},
)
def decide_about_sender(sender_id: _Digest, body: SenderDecision) -> ReviewOverview:
    """Say whether the feedback of an unusual person or key counts, now and later."""
    service().feedback.decide(body.project_id, sender_id, counts=body.counts)
    return _overview(body.project_id)


# One trace


@router.get("/items/{trace_id}/opinions", openapi_extra=READ)
def get_opinions(trace_id: Id) -> TraceOpinions:
    """The feedback about an answer, and the better answers beside it."""
    return _opinions(service().reading.row(trace_id))


@router.put(
    "/items/{trace_id}/opinion",
    openapi_extra={"x-right": "build", "x-audit": ["traces.opinion_changed"]},
)
def decide_opinion(trace_id: Id, body: NewOpinion) -> TraceOpinions:
    """Decide whether the answer of the agent was good, whatever others said."""
    here = service()
    here.feedback.settle(trace_id, is_good=body.is_good)
    return _opinions(here.reading.row(trace_id))


@router.post(
    "/items/{trace_id}/better-answers",
    openapi_extra={
        "x-right": "build",
        "x-audit": ["traces.better_answer_written", "traces.better_answer_decided"],
    },
)
def write_better_answer(trace_id: Id, body: NewBetterAnswer) -> BetterAnswer:
    """Write a better answer. The one that the agent got stays as it is."""
    return _better(service().better.write(trace_id, body.text, accept=body.accept))


# The review


@router.put(
    "/better-answers/{better_id}/state",
    openapi_extra={"x-right": "build", "x-audit": ["traces.better_answer_decided"]},
)
def decide_better_answer(better_id: Id, body: BetterAnswerDecision) -> BetterAnswer:
    """Accept or reject a better answer. One that a judge found worse needs a reason."""
    return _better(service().better.decide(better_id, body.state, body.reason))


@router.get("/review", openapi_extra=LOOK)
def get_review(project_id: Id) -> ReviewOverview:
    """How many traces wait for a person, and which feedback looks unusual."""
    return _overview(project_id)


@router.get("/review/items", openapi_extra=READ)
def list_traces_to_review(project_id: Id, page: PageQuery) -> Page[TraceToReview]:
    """Traces with a new answer that nobody has looked at, or with opposite feedback."""
    here = service()
    rows, following = here.better.to_review(project_id, cursor=page.cursor, limit=page.limit)
    items = [
        TraceToReview(
            trace=summary_of(here.reading.with_side(it.trace)),
            waiting=it.waiting,
            is_mixed=it.is_mixed,
        )
        for it in rows
    ]
    return Page(items=items, next_cursor=following)


# Into a dataset


@router.post(
    "/better-answers/to-dataset",
    openapi_extra={
        "x-right": "build",
        "x-audit": ["traces.better_answers_added", "traces.cases_used"],
    },
)
def add_better_answers_to_dataset(body: BetterAnswersForDataset) -> AnswersAdded:
    """Put all accepted better answers into a draft, up to 5,000 at once. Their cases are then
    for training for good."""
    wish = DatasetWish(
        kind=body.kind, name=body.name, version_id=body.version_id, line_id=body.line_id
    )
    done = service().to_dataset.add(body.project_id, wish)
    return AnswersAdded(
        version_id=done.version_id,
        dataset_name=done.dataset_name,
        rows=done.rows,
        left_out=dict(done.left_out),
    )


@router.delete(
    "/review/datasets/{version_id}",
    openapi_extra={"x-right": "build", "x-audit": ["traces.dataset_checked"]},
)
def settle_left_in_dataset(version_id: Id, project_id: Id) -> ReviewOverview:
    """Say that you have looked after the rows of deleted traces in this dataset."""
    service().to_dataset.settle_left_behind(project_id, version_id)
    return _overview(project_id)


@router.post(
    "/review/datasets/{version_id}/next",
    openapi_extra={"x-right": "build", "x-audit": ["traces.version_without_deleted"]},
)
def begin_version_without_deleted(version_id: Id, project_id: Id) -> VersionWithoutDeleted:
    """Begin the next version of a dataset, without the rows of deleted traces."""
    draft = service().to_dataset.without_deleted(project_id, version_id)
    return VersionWithoutDeleted(version_id=draft.id, number=draft.number)


# From the module to the wire


def _overview(project_id: str) -> ReviewOverview:
    here = service()
    return ReviewOverview(
        traces=here.better.count_to_review(project_id),
        senders=[_sender(it) for it in here.feedback.unusual(project_id)],
        ready=here.to_dataset.ready(project_id),
        left_in_datasets=[
            LeftInDataset(
                version_id=it.version.id,
                dataset_name=it.version.dataset_name,
                number=it.version.number,
                rows=len(it.row_ids),
                last_at=it.last_at,
            )
            for it in here.to_dataset.left_behind(project_id)
        ],
    )


def _sender(sender: Sender) -> FeedbackSender:
    row = sender.row
    assert row.unusual is not None
    assert row.unusual_at is not None
    return FeedbackSender(
        id=row.digest,
        is_key=row.is_key,
        name=row.name,
        unusual=UnusualFeedback(row.unusual),
        unusual_at=row.unusual_at,
        scores=sender.scores,
        counts=row.counts,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
    )


def _opinions(row: TraceRow) -> TraceOpinions:
    here = service()
    grade = here.doubts.grade(row.id)
    return TraceOpinions(
        opinion=Opinion(row.opinion) if row.opinion else None,
        decided_by=row.opinion_by,
        decided_at=row.opinion_at,
        feedback=[_said(it) for it in here.feedback.of_trace(row.id)],
        grade=_grade(grade) if grade is not None else None,
        better_answers=[_better(it) for it in here.better.of_trace(row.id)],
    )


def _grade(row: GradeRow) -> GradeOfAnswer:
    return GradeOfAnswer(
        grader=row.grader_name,
        is_good=row.is_good,
        at=row.at,
        doubt=GraderDoubt(row.doubt) if row.doubt is not None else None,
        note=row.doubt_note,
        doubted_by=row.doubted_by,
        answered_by=row.answered_by,
    )


def _said(said: Said) -> TraceFeedback:
    return TraceFeedback(
        id=said.row.id,
        given_by=said.name,
        score=said.row.score,
        at=said.row.at,
        counts=said.counts,
    )


def _better(row: BetterRow) -> BetterAnswer:
    return BetterAnswer(
        id=row.id,
        trace_id=row.trace_id,
        text=row.text,
        writer=BetterWriter(row.writer),
        written_by=row.written_by,
        made_at=row.made_at,
        scores=AnswerScores(
            judge=row.judge["judge"]["model_id"], first=row.judge["first"], new=row.judge["new"]
        )
        if row.judge
        else None,
        is_worse=row.is_worse,
        state=BetterState(row.state),
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        reason=row.reason,
        dataset_version_id=row.dataset_version_id,
        dataset_name=row.dataset_name,
    )
