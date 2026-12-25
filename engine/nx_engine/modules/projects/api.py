"""Routes of `projects`. The app adds `/api/v1/projects` in front of each path."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, Field

from nx_engine.contracts.projects import (
    Budget,
    LineAction,
    LogEntry,
    ModelLine,
    Outcome,
    Project,
    Stage,
    StageState,
    TriggerKind,
)
from nx_engine.core.types import ContractModel, Id, Money, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from . import (
    api_compare,
    api_data,
    api_guide,
    api_home,
    api_layers,
    api_messages,
    api_timeline,
)
from .models import RunRow
from .names import MAX_LENGTH
from .pipeline import StageReport
from .run_log import CLOSED_AT, CLOSED_AT_IS_KNOWN, RunFilter
from .service import LineDraft, Loss, ProjectDraft
from .service import current as _service

router = APIRouter()
# First, because `/{project_id}` below would take these paths too.
router.include_router(api_home.router)
router.include_router(api_data.router)
router.include_router(api_guide.router)
router.include_router(api_messages.router)
router.include_router(api_timeline.router)
router.include_router(api_compare.router)
router.include_router(api_layers.router)

Archived = Annotated[bool, Query(description="List archived ones too.")]
Name = Annotated[str, Field(description=f"At most {MAX_LENGTH} characters, in any language.")]


class ProjectInput(ContractModel):
    """What a user fills in for a project."""

    name: Name
    business_unit: Name
    owner_name: Name
    cost_centre: str | None = Field(default=None, max_length=200)
    budget: Money | None = None
    data_folder: str | None = Field(default=None, max_length=4000)


class ProjectView(ContractModel):
    """A project."""

    id: Id
    name: str
    business_unit: str
    owner_name: str
    cost_centre: str | None
    budget: Money | None
    data_folder: str | None
    is_sample: bool
    """True for the practice project. Everything in it is made up."""
    created_at: UtcDatetime
    updated_at: UtcDatetime
    archived_at: UtcDatetime | None


class LineInput(ContractModel):
    """What a user fills in for a model line."""

    name: Name
    task_description: str = Field(max_length=4000)
    owner_name: Name


class ModelLineView(ContractModel):
    """A model line: everything for one capability."""

    id: Id
    project_id: Id
    name: str
    task_description: str
    owner_name: str
    stage: Stage
    created_at: UtcDatetime
    updated_at: UtcDatetime
    archived_at: UtcDatetime | None
    read_only_reason: str | None
    """Set when nothing can be changed, because the line or its project is archived."""


class BlockerView(ContractModel):
    """A reason why it cannot be archived or deleted now."""

    reason: str
    next_step: str
    job_id: str | None


class HoldingView(ContractModel):
    """Something that a part of the app keeps for a line or a project."""

    kind: str
    count: int
    kept_because: str | None


class LossView(ContractModel):
    """What stands in the way, what will be deleted, and what stays."""

    blockers: list[BlockerView]
    deleted: list[HoldingView]
    kept: list[HoldingView]


class ActiveRunView(ContractModel):
    """Something that runs in a stage right now."""

    run_id: str
    name: str
    job_id: str | None
    started_at: UtcDatetime | None


class StageView(ContractModel):
    """One of the eight stages of a line."""

    stage: Stage
    number: int
    title: str
    state: StageState
    reported_state: StageState
    """What the module itself says. It differs only when an earlier stage has changed since."""
    reason: str
    next_step: str | None
    screen_path: str | None
    changed_at: UtcDatetime | None
    active_runs: list[ActiveRunView]


class PipelineView(ContractModel):
    """How far a line is."""

    line_id: Id
    reached: Stage
    """The furthest stage in which work has started."""
    stages: list[StageView]


class TriggerView(ContractModel):
    """What started a run."""

    kind: TriggerKind
    name: str


class LineRunView(ContractModel):
    """One row of the run log: a run, or a note."""

    id: Id
    stage: Stage
    summary: str
    trigger: TriggerView
    outcome: Outcome
    job_id: str | None
    result_path: str | None
    reason: str | None
    started_at: UtcDatetime
    ended_at: UtcDatetime | None


class RunEntryView(ContractModel):
    """One entry about a run."""

    id: Id
    summary: str
    outcome: Outcome
    reason: str | None
    at: UtcDatetime
    closed_from: UtcDatetime | None = None
    """Set when the entry says that the app was closed: since when."""
    closed_from_is_known: bool = True
    """False after a crash. Then `closed_from` is the last time that something is known of."""


# --- Model lines. These come first, because "lines" would also fit `{project_id}`. ---------------


@router.get("/lines/{line_id}")
def get_line(line_id: Id) -> ModelLineView:
    """Return one model line, archived or not."""
    return _line(_service().get_line(line_id))


@router.put("/lines/{line_id}", openapi_extra={"x-audit": ["projects.line_changed"]})
def change_line(line_id: Id, body: LineInput) -> ModelLineView:
    """Change the name, the task or the owner."""
    return _line(_service().change_line(line_id, _line_draft(body)))


@router.post("/lines/{line_id}/archive", openapi_extra={"x-audit": ["projects.line_archived"]})
def archive_line(line_id: Id) -> ModelLineView:
    """Make a line read-only. Refused while a job runs or an endpoint is live."""
    return _line(_service().archive_line(line_id))


@router.post("/lines/{line_id}/restore", openapi_extra={"x-audit": ["projects.line_restored"]})
def restore_line(line_id: Id) -> ModelLineView:
    """Make an archived line writable again."""
    return _line(_service().restore_line(line_id))


@router.get("/lines/{line_id}/loss")
def get_line_loss(line_id: Id, action: LineAction = LineAction.DELETE) -> LossView:
    """Say what stands in the way of deleting or archiving a line, and what would be lost."""
    return _loss(_service().line_loss(line_id, action))


@router.delete(
    "/lines/{line_id}", status_code=204, openapi_extra={"x-audit": ["projects.line_deleted"]}
)
def delete_line(line_id: Id, confirm_name: str) -> None:
    """Delete a line for good. `confirm_name` is the name that the user typed."""
    _service().delete_line(line_id, confirm_name=confirm_name)


@router.get("/lines/{line_id}/pipeline")
def get_pipeline(line_id: Id) -> PipelineView:
    """Say how far a line is. Each stage is asked from its own module, at this moment."""
    service = _service()
    line = service.get_line(line_id)
    stages = [_stage(number, one) for number, one in enumerate(service.pipeline(line_id), 1)]
    return PipelineView(line_id=line.id, reached=line.stage, stages=stages)


@router.get("/lines/{line_id}/runs")
def list_runs(
    line_id: Id,
    page: PageQuery,
    stage: Stage | None = None,
    outcome: Annotated[list[Outcome] | None, Query(description="One or more results.")] = None,
    trigger: TriggerKind | None = None,
    since: Annotated[AwareDatetime | None, Query(description="Started at or after this.")] = None,
    until: Annotated[AwareDatetime | None, Query(description="Started before this.")] = None,
) -> Page[LineRunView]:
    """List the run log of a line, newest first. A run is one row, from its start to its end."""
    wanted = RunFilter(
        stage=stage, outcomes=outcome or (), trigger=trigger, since=since, until=until
    )
    found = _service().runs(line_id, page, wanted)
    return Page(items=[_run(one) for one in found.items], next_cursor=found.next_cursor)


@router.get("/lines/{line_id}/runs/{run_id}/entries")
def list_run_entries(line_id: Id, run_id: Id) -> list[RunEntryView]:
    """List everything that was logged about one run, oldest first. `run_id` is the `id` in the list."""
    return [_entry(one) for one in _service().run_entries(line_id, run_id)]


# --- Projects --------------------------------------------------------------------------------------


@router.get("")
def list_projects(page: PageQuery, archived: Archived = False) -> Page[ProjectView]:
    """List the projects, newest first."""
    found = _service().page_of_projects(page, include_archived=archived)
    return Page(items=[_project(one) for one in found.items], next_cursor=found.next_cursor)


@router.post("", status_code=201, openapi_extra={"x-audit": ["projects.project_created"]})
def create_project(body: ProjectInput) -> ProjectView:
    """Create a project for a business unit."""
    return _project(_service().create_project(_project_draft(body)))


@router.get("/{project_id}")
def get_project(project_id: Id) -> ProjectView:
    """Return one project, archived or not."""
    return _project(_service().get(project_id))


@router.put("/{project_id}", openapi_extra={"x-audit": ["projects.project_changed"]})
def change_project(project_id: Id, body: ProjectInput) -> ProjectView:
    """Change a project."""
    return _project(_service().change_project(project_id, _project_draft(body)))


@router.post("/{project_id}/archive", openapi_extra={"x-audit": ["projects.project_archived"]})
def archive_project(project_id: Id) -> ProjectView:
    """Make a project and all its lines read-only."""
    return _project(_service().archive_project(project_id))


@router.post("/{project_id}/restore", openapi_extra={"x-audit": ["projects.project_restored"]})
def restore_project(project_id: Id) -> ProjectView:
    """Make an archived project writable again. Lines that were archived on their own stay so."""
    return _project(_service().restore_project(project_id))


@router.get("/{project_id}/loss")
def get_project_loss(project_id: Id, action: LineAction = LineAction.DELETE) -> LossView:
    """Say what stands in the way of deleting or archiving a project, and what would be lost."""
    return _loss(_service().project_loss(project_id, action))


@router.delete(
    "/{project_id}", status_code=204, openapi_extra={"x-audit": ["projects.project_deleted"]}
)
def delete_project(project_id: Id, confirm_name: str) -> None:
    """Delete a project with all its lines for good. `confirm_name` is the name that the user typed."""
    _service().delete_project(project_id, confirm_name=confirm_name)


@router.get("/{project_id}/lines")
def list_lines(
    project_id: Id, page: PageQuery, archived: Archived = False, text: str | None = None
) -> Page[ModelLineView]:
    """List the model lines of one project, newest first. `text` looks in names and tasks."""
    project = _service().get(project_id)
    found = _service().page_of_lines(project_id, page, include_archived=archived, text=text)
    return Page(items=[_line(one, project) for one in found.items], next_cursor=found.next_cursor)


@router.post(
    "/{project_id}/lines", status_code=201, openapi_extra={"x-audit": ["projects.line_created"]}
)
def create_line(project_id: Id, body: LineInput) -> ModelLineView:
    """Create a model line for one capability."""
    return _line(_service().create_line(project_id, _line_draft(body)))


# --- Data to views ---------------------------------------------------------------------------------


def _project_draft(body: ProjectInput) -> ProjectDraft:
    budget = None
    if body.budget is not None:
        budget = Budget(amount_micros=body.budget.amount_micros, currency=body.budget.currency)
    return ProjectDraft(
        name=body.name,
        business_unit=body.business_unit,
        owner_name=body.owner_name,
        cost_centre=body.cost_centre,
        budget=budget,
        data_folder=body.data_folder,
    )


def _line_draft(body: LineInput) -> LineDraft:
    return LineDraft(
        name=body.name, task_description=body.task_description, owner_name=body.owner_name
    )


def _project(project: Project) -> ProjectView:
    budget = None
    if project.budget is not None:
        budget = Money(amount_micros=project.budget.amount_micros, currency=project.budget.currency)
    return ProjectView(
        id=project.id,
        name=project.name,
        business_unit=project.business_unit,
        owner_name=project.owner_name,
        cost_centre=project.cost_centre,
        budget=budget,
        data_folder=project.data_folder,
        is_sample=project.is_sample,
        created_at=project.created_at,
        updated_at=project.updated_at,
        archived_at=project.archived_at,
    )


def _line(line: ModelLine, project: Project | None = None) -> ModelLineView:
    project = project or _service().get(line.project_id)
    reason = None
    if line.is_archived:
        reason = "This model line is archived. Restore it to change something."
    elif project.is_archived:
        reason = (
            f"The project “{project.name}” is archived. Restore the project to change something."
        )
    return ModelLineView(
        id=line.id,
        project_id=line.project_id,
        name=line.name,
        task_description=line.task_description,
        owner_name=line.owner_name,
        stage=line.stage,
        created_at=line.created_at,
        updated_at=line.updated_at,
        archived_at=line.archived_at,
        read_only_reason=reason,
    )


def _stage(number: int, report: StageReport) -> StageView:
    status = report.status
    return StageView(
        stage=status.stage,
        number=number,
        title=report.title,
        state=status.state,
        reported_state=report.reported,
        reason=status.reason,
        next_step=status.next_step,
        screen_path=status.screen_path,
        changed_at=status.changed_at,
        active_runs=[
            ActiveRunView(
                run_id=run.run_id, name=run.name, job_id=run.job_id, started_at=run.started_at
            )
            for run in status.active_runs
        ],
    )


def _run(row: RunRow) -> LineRunView:
    return LineRunView(
        id=row.id,
        stage=Stage(row.stage),
        summary=row.summary,
        trigger=TriggerView(kind=TriggerKind(row.trigger_kind), name=row.trigger_name),
        outcome=Outcome(row.outcome),
        job_id=row.job_id,
        result_path=row.result_path,
        reason=row.reason,
        started_at=row.started_at,
        ended_at=row.ended_at,
    )


def _entry(entry: LogEntry) -> RunEntryView:
    event = entry.event
    closed = event.details.get(CLOSED_AT)
    return RunEntryView(
        id=entry.id,
        summary=event.summary,
        outcome=event.outcome,
        reason=event.reason,
        at=entry.at,
        closed_from=datetime.fromisoformat(closed) if isinstance(closed, str) else None,
        closed_from_is_known=event.details.get(CLOSED_AT_IS_KNOWN) is not False,
    )


def _loss(loss: Loss) -> LossView:
    holdings = [
        HoldingView(kind=one.kind, count=one.count, kept_because=one.kept_because)
        for one in loss.holdings
    ]
    return LossView(
        blockers=[
            BlockerView(reason=one.reason, next_step=one.next_step, job_id=one.job_id)
            for one in loss.blockers
        ],
        deleted=[one for one in holdings if one.kept_because is None],
        kept=[one for one in holdings if one.kept_because is not None],
    )
