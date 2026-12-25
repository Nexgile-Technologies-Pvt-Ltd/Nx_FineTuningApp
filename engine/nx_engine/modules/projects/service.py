"""Projects, model lines and the run log."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import (
    Budget,
    BuildParticipant,
    InUseError,
    LineAction,
    LineArchivedError,
    LineBlocker,
    LineEvent,
    LineHolding,
    LineNotFoundError,
    LineParticipant,
    LogEntry,
    LostItem,
    ModelLine,
    NameTakenError,
    Outcome,
    Participant,
    Project,
    ProjectNotFoundError,
    ProjectParticipant,
    Projects,
    ProjectsError,
    RowScope,
    Stage,
    StepParticipant,
    Trigger,
    TriggerKind,
    WrongNameError,
)
from nx_engine.contracts.security import Audit, AuditResult
from nx_engine.core import db, events, registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from . import (
    lengths,  # noqa: F401 - a job finds its handler through this file
    losses,
    names,
    pipeline,
    run_log,
)
from .messages import service as messages
from .models import LineRow, LogRow, ProjectRow, RunRow

log = logging.getLogger(__name__)


STAGES = list(Stage)

LOGGED = "projects.run_logged"
"""Data: `line_id`, `project_id`, `stage`, `outcome`, `run_id`."""
CHANGED = "projects.changed"
"""A project or a line was added, changed, archived or deleted. Data: `project_id`, `line_id`, `action`."""


class DataFolderError(ProjectsError):
    code = "projects.data_folder_not_valid"
    status = 422
    next_step = "Copy the full path of a folder on this computer, or leave the field empty."


class DeletionFailedError(ProjectsError):
    code = "projects.deletion_not_finished"
    status = 500
    next_step = "Try to delete it again. What is already deleted does no harm."


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectDraft:
    """What a user can fill in."""

    name: str
    business_unit: str
    owner_name: str
    cost_centre: str | None = None
    budget: Budget | None = None
    data_folder: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LineDraft:
    name: str
    task_description: str
    owner_name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Loss:
    """What happens when a line or a project is deleted."""

    blockers: Sequence[LineBlocker]
    holdings: Sequence[LineHolding]


def create() -> ProjectsService:
    return ProjectsService(audit=lambda: registry.get(Audit))


_session: str | None = None


def start() -> None:
    """Runs when a workspace opens."""
    global _session
    _session = run_log.app_opened()
    messages.start()


def stop() -> None:
    """Runs before a workspace closes."""
    global _session
    messages.stop()
    if _session is not None:
        run_log.app_closes(_session)
        _session = None


class ProjectsService:
    """The class behind the contract `Projects`. The screens use the other methods too."""

    def __init__(self, *, audit: Callable[[], Audit]) -> None:
        self._audit = audit
        self._participants: dict[str, Participant] = {}
        self._lock = threading.Lock()

    # --- What other modules call ---------------------------------------------------------------

    def get(self, project_id: str) -> Project:
        with db.read_session() as session:
            return _project(_project_row(session, project_id))

    def get_line(self, line_id: str) -> ModelLine:
        with db.read_session() as session:
            return _line(_line_row(session, line_id))

    def list_projects(self, *, include_archived: bool = False) -> list[Project]:
        query = select(ProjectRow).order_by(ProjectRow.id)
        if not include_archived:
            query = query.where(ProjectRow.archived_at.is_(None))
        with db.read_session() as session:
            return [_project(row) for row in session.scalars(query)]

    def list_lines(self, project_id: str, *, include_archived: bool = False) -> list[ModelLine]:
        with db.read_session() as session:
            _project_row(session, project_id)
            query = select(LineRow).where(LineRow.project_id == project_id).order_by(LineRow.id)
            if not include_archived:
                query = query.where(LineRow.archived_at.is_(None))
            return [_line(row) for row in session.scalars(query)]

    def require_writable(self, line_id: str) -> ModelLine:
        with db.read_session() as session:
            line = _line_row(session, line_id)
            _refuse_archived(line, _project_row(session, line.project_id))
            return _line(line)

    def log(self, line_id: str, event: LineEvent) -> LogEntry:
        with db.session() as session:
            line = _line_row(session, line_id)
            row = run_log.add(session, line, event)
            # The line has reached a stage as soon as work in it has started. It never goes
            # back: training again does not undo that a version is live.
            works = event.outcome in (Outcome.STARTED, Outcome.SUCCEEDED)
            if works and STAGES.index(event.stage) > STAGES.index(Stage(line.stage)):
                line.stage = event.stage.value
                line.updated_at = utc_now()
            entry = _entry(row)
            events.publish(
                LOGGED,
                {
                    "line_id": line.id,
                    "project_id": line.project_id,
                    "stage": event.stage.value,
                    "outcome": event.outcome.value,
                    "run_id": event.run_id,
                },
            )
        return entry

    def register(self, participant: Participant) -> None:
        with self._lock:
            self._participants[participant.module] = participant

    # --- Projects ------------------------------------------------------------------------------

    def page_of_projects(
        self, page: PageRequest, *, include_archived: bool = False
    ) -> Page[Project]:
        query = select(ProjectRow)
        if not include_archived:
            query = query.where(ProjectRow.archived_at.is_(None))
        with db.read_session() as session:
            rows = db.paginate(session, query, page, key=ProjectRow.id, newest_first=True)
        return Page(items=[_project(row) for row in rows.items], next_cursor=rows.next_cursor)

    def create_project(self, draft: ProjectDraft, *, is_sample: bool = False) -> Project:
        now = utc_now()
        values = _project_values(draft)
        with db.session() as session:
            _refuse_project_name(session, values["name"])
            row = ProjectRow(
                id=new_id(), is_sample=is_sample, created_at=now, updated_at=now, **values
            )
            session.add(row)
            self._record(
                session, "project_created", row, {"name": row.name, "is_sample": is_sample}
            )
            return _project(row)

    def change_project(self, project_id: str, draft: ProjectDraft) -> Project:
        values = _project_values(draft)
        with db.session() as session:
            row = _project_row(session, project_id)
            if row.archived_at is not None:
                raise LineArchivedError(
                    f"The project “{row.name}” is archived, so it is read-only.",
                    next_step="Restore the project first, then try again.",
                )
            _refuse_project_name(session, values["name"], but=row.id)
            changed = _apply(row, values)
            if changed:
                self._record(session, "project_changed", row, {"changed": ", ".join(changed)})
            return _project(row)

    def archive_project(self, project_id: str) -> Project:
        project = self.get(project_id)
        if project.is_archived:
            return project
        _refuse_blocked(
            self.project_loss(project_id, LineAction.ARCHIVE).blockers, project.name, "archived"
        )
        with db.session() as session:
            row = _project_row(session, project_id)
            row.archived_at = row.updated_at = utc_now()
            self._record(session, "project_archived", row)
            return _project(row)

    def restore_project(self, project_id: str) -> Project:
        with db.session() as session:
            row = _project_row(session, project_id)
            if row.archived_at is not None:
                row.archived_at = None
                row.updated_at = utc_now()
                self._record(session, "project_restored", row)
            return _project(row)

    def project_loss(self, project_id: str, action: LineAction = LineAction.DELETE) -> Loss:
        """Ask every module what stands in the way, and what would be deleted."""
        lines = self.list_lines(project_id, include_archived=True)
        blockers: list[LineBlocker] = []
        holdings: list[LineHolding] = []
        if lines:
            holdings.append(LineHolding(kind="model lines", count=len(lines)))
        for line in lines:
            loss = self.line_loss(line.id, action)
            blockers += loss.blockers
            holdings += loss.holdings
        for one in self._of_projects():
            loss = _ask(
                one.module,
                partial(one.project_blockers, project_id, action),
                partial(one.project_holdings, project_id),
            )
            blockers += loss.blockers
            holdings += loss.holdings
        return Loss(blockers=blockers, holdings=_add_up(holdings))

    def delete_project(self, project_id: str, *, confirm_name: str) -> None:
        project = self.get(project_id)
        _refuse_wrong_name(project.name, confirm_name)
        _refuse_blocked(self.project_loss(project_id).blockers, project.name, "deleted")
        for line in self.list_lines(project_id, include_archived=True):
            self._delete_line(line)
        for participant in self._of_projects():
            self._let_delete(participant.module, participant.delete_project, project_id, project)
        with db.session() as session:
            row = _project_row(session, project_id)
            self._record(session, "project_deleted", row, {"name": row.name})
            session.delete(row)

    # --- Model lines ---------------------------------------------------------------------------

    def page_of_lines(
        self,
        project_id: str,
        page: PageRequest,
        *,
        include_archived: bool = False,
        text: str | None = None,
    ) -> Page[ModelLine]:
        """The lines of one project. `text` looks in the name and in the task."""
        query = select(LineRow).where(LineRow.project_id == project_id)
        if not include_archived:
            query = query.where(LineRow.archived_at.is_(None))
        if text and text.strip():
            query = query.where(
                LineRow.name_key.contains(names.key_of(text.strip()), autoescape=True)
                | LineRow.task_description.icontains(text.strip(), autoescape=True)
            )
        with db.read_session() as session:
            _project_row(session, project_id)
            rows = db.paginate(session, query, page, key=LineRow.id, newest_first=True)
        return Page(items=[_line(row) for row in rows.items], next_cursor=rows.next_cursor)

    def create_line(self, project_id: str, draft: LineDraft) -> ModelLine:
        now = utc_now()
        values = _line_values(draft)
        with db.session() as session:
            project = _project_row(session, project_id)
            if project.archived_at is not None:
                raise LineArchivedError(
                    f"The project “{project.name}” is archived, so it takes no new model lines.",
                    next_step="Restore the project first, then try again.",
                )
            _refuse_line_name(session, project_id, values["name"])
            row = LineRow(
                id=new_id(),
                project_id=project_id,
                stage=Stage.CONNECT.value,
                created_at=now,
                updated_at=now,
                **values,
            )
            session.add(row)
            self._record(session, "line_created", row, {"name": row.name})
            return _line(row)

    def change_line(self, line_id: str, draft: LineDraft) -> ModelLine:
        values = _line_values(draft)
        with db.session() as session:
            row = _line_row(session, line_id)
            _refuse_archived(row, _project_row(session, row.project_id))
            _refuse_line_name(session, row.project_id, values["name"], but=row.id)
            changed = _apply(row, values)
            if changed:
                self._record(session, "line_changed", row, {"changed": ", ".join(changed)})
            return _line(row)

    def archive_line(self, line_id: str) -> ModelLine:
        line = self.get_line(line_id)
        if line.is_archived:
            return line
        _refuse_blocked(self.line_loss(line_id, LineAction.ARCHIVE).blockers, line.name, "archived")
        with db.session() as session:
            row = _line_row(session, line_id)
            row.archived_at = row.updated_at = utc_now()
            self._record(session, "line_archived", row)
            return _line(row)

    def restore_line(self, line_id: str) -> ModelLine:
        with db.session() as session:
            row = _line_row(session, line_id)
            if row.archived_at is not None:
                row.archived_at = None
                row.updated_at = utc_now()
                self._record(session, "line_restored", row)
            return _line(row)

    def line_loss(self, line_id: str, action: LineAction = LineAction.DELETE) -> Loss:
        """Ask every module what stands in the way, and what would be deleted."""
        with db.read_session() as session:
            _line_row(session, line_id)
            entries = session.query(LogRow).where(LogRow.line_id == line_id).count()
        blockers: list[LineBlocker] = []
        holdings: list[LineHolding] = []
        for one in self._of_lines():
            loss = _ask(
                one.module,
                partial(one.blockers, line_id, action),
                partial(one.holdings, line_id),
            )
            blockers += loss.blockers
            holdings += loss.holdings
        if entries:
            holdings.append(LineHolding(kind="entries of the run log", count=entries))
        return Loss(blockers=blockers, holdings=_add_up(holdings))

    def delete_line(self, line_id: str, *, confirm_name: str) -> None:
        line = self.get_line(line_id)
        _refuse_wrong_name(line.name, confirm_name)
        _refuse_blocked(self.line_loss(line_id).blockers, line.name, "deleted")
        self._delete_line(line)

    def _delete_line(self, line: ModelLine) -> None:
        for participant in self._of_lines():
            self._let_delete(participant.module, participant.delete_line, line.id, line)
        with db.session() as session:
            row = _line_row(session, line.id)
            self._record(session, "line_deleted", row, {"name": row.name})
            session.delete(row)

    def _let_delete(
        self, module: str, delete: Callable[[str], None], item_id: str, item: Project | ModelLine
    ) -> None:
        """Let one module delete its part. The line itself goes last, so a failure can be repeated."""
        try:
            delete(item_id)
        except Exception as error:
            log.exception("The part `%s` could not delete its data of %s.", module, item_id)
            kind = "project" if isinstance(item, Project) else "line"
            self._audit().record(
                f"projects.{kind}_deleted",
                kind,
                item_id,
                {"stopped_at": module},
                result=AuditResult.FAILED,
                project_id=item.id if isinstance(item, Project) else item.project_id,
            )
            reason = getattr(error, "detail", None) or "The reason is in the log of the engine."
            raise DeletionFailedError(
                f"“{item.name}” is only partly deleted. The part “{module}” could not finish. {reason}"
            ) from error

    # --- How far a line is ---------------------------------------------------------------------

    def pipeline(
        self, line_id: str, said: Mapping[Stage, datetime] | None = None
    ) -> list[pipeline.StageReport]:
        """The eight stages, as their modules see them now. `said` is for the guide."""
        self.get_line(line_id)
        return pipeline.report(line_id, self._of_lines(), said)

    def row_steps(self, line_id: str, version_id: str | None) -> losses.Funnel:
        """The way from documents to approved rows, as the modules count it now."""
        return losses.count(self._scope(line_id, version_id), self._of_steps())

    def lost_items(
        self, line_id: str, version_id: str | None, wanted: losses.Wanted, page: PageRequest
    ) -> Page[LostItem]:
        """The items that one step left out for one reason."""
        return losses.items(self._scope(line_id, version_id), self._of_steps(), wanted, page)

    def _scope(self, line_id: str, version_id: str | None) -> RowScope:
        line = self.get_line(line_id)
        return RowScope(project_id=line.project_id, line_id=line.id, version_id=version_id)

    def runs(self, line_id: str, page: PageRequest, wanted: run_log.RunFilter) -> Page[RunRow]:
        """The run log, newest first."""
        self.get_line(line_id)
        return run_log.runs(line_id, page, wanted)

    def run_entries(self, line_id: str, run: str) -> list[LogEntry]:
        """Everything that was logged about one run, oldest first."""
        self.get_line(line_id)
        return [_entry(row) for row in run_log.entries(line_id, run)]

    # --- Helpers -------------------------------------------------------------------------------

    def participants(self) -> list[Participant]:
        with self._lock:
            return list(self._participants.values())

    def _of_lines(self) -> list[LineParticipant]:
        return [one for one in self.participants() if isinstance(one, LineParticipant)]

    def _of_projects(self) -> list[ProjectParticipant]:
        return [one for one in self.participants() if isinstance(one, ProjectParticipant)]

    def _of_steps(self) -> list[StepParticipant]:
        return [one for one in self.participants() if isinstance(one, StepParticipant)]

    def builders(self) -> list[BuildParticipant]:
        """The modules that make smaller builds of a version."""
        return [one for one in self.participants() if isinstance(one, BuildParticipant)]

    def _record(
        self,
        session: Session,
        action: str,
        row: ProjectRow | LineRow,
        details: dict[str, str | int | bool | None] | None = None,
    ) -> None:
        is_line = isinstance(row, LineRow)
        self._audit().record(
            f"projects.{action}",
            "line" if is_line else "project",
            row.id,
            details,
            project_id=row.project_id if isinstance(row, LineRow) else row.id,
            session=session,
        )
        project_id = row.project_id if isinstance(row, LineRow) else row.id
        line_id = row.id if is_line else None
        events.publish(CHANGED, {"project_id": project_id, "line_id": line_id, "action": action})


# --- Rows to data ----------------------------------------------------------------------------------


def _project_row(session: Session, project_id: str) -> ProjectRow:
    row = session.get(ProjectRow, project_id)
    if row is None:
        raise ProjectNotFoundError(
            f"There is no project with the ID {project_id}. It may have been deleted."
        )
    return row


def _line_row(session: Session, line_id: str) -> LineRow:
    row = session.get(LineRow, line_id)
    if row is None:
        raise LineNotFoundError(
            f"There is no model line with the ID {line_id}. It may have been deleted."
        )
    return row


def _project(row: ProjectRow) -> Project:
    budget = None
    if row.budget_micros is not None and row.budget_currency is not None:
        budget = Budget(amount_micros=row.budget_micros, currency=row.budget_currency)
    return Project(
        id=row.id,
        name=row.name,
        business_unit=row.business_unit,
        owner_name=row.owner_name,
        cost_centre=row.cost_centre,
        budget=budget,
        data_folder=row.data_folder,
        created_at=row.created_at,
        updated_at=row.updated_at,
        archived_at=row.archived_at,
        is_sample=row.is_sample,
    )


def _line(row: LineRow) -> ModelLine:
    return ModelLine(
        id=row.id,
        project_id=row.project_id,
        name=row.name,
        task_description=row.task_description,
        owner_name=row.owner_name,
        stage=Stage(row.stage),
        created_at=row.created_at,
        updated_at=row.updated_at,
        archived_at=row.archived_at,
    )


def _entry(row: LogRow) -> LogEntry:
    event = LineEvent(
        stage=Stage(row.stage),
        summary=row.summary,
        trigger=Trigger(kind=TriggerKind(row.trigger_kind), name=row.trigger_name),
        outcome=Outcome(row.outcome),
        run_id=row.run_id,
        job_id=row.job_id,
        result_path=row.result_path,
        reason=row.reason,
        details=row.details,
        at=row.at,
    )
    return LogEntry(
        id=row.id, line_id=row.line_id, project_id=row.project_id, event=event, at=row.at
    )


def _project_values(draft: ProjectDraft) -> dict[str, Any]:
    name = names.tidy(draft.name)
    return {
        "name": name,
        "name_key": names.key_of(name),
        "business_unit": names.tidy(draft.business_unit),
        "owner_name": names.tidy(draft.owner_name),
        "cost_centre": (draft.cost_centre or "").strip() or None,
        "budget_micros": draft.budget.amount_micros if draft.budget else None,
        "budget_currency": draft.budget.currency if draft.budget else None,
        "data_folder": _folder(draft.data_folder),
    }


def _line_values(draft: LineDraft) -> dict[str, Any]:
    name = names.tidy(draft.name)
    return {
        "name": name,
        "name_key": names.key_of(name),
        "task_description": draft.task_description.strip(),
        "owner_name": names.tidy(draft.owner_name),
    }


def _folder(path: str | None) -> str | None:
    if not path or not path.strip():
        return None
    # Windows puts quotes around a path that is copied in the Explorer.
    folder = Path(path.strip().strip('"'))
    if not folder.is_absolute():
        raise DataFolderError("The data folder needs its full path.")
    try:
        there = folder.is_dir()
    except OSError:
        there = False
    if not there:
        raise DataFolderError("There is no folder with this path on this computer.")
    return str(folder)


def _apply(row: ProjectRow | LineRow, values: dict[str, Any]) -> list[str]:
    """Write the values that differ, and return their names."""
    changed = [name for name, value in values.items() if getattr(row, name) != value]
    for name in changed:
        setattr(row, name, values[name])
    if changed:
        row.updated_at = utc_now()
    return [name for name in changed if name != "name_key"]


def _add_up(holdings: Sequence[LineHolding]) -> list[LineHolding]:
    """One row for each kind, and nothing that is not there."""
    totals: dict[tuple[str, str | None], int] = {}
    for one in holdings:
        key = (one.kind, one.kept_because)
        totals[key] = totals.get(key, 0) + one.count
    return [
        LineHolding(kind=kind, count=count, kept_because=kept)
        for (kind, kept), count in totals.items()
        if count > 0
    ]


# --- Rules -----------------------------------------------------------------------------------------


def _refuse_archived(line: LineRow, project: ProjectRow) -> None:
    if line.archived_at is not None:
        raise LineArchivedError(f"The model line “{line.name}” is archived, so it is read-only.")
    if project.archived_at is not None:
        raise LineArchivedError(
            f"The project “{project.name}” is archived, so its model lines are read-only.",
            next_step="Restore the project first, then try again.",
        )


def _refuse_line_name(
    session: Session, project_id: str, name: str, *, but: str | None = None
) -> None:
    others = select(LineRow.name_key, LineRow.archived_at.is_not(None)).where(
        LineRow.project_id == project_id, LineRow.id != (but or "")
    )
    taken = {key: archived for key, archived in session.execute(others)}
    _refuse_taken(name, taken, "model line in this project")


def _refuse_project_name(session: Session, name: str, *, but: str | None = None) -> None:
    others = select(ProjectRow.name_key, ProjectRow.archived_at.is_not(None)).where(
        ProjectRow.id != (but or "")
    )
    taken = {key: archived for key, archived in session.execute(others)}
    _refuse_taken(name, taken, "project")


def _refuse_taken(name: str, taken: dict[str, bool], what: str) -> None:
    """`taken` holds the key of each name, and whether its owner is archived."""
    archived = taken.get(names.key_of(name))
    if archived is None:
        return
    raise NameTakenError(
        f"There already is {'an archived' if archived else 'a'} {what} with the name “{name}”.",
        next_step=f"Choose another name, for example “{names.suggest(name, taken)}”.",
    )


def _refuse_wrong_name(name: str, typed: str) -> None:
    if " ".join(typed.split()) != name:
        raise WrongNameError(f"This is not the name “{name}”.")


def _refuse_blocked(blockers: Sequence[LineBlocker], name: str, done: str) -> None:
    if not blockers:
        return
    first = blockers[0]
    more = f" {len(blockers) - 1} more things stand in the way." if len(blockers) > 1 else ""
    raise InUseError(
        f"“{name}” cannot be {done} now. {first.reason}{more}", next_step=first.next_step
    )


def _ask(
    module: str,
    blockers: Callable[[], Sequence[LineBlocker]],
    holdings: Callable[[], Sequence[LineHolding]],
) -> Loss:
    """A part that cannot answer may have something running, so that counts as a blocker."""
    try:
        return Loss(blockers=blockers(), holdings=holdings())
    except Exception:
        log.exception("The part `%s` could not say what it keeps or runs.", module)
        reason = f"The part “{module}” could not say whether something is running."
        blocker = LineBlocker(reason=reason, next_step="Restart the app, then try again.")
        return Loss(blockers=[blocker], holdings=[])


def current() -> ProjectsService:
    """The real module, for the routes."""
    service = registry.get(Projects)
    if not isinstance(service, ProjectsService):  # a stand-in in a test
        raise NotAvailableError(
            "Projects cannot be changed here.", next_step="Switch the module `projects` on."
        )
    return service
