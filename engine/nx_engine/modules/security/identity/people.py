"""What may this person do, and why? (ADM-8)

The answer uses the same code as the door of the server: the list of the login service, the rules for
roles, and the limits of custom roles.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts import security as contract
from nx_engine.contracts.security import AuditCategory, Right, SecurityError
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity.provider import Refusal
from nx_engine.modules.security.identity.rights import NOWHERE, Reach, reach_of
from nx_engine.modules.security.identity.roles import Grant, RoleRule, RoleRules
from nx_engine.modules.security.identity.scim.directory import (
    Directory,
    signed_in_as,
    with_subject,
)
from nx_engine.modules.security.identity.scim.messages import email_of, name_of
from nx_engine.modules.security.identity.sessions import OpenSessions
from nx_engine.modules.security.models import PersonRow, Sessions, SyncedPersonRow

MOST_SHOWN = 50


class PersonNotFoundError(SecurityError):
    code = "security.person_not_found"
    next_step = "Load the page again."


@dataclass(frozen=True, slots=True, kw_only=True)
class Person:
    id: str
    """Of `PersonRow`, or of `SyncedPersonRow` for somebody who has never signed in."""
    provider_id: str
    name: str
    email: str | None
    signed_in_at: datetime | None
    listed_id: str | None
    """In the list of the login service."""
    paused: bool
    """The login service switched them off once and on again, and an admin has not said yes yet."""
    is_shared: bool
    """An admin said that several people use this account."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Reason:
    """One rule gives this person a role, because they are in a group."""

    rule: RoleRule
    group: str
    """Its name, also when the rule has the ID of the group."""
    grants: Sequence[Grant]
    """Empty when no project fits the limits of a custom role."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Access:
    person: Person
    refusal: Refusal | None
    """Why they cannot come in at all."""
    groups: Sequence[str]
    groups_at: datetime | None
    """When the login said these groups. None: they are from the list, so they are of now."""
    reasons: Sequence[Reason]
    session_count: int

    def reach(self, right: Right) -> Reach:
        if self.refusal:
            return NOWHERE
        return reach_of([it for reason in self.reasons for it in reason.grants], right)


@dataclass(slots=True)
class _Page:
    people: list[Person] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)

    def add(self, person: Person) -> None:
        if person.id not in self.seen:
            self.seen.add(person.id)
            self.people.append(person)


class People:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        rules: RoleRules,
        directory: Directory,
        open_sessions: OpenSessions,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._rules = rules
        self._directory = directory
        self._open_sessions = open_sessions

    def find(self, text: str = "") -> tuple[Sequence[Person], bool]:
        """Whoever signed in last comes first, then those who never did. And whether there are
        more than these."""
        like = f"%{_escaped(text.strip().lower())}%"
        signed_in = (
            sa.select(PersonRow)
            .where(_has(like, PersonRow.name, PersonRow.email, PersonRow.subject))
            .order_by(PersonRow.signed_in_at.desc(), PersonRow.id)
        )
        listed = (
            sa.select(SyncedPersonRow)
            .where(_has(like, SyncedPersonRow.user_name_key, SyncedPersonRow.data))
            .order_by(SyncedPersonRow.user_name_key, SyncedPersonRow.id)
        )
        page = _Page()
        with self._sessions.read_session() as session:
            for row in session.scalars(signed_in.limit(MOST_SHOWN + 1)):
                page.add(_signed_in(session, row))
            for listed_row in session.scalars(listed.limit(MOST_SHOWN + 1)):
                page.add(_listed(session, listed_row))
        return page.people[:MOST_SHOWN], len(page.people) > MOST_SHOWN

    def waiting(self) -> Sequence[Person]:
        """They were switched off once, and wait for an admin to let them in again."""
        paused = (
            sa.select(SyncedPersonRow)
            .where(SyncedPersonRow.paused, SyncedPersonRow.active)
            .order_by(SyncedPersonRow.changed_at.desc())
        )
        with self._sessions.read_session() as session:
            return [_listed(session, row) for row in session.scalars(paused.limit(MOST_SHOWN))]

    def access(self, person_id: str) -> Access:
        with self._sessions.read_session() as session:
            row, person = self._find(session, person_id)
            subject = row.subject if row else _subject_of(session, person)
            last_groups = json.loads(row.groups) if row and row.groups else []
        standing = self._directory.standing(person.provider_id, subject)
        groups = last_groups if standing.groups is None else standing.groups
        reasons = [
            Reason(
                rule=rule,
                group=self._directory.name_of_group(person.provider_id, rule.group),
                grants=grants,
            )
            for rule, grants in self._rules.reasons(person.provider_id, groups)
        ]
        refusal = standing.refusal
        if refusal is None and not any(it.grants for it in reasons):
            refusal = Refusal.NO_ROLE
        names = {self._directory.name_of_group(person.provider_id, it) for it in groups}
        return Access(
            person=person,
            refusal=refusal,
            groups=sorted(names),
            groups_at=person.signed_in_at if standing.groups is None else None,
            reasons=reasons,
            session_count=len(self._open_sessions.of(row.id)) if row else 0,
        )

    def sign_out(self, person_id: str) -> int:
        with self._sessions.read_session() as session:
            row, _ = self._find(session, person_id)
        return self._open_sessions.end_all(row.id) if row else 0

    def mark_as_shared(self, person_id: str, is_shared: bool) -> None:
        """Say whether several people use this account. Then it cannot stand for one of them."""
        with self._sessions.session() as session:
            row = session.get(PersonRow, person_id)
            if row is None:
                raise PersonNotFoundError("Nobody has signed in with this account yet.")
            if row.is_shared == is_shared:
                return
            self._audit.record(
                "security.person_marked", "person", person_id, {"is_shared": is_shared},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            row.is_shared = is_shared

    # -- for other modules ------------------------------------------------------------------------- #

    def with_right(self, right: Right, project_id: str | None) -> Sequence[contract.Person]:
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(PersonRow).order_by(PersonRow.name, PersonRow.id))
            found = [(_shown(row), row.provider_id, row.subject, row.groups) for row in rows]
        return [
            person
            for person, provider_id, subject, groups in found
            if self._reach(provider_id, subject, groups, right).covers(project_id)
        ]

    def person(self, person_id: str) -> contract.Person | None:
        with self._sessions.read_session() as session:
            row = session.get(PersonRow, person_id)
            if row is None:
                return None
            person = _shown(row)
        return person if self.access(person_id).refusal is None else None

    def can(self, person_id: str, right: Right, project_id: str | None) -> bool:
        with self._sessions.read_session() as session:
            row = session.get(PersonRow, person_id)
            if row is None:
                return False
            who = (row.provider_id, row.subject, row.groups)
        return self._reach(*who, right).covers(project_id)

    def _reach(
        self, provider_id: str, subject: str, last_groups: str | None, right: Right
    ) -> Reach:
        """Where they would have this right if they signed in now, as far as the app knows it."""
        standing = self._directory.standing(provider_id, subject)
        if standing.refusal:
            return NOWHERE
        known = json.loads(last_groups) if last_groups else []
        groups = known if standing.groups is None else standing.groups
        return reach_of(self._rules.grants(provider_id, groups), right)

    @staticmethod
    def _find(session: Session, person_id: str) -> tuple[PersonRow | None, Person]:
        if row := session.get(PersonRow, person_id):
            return row, _signed_in(session, row)
        listed = session.get(SyncedPersonRow, person_id)
        if listed is None:
            raise PersonNotFoundError("This person is not known here any more.")
        person = _listed(session, listed)
        return session.get(PersonRow, person.id), person


def _signed_in(session: Session, row: PersonRow) -> Person:
    listed = with_subject(session, row.provider_id, row.subject)
    return Person(
        id=row.id,
        provider_id=row.provider_id,
        name=row.name,
        email=row.email,
        signed_in_at=row.signed_in_at,
        listed_id=listed[0].id if len(listed) == 1 else None,
        paused=any(it.active and it.paused for it in listed),
        is_shared=row.is_shared,
    )


def _shown(row: PersonRow) -> contract.Person:
    return contract.Person(id=row.id, name=row.name, email=row.email, is_shared=row.is_shared)


def _listed(session: Session, row: SyncedPersonRow) -> Person:
    for person_id in signed_in_as(session, row):
        if person := session.get(PersonRow, person_id):
            return _signed_in(session, person)
    kept = json.loads(row.data)
    return Person(
        id=row.id,
        provider_id=row.provider_id,
        name=name_of(kept),
        email=email_of(kept),
        signed_in_at=None,
        listed_id=row.id,
        paused=row.active and row.paused,
        is_shared=False,
    )


def _subject_of(session: Session, person: Person) -> str:
    """With which ID they will sign in, for somebody who never did."""
    row = session.get(SyncedPersonRow, person.id)
    if row is None:
        raise PersonNotFoundError("This person is not known here any more.")
    return row.external_id or str(json.loads(row.data)["userName"])


def _has(like: str, *columns: Any) -> sa.ColumnElement[bool]:
    return sa.or_(*(sa.func.lower(column).like(like, escape="\\") for column in columns))


def _escaped(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
