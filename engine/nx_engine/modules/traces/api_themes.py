"""Routes for what goes wrong: the failures, and the themes that the app sees in them."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field as Limits

from nx_engine.contracts.traces import TraceFilter
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.traces.api_cases import CaseFilter, filter_for_body, filter_from_body
from nx_engine.modules.traces.api_shared import (
    LOOK,
    READ,
    TraceSummary,
    service,
    shortened,
    summary_values,
)
from nx_engine.modules.traces.failures import LEAST, MOST, Failure, FailureReason, GraderDoubt
from nx_engine.modules.traces.filters import filter_from
from nx_engine.modules.traces.models import GroupingRow
from nx_engine.modules.traces.themes import LONGEST_NAME, LONGEST_NOTE, Theme, ThemePlan
from nx_engine.modules.traces.theming import ThemeKind
from nx_engine.modules.traces.work import TraceWorkState

router = APIRouter()

_Word = Annotated[str, Limits(max_length=300)]


class FailedRequest(TraceSummary):
    """A request whose answer went wrong, and why the app says so."""

    reasons: list[FailureReason]
    """Empty when somebody said since then that the answer was good."""
    grader: str | None
    """The name of the grader that looked at it."""
    doubt: GraderDoubt | None
    """Whether the grader was wrong, and not the model."""


class FailureOverview(ContractModel):
    total: int
    by_reason: dict[FailureReason, int]
    """One answer can have several reasons."""
    least: int
    """So many failures are needed for themes."""
    most: int
    """One go takes the newest so many."""


class NewFailureGrouping(ContractModel):
    project_id: Id
    filter: CaseFilter = Limits(default_factory=CaseFilter)


class FailureGrouping(ContractModel):
    """One time that the failures were grouped into themes."""

    id: str
    project_id: str
    filter: CaseFilter
    state: TraceWorkState
    problem: str | None
    next_step: str | None
    done: int
    total: int
    """The failures that were looked at."""
    failures: int
    """All that fitted the filter."""
    model: str | None
    """What compared their meaning. None when there were too few with a text."""
    job_id: str | None
    made_by: str
    made_at: UtcDatetime
    done_at: UtcDatetime | None


class FailureTheme(ContractModel):
    """Failures that ask nearly the same, or have the same error. It is a suggestion of the app,
    and no fact."""

    id: str
    kind: ThemeKind
    name: str
    """Of a person, or the words that are typical for its questions."""
    is_renamed: bool
    error_code: str | None
    size: int
    """The cases that are still here."""
    size_at_first: int
    examples: list[FailedRequest]
    plan: ThemePlan | None
    note: str | None
    planned_by: str | None
    planned_at: UtcDatetime | None
    can_split: bool
    is_split: bool
    parts: list[FailureTheme]


class FailureThemes(ContractModel):
    grouping: FailureGrouping
    themes: list[FailureTheme]
    """The largest first. The last one has the cases that fit nowhere."""


class ThemeName(ContractModel):
    name: Annotated[str, Limits(max_length=LONGEST_NAME)]
    """Empty: it gets the name of the app again."""


class PlanForTheme(ContractModel):
    plan: ThemePlan | None
    note: Annotated[str, Limits(max_length=LONGEST_NOTE)] = ""


def _where(
    project_id: Id,
    agent_id: _Word | None = None,
    since: UtcDatetime | None = None,
    until: UtcDatetime | None = None,
    model: _Word | None = None,
    version_id: _Word | None = None,
    line_id: _Word | None = None,
    task: _Word | None = None,
) -> TraceFilter:
    return TraceFilter(
        project_id=project_id,
        agent_id=agent_id,
        since=since,
        until=until,
        model=model,
        version_id=version_id,
        line_id=line_id,
        task=task,
    )


type _Where = Annotated[TraceFilter, Depends(_where)]


@router.get("/failures", openapi_extra=READ)
def list_failures(
    where: _Where, page: PageQuery, reason: FailureReason | None = None
) -> Page[FailedRequest]:
    """The requests whose answers went wrong, the newest first."""
    found, more = service().failures.page(where, reason, cursor=page.cursor, limit=page.limit)
    return Page(items=[failed(it) for it in found], next_cursor=more)


@router.get("/failures/overview", openapi_extra=LOOK)
def count_failures(where: _Where) -> FailureOverview:
    """How many answers went wrong, and why the app says so."""
    found = service().failures.numbers(where)
    return FailureOverview(
        total=found.total, by_reason=dict(found.by_reason), least=LEAST, most=MOST
    )


@router.post(
    "/groupings",
    openapi_extra={"x-right": "build", "x-audit": ["traces.grouping_started"]},
)
def start_grouping(body: NewFailureGrouping) -> FailureGrouping:
    """Group the failures into themes, by the meaning of their questions. The texts stay on the
    computers of the company. `409 traces.too_few_failures`: read the list instead."""
    where = filter_from_body(body.filter)
    return _grouping(service().theming.start(body.project_id, where))


@router.get("/groupings", openapi_extra=LOOK)
def list_groupings(project_id: Id) -> list[FailureGrouping]:
    """The last 50 times that the failures were grouped, the newest first."""
    return [_grouping(row) for row in service().theming.rows(project_id)]


@router.get("/groupings/{grouping_id}", openapi_extra=READ)
def get_grouping(grouping_id: Id) -> FailureThemes:
    """How far it is, and the themes with their size and a few examples."""
    here = service()
    return FailureThemes(
        grouping=_grouping(here.theming.row(grouping_id)),
        themes=[_theme(it) for it in here.themes.of(grouping_id)],
    )


@router.post(
    "/groupings/{grouping_id}/stop",
    openapi_extra={"x-right": "build", "x-audit": ["traces.grouping_ended"]},
)
def stop_grouping(grouping_id: Id) -> FailureGrouping:
    """Do not group them. Nothing else changes."""
    here = service()
    here.theming.stop(grouping_id)
    return _grouping(here.theming.row(grouping_id))


@router.get("/themes/{theme_id}", openapi_extra=READ)
def get_theme(theme_id: Id) -> FailureTheme:
    """One theme with its parts."""
    return _theme(service().themes.one(theme_id))


@router.get("/themes/{theme_id}/cases", openapi_extra=READ)
def list_cases_of_theme(theme_id: Id, page: PageQuery) -> Page[FailedRequest]:
    """All cases of a theme, the most typical first."""
    found, more = service().themes.cases(theme_id, cursor=page.cursor, limit=page.limit)
    return Page(items=[failed(it) for it in found], next_cursor=more)


@router.put(
    "/themes/{theme_id}/name",
    openapi_extra={"x-right": "build", "x-audit": ["traces.theme_renamed"]},
)
def rename_theme(theme_id: Id, body: ThemeName) -> FailureTheme:
    """Give it a name that fits better."""
    here = service()
    here.themes.rename(theme_id, body.name)
    return _theme(here.themes.one(theme_id))


@router.put(
    "/themes/{theme_id}/plan",
    openapi_extra={"x-right": "build", "x-audit": ["traces.theme_planned"]},
)
def plan_theme(theme_id: Id, body: PlanForTheme) -> FailureTheme:
    """Say what to do about it: better training data, another prompt, or nothing."""
    here = service()
    here.themes.plan(theme_id, body.plan, body.note)
    return _theme(here.themes.one(theme_id))


@router.post(
    "/themes/{theme_id}/parts",
    openapi_extra={"x-right": "build", "x-audit": ["traces.theme_split"]},
)
def split_theme(theme_id: Id) -> FailureTheme:
    """Look for smaller themes inside it. `409 traces.theme_not_split`: there are no clear ones."""
    here = service()
    here.themes.split(theme_id)
    return _theme(here.themes.one(theme_id))


@router.delete(
    "/themes/{theme_id}/parts",
    openapi_extra={"x-right": "build", "x-audit": ["traces.theme_joined"]},
)
def join_theme(theme_id: Id) -> FailureTheme:
    """Put its parts together again. What was planned for them is gone."""
    here = service()
    here.themes.join(theme_id)
    return _theme(here.themes.one(theme_id))


def failed(failure: Failure) -> FailedRequest:
    grade = failure.grade
    return FailedRequest(
        **summary_values(failure.trace),
        reasons=list(failure.reasons),
        grader=grade.grader_name if grade is not None else None,
        doubt=GraderDoubt(grade.doubt) if grade is not None and grade.doubt else None,
    )


def _grouping(row: GroupingRow) -> FailureGrouping:
    return FailureGrouping(
        id=row.id,
        project_id=row.project_id,
        filter=filter_for_body(filter_from(row.wanted)),
        state=TraceWorkState(row.state),
        problem=row.problem,
        next_step=row.next_step,
        done=row.done,
        total=row.total,
        failures=row.failures,
        model=row.model,
        job_id=row.job_id,
        made_by=row.made_by,
        made_at=row.made_at,
        done_at=row.done_at,
    )


def _theme(theme: Theme) -> FailureTheme:
    row = theme.row
    return FailureTheme(
        id=row.id,
        kind=ThemeKind(row.kind),
        name=row.name or _name(row.kind, row.words, row.error_code, theme.examples),
        is_renamed=row.name is not None,
        error_code=row.error_code,
        size=theme.size,
        size_at_first=row.size,
        examples=[failed(it) for it in theme.examples],
        plan=ThemePlan(row.plan) if row.plan is not None else None,
        note=row.note,
        planned_by=row.planned_by,
        planned_at=row.planned_at,
        can_split=theme.can_split,
        is_split=row.shape is not None,
        parts=[_theme(part) for part in theme.parts],
    )


def _name(
    kind: str, words: Sequence[str], error_code: str | None, examples: Sequence[Failure]
) -> str:
    if kind == ThemeKind.OTHER:
        return "Other"
    if kind == ThemeKind.ERROR:
        return f"No answer: {error_code}" if error_code else "No answer"
    if words:
        return ", ".join(words)
    return shortened(examples[0].trace.question)[:LONGEST_NAME] if examples else "No name"
