"""Routes for choosing cases and for using each of them once: views, samples and sides."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter
from pydantic import Field as Limits

from nx_engine.contracts.traces import AnswerState, CaseSide, Opinion, Origin, TraceFilter
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.traces.api_shared import (
    LOOK,
    READ,
    TraceSide,
    TraceState,
    TraceSummary,
    service,
    summary_of,
)
from nx_engine.modules.traces.cases import Assigned, CaseGroup, CaseNumbers
from nx_engine.modules.traces.filters import LONGEST_NAME, ViewChoice, filter_from
from nx_engine.modules.traces.models import SampleRow, ViewRow
from nx_engine.modules.traces.samples import (
    MOST_CASES,
    BalanceBy,
    SampleWish,
    in_words,
    picked_of,
)

router = APIRouter()

_Word = Annotated[str, Limits(max_length=300)]


class CaseFilter(ContractModel):
    """Which traces somebody wants to see. Left out, a field lets everything in."""

    agent_id: _Word | None = None
    model: _Word | None = None
    version_id: _Word | None = None
    line_id: _Word | None = None
    task: _Word | None = None
    since: UtcDatetime | None = None
    until: UtcDatetime | None = None
    states: list[TraceState] = Limits(default_factory=list)
    origins: list[Origin] = Limits(default_factory=list)
    sides: list[TraceSide] = Limits(default_factory=list)
    opinions: list[Opinion] = Limits(default_factory=list)
    """What the people who gave feedback think of the answer."""


class TraceChoice(ContractModel):
    id: str
    name: str


class FilterChoices(ContractModel):
    """What the stored traces of a project have, the most frequent first."""

    models: list[str]
    versions: list[TraceChoice]
    lines: list[TraceChoice]
    tasks: list[str]


class NewSavedTraceView(ContractModel):
    project_id: Id
    name: Annotated[str, Limits(min_length=1, max_length=LONGEST_NAME)]
    filter: CaseFilter
    last_days: Annotated[int, Limits(ge=1, le=3650)] | None = None
    """The last so many days, counted from when somebody opens the view."""


class SavedTraceView(ContractModel):
    id: str
    name: str
    filter: CaseFilter
    """With `last_days`, `since` is worked out for now."""
    last_days: int | None
    made_by: str
    made_at: UtcDatetime


class SideCounts(ContractModel):
    free: int
    training: int
    testing: int
    kept_out: int


class AgentCases(ContractModel):
    agent_id: str
    agent_name: str
    counts: SideCounts


class CaseOverview(ContractModel):
    """How many conversations there are, by what they may be used for."""

    here: SideCounts
    used: SideCounts
    """Those that are in a dataset or in a test set."""
    gone: SideCounts
    """Their texts were deleted. The side stays."""
    agents: list[AgentCases]
    not_compared: int
    """New ones that the app has not compared with the others yet."""


class SideForCases(ContractModel):
    """Which cases get a side: some by their ID, or all of a sample."""

    project_id: Id
    side: TraceSide
    case_ids: list[Id] = Limits(default_factory=list, max_length=MOST_CASES)
    sample_id: Id | None = None


class CasesAssigned(ContractModel):
    assigned: int
    copies: int
    """Near copies that follow them, and were not chosen."""
    already: int
    taken: int
    """They belong to the other side. Nothing was changed about them."""


class OtherSide(ContractModel):
    project_id: Id
    side: TraceSide
    reason: Annotated[str, Limits(min_length=1, max_length=200)]


class TraceCase(ContractModel):
    """One conversation, and what it may be used for."""

    id: str
    side: TraceSide
    side_at: UtcDatetime | None
    side_by: str | None
    """Who said so. None when it follows a near copy."""
    used_at: UtcDatetime | None
    used_by: str | None
    """What it went into."""
    copies: int
    """Other conversations that ask nearly the same. They always have the same side."""
    can_change: bool


class NewTraceSample(ContractModel):
    project_id: Id
    filter: CaseFilter
    size: Annotated[int, Limits(ge=1, le=MOST_CASES)]
    balance_by: BalanceBy | None = None
    seed: Annotated[int, Limits(ge=0, le=2**31 - 1)] | None = None


class TraceSamplePart(ContractModel):
    value: str
    name: str
    available: int
    taken: int


class TraceSample(ContractModel):
    id: str
    filter: CaseFilter
    size: int
    """How many were asked for."""
    count: int
    balance_by: BalanceBy | None
    seed: int
    available: int
    """Free cases that fitted, without their near copies."""
    copies: int
    parts: list[TraceSamplePart]
    explanation: str | None
    """What a balanced sample did."""
    made_by: str
    made_at: UtcDatetime


class SampledCase(ContractModel):
    case_id: str
    trace: TraceSummary | None
    """None when it was deleted since then."""


# Filters and views


@router.get("/choices", openapi_extra=LOOK)
def list_filter_choices(project_id: Id) -> FilterChoices:
    """The models, versions, lines and tasks to filter by."""
    here = service()
    found = here.reading.choices(project_id)
    versions = here.names.of_versions(project_id, found["version_id"])
    lines = here.names.of_lines(project_id)
    return FilterChoices(
        models=found["model"],
        versions=[TraceChoice(id=it, name=versions.get(it, it)) for it in found["version_id"]],
        lines=[TraceChoice(id=it, name=lines.get(it, it)) for it in found["line_id"]],
        tasks=found["task"],
    )


@router.get("/views", openapi_extra=LOOK)
def list_trace_views(project_id: Id) -> list[SavedTraceView]:
    """The saved filters of a project, by name."""
    return [_view(row) for row in service().views.rows(project_id)]


@router.put("/views", openapi_extra={"x-right": "build", "x-audit": ["traces.view_saved"]})
def save_trace_view(body: NewSavedTraceView) -> SavedTraceView:
    """Keep a filter for everybody in the project. The same name again changes that view."""
    choice = ViewChoice(
        name=body.name, where=filter_from_body(body.filter), last_days=body.last_days
    )
    return _view(service().views.save(body.project_id, choice))


@router.delete(
    "/views/{view_id}",
    status_code=204,
    openapi_extra={"x-right": "build", "x-audit": ["traces.view_deleted"]},
)
def delete_trace_view(view_id: Id) -> None:
    """Delete a saved filter. The traces stay."""
    service().views.delete(view_id)


# Sides


@router.get("/cases", openapi_extra=LOOK)
def count_cases(project_id: Id) -> CaseOverview:
    """How many cases are free, for training and for testing."""
    here = service()
    found: CaseNumbers = here.cases.numbers(project_id)
    names = here.names.of_agents(project_id)
    return CaseOverview(
        here=_counts(found.here),
        used=_counts(found.used),
        gone=_counts(found.gone),
        agents=[
            AgentCases(agent_id=id_, agent_name=names.get(id_, id_), counts=_counts(counts))
            for id_, counts in sorted(found.by_agent.items(), key=lambda it: -sum(it[1].values()))
        ],
        not_compared=found.not_compared,
    )


@router.post(
    "/cases/side", openapi_extra={"x-right": "build", "x-audit": ["traces.cases_assigned"]}
)
def give_cases_a_side(body: SideForCases) -> CasesAssigned:
    """Say that free cases are for training or for testing. Their near copies follow."""
    here = service()
    case_ids = list(body.case_ids)
    if body.sample_id is not None:
        case_ids += [case_id for case_id, _ in picked_of(here.samples.row(body.sample_id))]
    done: Assigned = here.cases.assign(body.project_id, case_ids, CaseSide(body.side))
    return CasesAssigned(
        assigned=done.assigned, copies=done.copies, already=done.already, taken=done.taken
    )


@router.get("/cases/{case_id}", openapi_extra=LOOK)
def get_case(case_id: Id) -> TraceCase:
    """What one conversation may be used for, and what it was used for."""
    return _case(service().cases.group_of(case_id))


@router.put(
    "/cases/{case_id}/side",
    openapi_extra={"x-right": "build", "x-audit": ["traces.case_changed"]},
)
def change_side_of_case(case_id: Id, body: OtherSide) -> TraceCase:
    """Another side for a case and its near copies. Only before one of them was used."""
    here = service()
    here.cases.change(body.project_id, case_id, CaseSide(body.side), body.reason)
    return _case(here.cases.group_of(case_id))


# Samples


@router.get("/samples", openapi_extra=LOOK)
def list_trace_samples(project_id: Id) -> list[TraceSample]:
    """The last 100 samples of a project, the newest first."""
    return [_sample(row) for row in service().samples.rows(project_id)]


@router.post("/samples", openapi_extra={"x-right": "build", "x-audit": ["traces.sample_made"]})
def make_trace_sample(body: NewTraceSample) -> TraceSample:
    """Choose free cases by chance. The same filter, seed and data give the same sample."""
    wish = SampleWish(
        where=filter_from_body(body.filter),
        size=body.size,
        balance_by=body.balance_by,
        seed=body.seed,
    )
    return _sample(service().samples.make(body.project_id, wish))


@router.get("/samples/{sample_id}", openapi_extra=LOOK)
def get_trace_sample(sample_id: Id) -> TraceSample:
    """How a sample was made, and what it took."""
    return _sample(service().samples.row(sample_id))


@router.get("/samples/{sample_id}/cases", openapi_extra=READ)
def list_sampled_cases(sample_id: Id, page: PageQuery) -> Page[SampledCase]:
    """The cases of a sample, in the order in which they were chosen."""
    here = service()
    picked = picked_of(here.samples.row(sample_id))
    start = int(page.cursor) if page.cursor and page.cursor.isdecimal() else 0
    some = picked[start : start + page.limit]
    traces = here.reading.some([trace_id for _, trace_id in some])
    items = [
        SampledCase(
            case_id=case_id,
            trace=summary_of(traces[trace_id]) if trace_id in traces else None,
        )
        for case_id, trace_id in some
    ]
    end = start + page.limit
    return Page(items=items, next_cursor=str(end) if end < len(picked) else None)


# From the module to the wire


def filter_from_body(body: CaseFilter) -> TraceFilter:
    return TraceFilter(
        agent_id=body.agent_id or None,
        model=body.model or None,
        version_id=body.version_id or None,
        line_id=body.line_id or None,
        task=body.task or None,
        since=body.since,
        until=body.until,
        states=frozenset(AnswerState(it) for it in body.states),
        origins=frozenset(body.origins),
        sides=frozenset(CaseSide(it) for it in body.sides),
        opinions=frozenset(body.opinions),
    )


def filter_for_body(where: TraceFilter) -> CaseFilter:
    return CaseFilter(
        agent_id=where.agent_id,
        model=where.model,
        version_id=where.version_id,
        line_id=where.line_id,
        task=where.task,
        since=where.since,
        until=where.until,
        states=sorted(TraceState(it) for it in where.states),
        origins=sorted(where.origins),
        sides=sorted(TraceSide(it) for it in where.sides),
        opinions=sorted(where.opinions),
    )


def _view(row: ViewRow) -> SavedTraceView:
    return SavedTraceView(
        id=row.id,
        name=row.name,
        filter=filter_for_body(service().views.filter_of(row)),
        last_days=row.last_days,
        made_by=row.made_by,
        made_at=row.made_at,
    )


def _counts(counts: Mapping[CaseSide, int]) -> SideCounts:
    return SideCounts(**{side.value: counts.get(side, 0) for side in CaseSide})


def _case(found: CaseGroup) -> TraceCase:
    row = found.row
    return TraceCase(
        id=row.id,
        side=TraceSide(row.side),
        side_at=row.side_at,
        side_by=row.side_by,
        used_at=row.used_at,
        used_by=row.used_by,
        copies=found.copies,
        can_change=row.side != CaseSide.KEPT_OUT and not found.is_used,
    )


def _sample(row: SampleRow) -> TraceSample:
    values = [part["value"] for part in row.parts]
    names = service().names.of_parts(row.project_id, row.balance_by, values)
    parts = [
        TraceSamplePart(
            value=part["value"],
            name=names[part["value"]],
            available=part["available"],
            taken=part["taken"],
        )
        for part in row.parts
    ]
    return TraceSample(
        id=row.id,
        filter=filter_for_body(filter_from(row.wanted)),
        size=row.size,
        count=len(row.picked),
        balance_by=BalanceBy(row.balance_by) if row.balance_by else None,
        seed=row.seed,
        available=row.available,
        copies=row.copies,
        parts=parts,
        explanation=in_words(row, names),
        made_by=row.made_by,
        made_at=row.made_at,
    )
