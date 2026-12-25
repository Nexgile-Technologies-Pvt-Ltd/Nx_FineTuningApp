"""Somebody else may approve while the approver of a project is away (REG-5).

A stand-in has the right to decide at the gates of one project, until a day. Everything else
stays as it is: nobody approves their own work, also not as a stand-in.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Select, select

from nx_engine.contracts.registry import GateRefusedError
from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    Identity,
    Right,
    RightRequiredError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.registry.models import StandInRow
from nx_engine.modules.registry.ports import Clock, OpenSession, People, one_line

LONGEST_DAYS = 90
"""A stand-in for longer than this should get the role (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StandIn:
    id: str
    project_id: str
    person: Actor
    until: datetime
    reason: str
    named_by: Actor
    named_at: datetime
    ended_by: str | None
    ended_at: datetime | None


class StandIns:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        audit: Audit,
        identity: Identity,
        people: People,
        is_team: Callable[[], bool],
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._audit = audit
        self._identity = identity
        self._people = people
        self._is_team = is_team
        self._clock = clock

    def can_name(self, project_id: str) -> bool:
        """An approver before they go away, or an admin when the approver is gone already."""
        return self._is_team() and any(
            self._identity.can(right, project_id) for right in (Right.APPROVE, Right.MANAGE)
        )

    def name(self, project_id: str, person_id: str, *, until: datetime, reason: str) -> StandIn:
        self._check_right(project_id)
        person = self._people.find(person_id, project_id)
        if person is None:
            raise GateRefusedError(
                "This person has not signed in yet, or has no role in this project.",
                next_step="Ask them to sign in once, then try again.",
            )
        name = person.actor.name
        if person.is_shared:
            raise GateRefusedError(
                f"{name} is an account that several people use, so it cannot approve.",
                next_step="Choose somebody who has their own account.",
            )
        if Right.APPROVE in person.rights:
            raise GateRefusedError(
                f"{name} may approve in this project already.", next_step="Ask them to decide."
            )
        now = self._clock()
        if not now < until <= now + timedelta(days=LONGEST_DAYS):
            raise GateRefusedError(
                f"The last day has to be within the next {LONGEST_DAYS} days.",
                next_step="Choose an earlier day. For longer, give them the role Approver.",
            )
        if not reason.strip():
            raise GateRefusedError(
                "Naming a stand-in needs a reason.", next_step="Write for whom, and why."
            )
        by = self._identity.current()
        with self._session() as session:
            for old in session.scalars(self._now(project_id, now, person_id)):
                old.ended_at, old.ended_by = now, by.name
            row = StandInRow(
                id=new_id(),
                project_id=project_id,
                person_id=person_id,
                person_name=name,
                until=until,
                reason=reason.strip(),
                named_by_kind=by.kind,
                named_by_name=by.name,
                named_by_id=by.id,
                named_at=now,
            )
            session.add(row)
            self._audit.record(
                "registry.stand_in_named",
                "stand_in",
                row.id,
                {
                    "person_id": person_id,
                    "person": one_line(name),
                    "until": until.isoformat(),
                    "reason": one_line(reason),
                },
                project_id=project_id,
                category=AuditCategory.SECURITY,
                actor=by,
                session=session,
            )
            return _stand_in(row)

    def end(self, project_id: str, stand_in_id: str) -> None:
        self._check_right(project_id)
        now = self._clock()
        by = self._identity.current()
        with self._session() as session:
            row = session.get(StandInRow, stand_in_id, with_for_update=True)
            if row is None or row.project_id != project_id:
                raise GateRefusedError(
                    "This stand-in does not exist.", next_step="Load the page again."
                )
            if row.ended_at is not None or row.until <= now:
                return
            row.ended_at, row.ended_by = now, by.name
            self._audit.record(
                "registry.stand_in_ended",
                "stand_in",
                row.id,
                {"person_id": row.person_id, "person": one_line(row.person_name)},
                project_id=project_id,
                category=AuditCategory.SECURITY,
                actor=by,
                session=session,
            )

    def in_force(self, project_id: str) -> tuple[StandIn, ...]:
        with self._read() as session:
            rows = session.scalars(self._now(project_id, self._clock()))
            return tuple(_stand_in(row) for row in rows)

    def find(self, project_id: str, person_id: str) -> StandIn | None:
        return next((it for it in self.in_force(project_id) if it.person.id == person_id), None)

    def _now(
        self, project_id: str, now: datetime, person_id: str | None = None
    ) -> Select[StandInRow]:
        query = select(StandInRow).where(
            StandInRow.project_id == project_id,
            StandInRow.ended_at.is_(None),
            StandInRow.until > now,
        )
        if person_id is not None:
            query = query.where(StandInRow.person_id == person_id)
        return query.order_by(StandInRow.until, StandInRow.id)

    def _check_right(self, project_id: str) -> None:
        if not self._is_team():
            raise GateRefusedError(
                "In the desktop app one person decides, so nobody can stand in.",
                next_step="Use the team server to work with several people.",
            )
        if not self.can_name(project_id):
            raise RightRequiredError(
                "Only an approver of this project or an admin can name somebody who stands in."
            )


def _stand_in(row: StandInRow) -> StandIn:
    return StandIn(
        id=row.id,
        project_id=row.project_id,
        person=Actor(kind=ActorKind.USER, name=row.person_name, id=row.person_id),
        until=row.until,
        reason=row.reason,
        named_by=Actor(
            kind=ActorKind(row.named_by_kind), name=row.named_by_name, id=row.named_by_id
        ),
        named_at=row.named_at,
        ended_by=row.ended_by,
        ended_at=row.ended_at,
    )
