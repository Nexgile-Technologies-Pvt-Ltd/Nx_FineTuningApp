"""Legal holds: by project, by document, or by person (ADM-10).

- A project: everything in it.
- A document: this document, in all its versions, and the project around it.
- A person: whatever the activity log says they made or changed, their entries in it, and the projects in
  which they worked.

A hold ends only when a person ends it, and still protects for some days after that.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Projects,
    Stage,
    StageStatus,
)
from nx_engine.contracts.security import (
    AuditCategory,
    DataKind,
    StoredItem,
    UnderHoldError,
)
from nx_engine.contracts.sources import DocumentFilter, Sources
from nx_engine.core import registry
from nx_engine.core.errors import InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.models import AuditRow, HoldRow, PersonRow, Sessions
from nx_engine.modules.security.retention.guard import (
    DOCUMENT,
    PERSON,
    PROJECT,
    WAIT,
    Protected,
    did,
    protected,
)

_SAYS = "A legal hold protects {what}, so nobody can delete it."


class HoldNotFoundError(NotFoundError):
    code = "security.hold_not_found"

    def __init__(self) -> None:
        super().__init__("This hold does not exist.", next_step="Load the page again.")


class HoldNotPossibleError(InvalidError):
    code = "security.hold_not_valid"

    def __init__(self, detail: str) -> None:
        super().__init__(detail, next_step="Choose something else.")


@dataclass(frozen=True, slots=True, kw_only=True)
class Hold:
    id: str
    kind: str
    object_id: str
    object_name: str
    project_id: str | None
    why: str
    made_at: datetime
    made_by: str
    ended_at: datetime | None
    ended_by: str | None
    ended_why: str | None

    @property
    def protects_until(self) -> datetime | None:
        """None: until somebody ends it."""
        return self.ended_at + WAIT if self.ended_at else None


class Holds:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        alerts: Alerts,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._alerts = alerts
        self._now = now

    # -- the list ----------------------------------------------------------------------- #

    def all(self) -> list[Hold]:
        """Those that protect something today come first, then the newest."""
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(HoldRow).order_by(HoldRow.made_at.desc()))
            found = [_hold(row) for row in rows]
        now = self._now()
        return sorted(found, key=lambda it: bool(it.protects_until and it.protects_until <= now))

    def add(self, kind: str, object_id: str, why: str) -> Hold:
        name, project_id = self._find(kind, object_id)
        with self._sessions.session() as session:
            same = sa.select(HoldRow).where(
                HoldRow.kind == kind, HoldRow.object_id == object_id, HoldRow.ended_at.is_(None)
            )
            if session.scalars(same).first() is not None:
                raise HoldNotPossibleError(f"“{name}” is under a hold already.")
            row = HoldRow(
                id=new_id(), kind=kind, object_id=object_id, object_name=name, project_id=project_id,
                why=why, made_at=self._now(), made_by=who.current().name,
            )  # fmt: skip
            session.add(row)
            session.flush()
            self._record(session, "security.hold_added", row)
            return _hold(row)

    def end(self, hold_id: str, why: str) -> Hold:
        """It still protects for a week, and an alert goes out, so that somebody can object."""
        who.not_in_an_emergency()
        with self._sessions.session() as session:
            row = session.get(HoldRow, hold_id)
            if row is None:
                raise HoldNotFoundError
            if row.ended_at is not None:
                return _hold(row)
            row.ended_at, row.ended_by, row.ended_why = self._now(), who.current().name, why
            self._record(session, "security.hold_ended", row)
            until = row.ended_at + WAIT
            self._alerts.add(
                session,
                "security.hold_ended",
                row.id,
                f"{row.ended_by} ended the legal hold on “{row.object_name}”. It still protects "
                f"until {until:%d %B %Y, %H:%M} UTC. Reason: {why}",
            )
            return _hold(row)

    def documents(self, project_id: str, text: str) -> Sequence[tuple[str, str]]:
        """The IDs and paths of documents with this text in their name, to choose one for a hold."""
        wanted = DocumentFilter(project_id=project_id, states=(), name_contains=text or None)
        found = registry.get(Sources).list_documents(wanted, limit=20)
        return [(it.id, it.path) for it in found.items]

    def _find(self, kind: str, object_id: str) -> tuple[str, str | None]:
        if kind == PROJECT:
            return registry.get(Projects).get(object_id).name, object_id
        if kind == DOCUMENT:
            document = registry.get(Sources).get_document(object_id)
            return document.name, document.project_id
        if not who.on_server():
            raise HoldNotPossibleError(
                "One person works here, without a login. A hold on a project protects the same."
            )
        with self._sessions.read_session() as session:
            person = session.get(PersonRow, object_id)
        if person is None:
            raise HoldNotPossibleError("This person does not exist.")
        return person.name, None

    def _record(self, session: Session, action: str, row: HoldRow) -> None:
        self._audit.record(
            action, "hold", row.id,
            {"kind": row.kind, "of_id": row.object_id, "name": row.object_name[:200],
             "why": (row.ended_why or row.why)[:200]},
            category=AuditCategory.SECURITY, project_id=row.project_id, session=session,
        )  # fmt: skip

    # -- what they protect ----------------------------------------------------------------- #

    def protected(self) -> Protected:
        with self._sessions.read_session() as session:
            return protected(session.connection(), self._now())

    def held_among(self, items: Iterable[StoredItem]) -> set[str]:
        """The IDs of those that a hold protects."""
        asked = list(items)
        with self._sessions.read_session() as session:
            holds = protected(session.connection(), self._now())
            if not holds or not asked:
                return set()
            theirs = set[str]()
            if holds.people:
                query = sa.select(AuditRow.object_id).where(
                    AuditRow.object_id.in_([it.id for it in asked]),
                    AuditRow.actor_id.in_(holds.people),
                )
                theirs = set(session.scalars(query))
        return {
            it.id
            for it in asked
            if it.id in theirs
            or it.project_id in holds.projects
            or (it.kind is DataKind.DOCUMENT and it.id in holds.documents)
        }

    def held_projects(self) -> frozenset[str]:
        with self._sessions.read_session() as session:
            holds = protected(session.connection(), self._now())
            worked = set[str | None]()
            if holds.people:
                query = sa.select(AuditRow.project_id).where(AuditRow.actor_id.in_(holds.people))
                worked = set(session.scalars(query.distinct()))
        found = {*holds.projects, *holds.projects_of_documents, *worked}
        return frozenset(it for it in found if it)

    def refuse_held(self, *, project_id: str | None = None, object_id: str | None = None) -> None:
        with self._sessions.read_session() as session:
            holds = protected(session.connection(), self._now())
            if not holds:
                return
            if project_id in holds.projects or object_id in holds.projects:
                raise UnderHoldError(_SAYS.format(what="this project"))
            if object_id is not None:
                is_held = object_id in holds.documents or self._did(
                    session, holds, AuditRow.object_id == object_id
                )
            else:
                is_held = project_id in holds.projects_of_documents or self._did(
                    session, holds, AuditRow.project_id == project_id
                )
        if is_held:
            what = "this" if object_id is not None else "something in this project"
            raise UnderHoldError(_SAYS.format(what=what))

    @staticmethod
    def _did(session: Session, holds: Protected, *what: Any) -> bool:
        return bool(holds.people and session.scalar(sa.select(did(holds.people, *what))))

    def first_entry_held(self) -> int | None:
        """The oldest entry of the activity log that a hold protects."""
        with self._sessions.read_session() as session:
            holds = protected(session.connection(), self._now())
            if not holds:
                return None
            about = [*holds.projects, *holds.documents, *holds.people]
            ours = sa.or_(
                AuditRow.project_id.in_(holds.projects),
                AuditRow.object_id.in_(about),
                AuditRow.actor_id.in_(holds.people),
            )
            return session.scalar(sa.select(sa.func.min(AuditRow.number)).where(ours))


class Blocks:
    """Tells `projects` before anything is deleted, so that no project is deleted by half."""

    module = "security"
    stages: Sequence[Stage] = ()

    def __init__(self, holds: Holds, forget_project: Callable[[str], None]) -> None:
        self._holds = holds
        self._forget_project = forget_project

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        raise LookupError(f"`security` has no part in the stage {stage}.")

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return self.project_blockers(registry.get(Projects).get_line(line_id).project_id, action)

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return ()

    def delete_line(self, line_id: str) -> None:
        """Nothing here belongs to a line."""

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        if action is not LineAction.DELETE:
            return ()
        try:
            self._holds.refuse_held(project_id=project_id)
        except UnderHoldError as error:
            return [LineBlocker(reason=error.detail, next_step=error.next_step)]
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        return ()

    def delete_project(self, project_id: str) -> None:
        self._forget_project(project_id)


def _hold(row: HoldRow) -> Hold:
    return Hold(**{name: getattr(row, name) for name in Hold.__dataclass_fields__})


__all__ = ["DOCUMENT", "PERSON", "PROJECT", "WAIT", "Blocks", "Hold", "HoldNotFoundError", "Holds"]
