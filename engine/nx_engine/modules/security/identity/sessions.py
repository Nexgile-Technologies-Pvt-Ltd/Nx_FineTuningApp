"""Open sessions. Each has an end, and a limit for the time without use."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import Actor, ActorKind, AuditCategory, SecurityError
from nx_engine.core.ids import new_id
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity.options import Options, digest
from nx_engine.modules.security.identity.provider import refused_by_list
from nx_engine.modules.security.identity.roles import RoleRules
from nx_engine.modules.security.identity.scim.directory import Directory
from nx_engine.modules.security.identity.who import Caller
from nx_engine.modules.security.models import PersonRow, SessionRow, Sessions

NOTE_USE_EVERY = timedelta(minutes=1)
TOKEN_START = "nxs_"


class SignedOutError(SecurityError):
    """The caller has no open session. Whatever they were writing is not lost: the app sends
    it again after a new sign-in."""

    code = "security.signed_out"
    status = 401
    title = "Not signed in"
    next_step = "Sign in again."


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenSession:
    id: str
    person_id: str
    device: str
    started_at: datetime
    used_at: datetime
    ends_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class NewSession:
    token: str
    ends_at: datetime
    actor: Actor


class OpenSessions:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        options: Options,
        rules: RoleRules,
        directory: Directory,
        now: Callable[[], datetime],
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._options = options
        self._rules = rules
        self._directory = directory
        self._now = now

    def begin(
        self,
        session: Session,
        person: PersonRow,
        *,
        groups: str,
        device: str,
        until: datetime | None,
    ) -> NewSession:
        now = self._now()
        ends_at = now + self._options.limits().longest
        if until is not None:
            ends_at = min(ends_at, until)
        token = TOKEN_START + secrets.token_urlsafe(32)
        session.add(
            SessionRow(
                id=new_id(),
                token_digest=digest(token),
                person_id=person.id,
                groups=groups,
                device=device,
                started_at=now,
                used_at=now,
                ends_at=ends_at,
            )
        )
        return NewSession(token=token, ends_at=ends_at, actor=actor_of(person))

    def find(self, token: str, *, counts_as_use: bool = True) -> Caller:
        """The person behind this token. Raises SignedOutError."""
        now = self._now()
        with self._sessions.read_session() as session:
            row = session.scalar(
                sa.select(SessionRow).where(SessionRow.token_digest == digest(token))
            )
            person = session.get(PersonRow, row.person_id) if row else None
        if row is None or person is None:
            raise SignedOutError("Nobody is signed in here, or the session was ended.")
        if now >= min(row.ends_at, row.used_at + self._options.limits().idle):
            self._delete(SessionRow.id == row.id)
            raise SignedOutError("Your session has ended.")
        standing = self._directory.standing(person.provider_id, person.subject)
        if standing.refusal:
            self._end_because(standing.refusal.value, row, person)
            refused = refused_by_list(standing.refusal)
            raise SignedOutError(refused.detail, next_step=refused.next_step)
        groups = json.loads(row.groups) if standing.groups is None else standing.groups
        grants = self._rules.grants(person.provider_id, groups)
        if not grants:
            self._end_because("no_role", row, person)
            raise SignedOutError(
                "You have no role on this server any more.",
                next_step="Ask an admin of this server.",
            )
        if counts_as_use and now - row.used_at >= NOTE_USE_EVERY:
            with self._sessions.session() as session:
                session.execute(
                    sa.update(SessionRow).where(SessionRow.id == row.id).values(used_at=now)
                )
        return Caller(actor=actor_of(person), session_id=row.id, grants=grants, ends_at=row.ends_at)

    def _end_because(self, reason: str, row: SessionRow, person: PersonRow) -> None:
        with self._sessions.session() as session:
            self._audit.record(
                "security.session_ended", "session", row.id, {"reason": reason},
                category=AuditCategory.SECURITY, actor=actor_of(person), session=session,
            )  # fmt: skip
            session.execute(sa.delete(SessionRow).where(SessionRow.id == row.id))

    def of(self, person_id: str) -> Sequence[OpenSession]:
        now, idle = self._now(), self._options.limits().idle
        with self._sessions.read_session() as session:
            rows = session.scalars(
                sa.select(SessionRow)
                .where(SessionRow.person_id == person_id, SessionRow.ends_at > now)
                .where(SessionRow.used_at > now - idle)
                .order_by(SessionRow.started_at.desc())
            )
            return [_open(row) for row in rows]

    def end(self, session_id: str) -> None:
        with self._sessions.session() as session:
            self._audit.record(
                "security.signed_out", "session", session_id,
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(sa.delete(SessionRow).where(SessionRow.id == session_id))

    def end_all(self, person_id: str) -> int:
        """Sign this person out everywhere, now."""
        with self._sessions.session() as session:
            mine = SessionRow.person_id == person_id
            count = session.scalar(sa.select(sa.func.count()).select_from(SessionRow).where(mine))
            self._audit.record(
                "security.signed_out_everywhere", "person", person_id, {"session_count": count or 0},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(sa.delete(SessionRow).where(mine))
            return count or 0

    def end_others(self, session_id: str, action: str) -> int:
        """Sign everybody out, except the session that asks for it."""
        with self._sessions.session() as session:
            others = SessionRow.id != session_id
            count = session.scalar(sa.select(sa.func.count()).select_from(SessionRow).where(others))
            self._audit.record(
                action, "session", "all", {"session_count": count or 0},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(sa.delete(SessionRow).where(others))
            return count or 0

    def tidy(self) -> None:
        """Remove what has ended and was never used again."""
        now = self._now()
        idle = self._options.limits().idle
        self._delete(sa.or_(SessionRow.ends_at <= now, SessionRow.used_at <= now - idle))

    def _delete(self, which: sa.ColumnElement[bool]) -> None:
        with self._sessions.session() as session:
            session.execute(sa.delete(SessionRow).where(which))


def actor_of(person: PersonRow) -> Actor:
    return Actor(kind=ActorKind.USER, name=person.name, id=person.id)


def _open(row: SessionRow) -> OpenSession:
    return OpenSession(
        id=row.id,
        person_id=row.person_id,
        device=row.device,
        started_at=row.started_at,
        used_at=row.used_at,
        ends_at=row.ends_at,
    )
