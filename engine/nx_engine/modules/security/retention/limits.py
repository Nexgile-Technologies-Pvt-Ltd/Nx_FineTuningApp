"""How long each kind of data stays (ADM-10).

A rule is for one kind of data, for one project or for all. When several apply, the longest wins. A rule can
also say that a law demands deletion after some time. When another rule wants the data to stay longer than
that, the app does not choose: it asks a person, and deletes nothing until they have decided.

A rule that deletes something earlier than before begins only after a week, so that people see in the preview
what will go.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import AuditCategory, DataKind
from nx_engine.core.errors import InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.models import Sessions, TimeLimitRow

WAIT: Final = timedelta(days=7)
"""(proposed) From a new rule to the first deletion."""
MIN_DAYS: Final[Mapping[DataKind, int]] = {DataKind.LOG: 90}
"""(proposed) Nobody can hide yesterday's mistake with a short time limit for the log."""
MAX_DAYS: Final = 36_500
TITLES: Final[Mapping[DataKind, str]] = {
    DataKind.DOCUMENT: "documents",
    DataKind.DATASET: "dataset versions",
    DataKind.CHECKPOINT: "checkpoints",
    DataKind.WEIGHTS: "model versions",
    DataKind.LOG: "logs",
    DataKind.TRACE: "traces",
}


class TimeLimitNotFoundError(NotFoundError):
    code = "security.time_limit_not_found"

    def __init__(self) -> None:
        super().__init__("This time limit does not exist.", next_step="Load the page again.")


class TimeLimitNotValidError(InvalidError):
    code = "security.time_limit_not_valid"


@dataclass(frozen=True, slots=True, kw_only=True)
class Limit:
    id: str
    kind: DataKind
    project_id: str | None
    days: int
    is_law: bool
    why: str
    made_by: str
    from_at: datetime
    until_at: datetime | None

    def counts_at(self, moment: datetime) -> bool:
        return self.from_at <= moment and (self.until_at is None or moment < self.until_at)

    def in_words(self) -> str:
        scope = "of every project" if self.project_id is None else "of this project"
        text = f"{TITLES[self.kind].capitalize()} {scope}: {self.days:,} days"
        return (
            f"{text}, because a law demands it. {self.why}"
            if self.is_law
            else f"{text}. {self.why}"
        )


@dataclass(frozen=True, slots=True)
class Plan:
    """What the rules together say about one kind of data in one project."""

    kind: DataKind
    project_id: str | None
    limit: Limit
    """What counts now."""
    law: Limit | None = None
    """This law wants the data gone before `limit` lets it go. A person has to decide."""


class Limits:
    def __init__(
        self, sessions: Sessions, audit: AuditService, now: Callable[[], datetime] = utc_now
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._now = now

    def all(self) -> list[Limit]:
        """Those that count today or will count later."""
        with self._sessions.read_session() as session:
            return self._all(session)

    def _all(self, session: Session) -> list[Limit]:
        now = self._now()
        order = (TimeLimitRow.kind, TimeLimitRow.project_id, TimeLimitRow.from_at)
        rows = session.scalars(
            sa.select(TimeLimitRow)
            .where(sa.or_(TimeLimitRow.until_at.is_(None), TimeLimitRow.until_at > now))
            .order_by(*order)
        )
        return [_limit(row) for row in rows]

    # -- change --------------------------------------------------------------------------- #

    def set(
        self, kind: DataKind, project_id: str | None, days: int, *, is_law: bool, why: str
    ) -> Limit:
        """Replaces the rule for the same data. What stays longer than before counts at once."""
        who.not_in_an_emergency()
        least = MIN_DAYS.get(kind, 1)
        if not least <= days <= MAX_DAYS:
            raise TimeLimitNotValidError(
                f"The time limit for {TITLES[kind]} can be from {least:,} to {MAX_DAYS:,} days.",
                next_step="Enter another number of days.",
            )
        now = self._now()
        with self._sessions.session() as session:
            known = self._all(session)
            before = plan(known, kind, project_id, now)
            later = before is None or is_law or days < before.limit.days
            from_at = now + WAIT if later else now
            for one in known:
                if (one.kind, one.project_id, one.is_law) == (kind, project_id, is_law):
                    self._end(session, one, from_at)
            row = TimeLimitRow(
                id=new_id(), kind=kind.value, project_id=project_id, days=days, is_law=is_law,
                why=why, made_by=who.current().name, from_at=from_at, until_at=None,
            )  # fmt: skip
            session.add(row)
            session.flush()
            self._record(session, "security.time_limit_changed", row)
            return _limit(row)

    def remove(self, limit_id: str) -> None:
        """It counts for another week, because without it a shorter one can begin to count."""
        who.not_in_an_emergency()
        with self._sessions.session() as session:
            row = session.get(TimeLimitRow, limit_id)
            if row is None:
                raise TimeLimitNotFoundError
            self._end(session, _limit(row), self._now() + WAIT)
            self._record(session, "security.time_limit_removed", row)

    @staticmethod
    def _end(session: Session, limit: Limit, at: datetime) -> None:
        row = session.get_one(TimeLimitRow, limit.id)
        if limit.from_at >= at:  # it never counted
            session.delete(row)
        elif limit.until_at is None or limit.until_at > at:
            row.until_at = at

    def forget_project(self, project_id: str) -> None:
        with self._sessions.session() as session:
            session.execute(sa.delete(TimeLimitRow).where(TimeLimitRow.project_id == project_id))

    def _record(self, session: Session, action: str, row: TimeLimitRow) -> None:
        self._audit.record(
            action, "time_limit", row.id,
            {"kind": row.kind, "days": row.days, "is_law": row.is_law, "why": row.why[:200],
             "from": row.from_at.isoformat(timespec="minutes"),
             "until": row.until_at.isoformat(timespec="minutes") if row.until_at else None},
            category=AuditCategory.POLICY_CHANGE, project_id=row.project_id, session=session,
        )  # fmt: skip


def plan(
    limits: Sequence[Limit], kind: DataKind, project_id: str | None, at: datetime
) -> Plan | None:
    """What counts for this data at this moment. None: it stays.

    What belongs to no project, such as an entry about the server, can be about any of them. So the rules of
    every project count for it, and again the longest wins."""
    ours = [
        it
        for it in limits
        if it.kind is kind
        and it.counts_at(at)
        and (it.project_id is None or project_id is None or it.project_id == project_id)
    ]
    keeps = max((it for it in ours if not it.is_law), key=lambda it: it.days, default=None)
    law = min((it for it in ours if it.is_law), key=lambda it: it.days, default=None)
    if project_id is None and not any(it.project_id is None for it in ours):
        return None  # a rule for one project alone does not end what belongs to none
    if keeps is None:
        return Plan(kind, project_id, law) if law else None
    if law is None or keeps.days <= law.days:
        return Plan(kind, project_id, keeps)
    return Plan(kind, project_id, keeps, law)


def _limit(row: TimeLimitRow) -> Limit:
    return Limit(
        id=row.id, kind=DataKind(row.kind), project_id=row.project_id, days=row.days,
        is_law=row.is_law, why=row.why, made_by=row.made_by, from_at=row.from_at,
        until_at=row.until_at,
    )  # fmt: skip
