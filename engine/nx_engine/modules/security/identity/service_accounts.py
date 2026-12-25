"""Service accounts (ADM-3): a program works in one project of the team server, without a person.

An admin adds one, with a role, a project, an end, and a person who answers for it. This owner makes its
keys, and each key has an end too. Whatever the role says, it never approves: `ALLOWED` and `FOR_PEOPLE`
see to that.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    AuditCategory,
    AuditResult,
    Right,
    RightRequiredError,
    SecurityError,
)
from nx_engine.core import registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.options import digest
from nx_engine.modules.security.identity.people import People, PersonNotFoundError
from nx_engine.modules.security.identity.rights import (
    TITLES,
    in_order,
    reach_of,
    rights_of,
    title_of,
)
from nx_engine.modules.security.identity.roles import (
    AnyRole,
    CustomRole,
    Grant,
    RoleRules,
    key_of,
)
from nx_engine.modules.security.identity.sessions import NOTE_USE_EVERY, SignedOutError
from nx_engine.modules.security.models import (
    PersonRow,
    ServiceAccountRow,
    ServiceKeyRow,
    Sessions,
)

TOKEN_START: Final = "nxsa_"
LONGEST: Final = timedelta(days=366)
"""(proposed) So far ahead an account or a key can end. The end of an account can be moved again."""
OPEN_KEYS: Final = 5
"""(proposed) So many keys of one account can work at the same time."""
WITHOUT_OWNER: Final = timedelta(days=14)
"""(proposed) So long the keys go on working after the owner has left."""
AWAY: Final = timedelta(days=90)
"""(proposed) Some login services do not say who has left. An owner who has not signed in for so long
counts as gone."""
UNUSED: Final = timedelta(days=30)
"""(proposed) An account that nobody used for so long is shown as unused."""
SAME_REFUSAL: Final = timedelta(minutes=10)
"""(proposed) A program tries again and again. The log notes it once in this time for each key."""

ALLOWED: Final = frozenset({Right.LOOK, Right.READ_CONTENT, Right.BUILD})
"""Whatever the role says. To review, to approve and to manage are decisions of a person."""
_NEVER: Final = frozenset({Right.APPROVE, Right.SET_RULES, Right.READ_BLIND_TEST, Right.MANAGE})
"""A role with one of these is refused, because it would promise what the app then does not do."""

_API: Final = "/api/v1/"
FOR_PEOPLE: Final = frozenset(
    f"{method} {_API}{path}"
    for method, path in (
        ("POST", "catalogue/updates/items/{item_id}/accept"),
        ("POST", "catalogue/updates/items/{item_id}/replace"),
        ("POST", "curation/privacy/documents/{document_id}/release"),
        ("POST", "datasets/versions/{version_id}/copies/dismiss"),
        ("POST", "datasets/versions/{version_id}/copies/groups/{name}/decide"),
        ("POST", "datasets/versions/{version_id}/overlaps/keep"),
        ("PUT", "datasets/versions/{version_id}/made-up/in-test"),
        ("POST", "distill/runs/{run_id}/go-on"),
        ("POST", "monitoring/removals/{removal_id}/confirm"),
        ("POST", "registry/gates/{gate_id}/decision"),
        ("DELETE", "registry/projects/{project_id}/stand-ins/{stand_in_id}"),
        ("POST", "registry/projects/{project_id}/stand-ins"),
        ("DELETE", "security/emergency/mine"),
        ("POST", "security/emergency/mine"),
        ("POST", "security/service-accounts/{account_id}/keys"),
        ("DELETE", "security/service-accounts/{account_id}/keys/{key_id}"),
        ("POST", "security/service-accounts/{account_id}/keys/{key_id}/replace"),
        ("DELETE", "security/session"),
        ("DELETE", "security/sessions"),
        ("PATCH", "sources/connections/{source_id}/holding"),
        ("POST", "sources/documents/{document_id}/accept"),
        ("POST", "sources/held/decisions"),
        ("POST", "sources/review/decisions"),
        ("PUT", "traces/better-answers/{better_id}/state"),
        ("PUT", "traces/feedback/senders/{sender_id}"),
        ("POST", "traces/items/{trace_id}/better-answers"),
        ("PUT", "traces/items/{trace_id}/opinion"),
        ("DELETE", "traces/review/datasets/{version_id}"),
    )
)
"""Routes whose right a program can have, and where the answer still has to come from a person: they let
something through that the app has stopped, or they belong to somebody who has signed in."""


class ServiceAccountNotFoundError(NotFoundError):
    code = "security.service_account_not_found"

    def __init__(self) -> None:
        super().__init__("This service account does not exist.", next_step="Load the page again.")


class ServiceKeyNotFoundError(NotFoundError):
    code = "security.service_key_not_found"

    def __init__(self) -> None:
        super().__init__("This key does not exist.", next_step="Load the page again.")


class ServiceAccountNotValidError(InvalidError):
    code = "security.service_account_not_valid"


class ServiceAccountEndedError(ConflictError):
    code = "security.service_account_ended"


class PersonNeededError(SecurityError):
    code = "security.person_required"
    next_step = "Ask somebody with the right role to do this in the app."


class ServiceKeyNotAcceptedError(SignedOutError):
    code = "security.service_key_not_accepted"
    title = "The key of this program does not work"


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceKey:
    id: str
    ending: str
    made_by: str
    made_at: datetime
    ends_at: datetime
    taken_back_at: datetime | None
    used_at: datetime | None

    def works(self, now: datetime) -> bool:
        return self.taken_back_at is None and now < self.ends_at


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceAccount:
    id: str
    name: str
    what_for: str
    role: AnyRole | None
    """None: this custom role is gone, so the keys do not work."""
    project_id: str
    ends_at: datetime
    owner_id: str
    owner: str
    without_owner_since: datetime | None
    made_by: str
    made_at: datetime
    keys: Sequence[ServiceKey]

    @property
    def used_at(self) -> datetime | None:
        return max((it.used_at for it in self.keys if it.used_at), default=None)

    def is_unused(self, now: datetime) -> bool:
        return now < self.ends_at and now - (self.used_at or self.made_at) >= UNUSED

    @property
    def stops_at(self) -> datetime | None:
        """When its keys stop working because nobody answers for it."""
        since = self.without_owner_since
        return since + WITHOUT_OWNER if since else None


@dataclass(frozen=True, slots=True, kw_only=True)
class NewKey:
    token: str
    key: ServiceKey


class ServiceAccounts:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        rules: RoleRules,
        people: People,
        alerts: Alerts,
        now: Callable[[], datetime],
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._rules = rules
        self._people = people
        self._alerts = alerts
        self._now = now
        self._refused: dict[str, datetime] = {}

    # -- the list ------------------------------------------------------------------------------ #

    def all(self) -> list[ServiceAccount]:
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(ServiceAccountRow).order_by(ServiceAccountRow.name))
            return [self._account(session, row) for row in rows]

    def mine(self) -> list[ServiceAccount]:
        """An admin sees them all, and everybody else those for which they answer."""
        return [it for it in self.all() if _is_admin() or it.owner_id == who.current().id]

    def get(self, account_id: str) -> ServiceAccount:
        with self._sessions.read_session() as session:
            return self._account(session, _row(session, account_id))

    # -- make, change and end -------------------------------------------------------------------- #

    def add(
        self,
        *,
        name: str,
        what_for: str,
        role: str,
        project_id: str,
        ends_at: datetime,
        owner_id: str,
    ) -> ServiceAccount:
        who.not_in_an_emergency()  # it would go on after the emergency
        name = " ".join(name.split())
        project = registry.get(Projects).get(project_id)  # it says when there is none
        self._check(role, project_id, ends_at, owner_id)
        account_id = new_id()
        with self._sessions.session() as session:
            self._check_name(session, name, account_id)
            self._note(
                session, "security.service_account_added", account_id, project_id,
                {"name": name, "role": role, "project": project.name, "owner_id": owner_id,
                 "ends_at": ends_at.isoformat()},
            )  # fmt: skip
            session.add(
                ServiceAccountRow(
                    id=account_id, name=name, what_for=what_for.strip(), role=role,
                    project_id=project_id, ends_at=ends_at, owner_id=owner_id,
                    without_owner_since=None, made_by=_me(), made_at=self._now(),
                )
            )  # fmt: skip
        return self.get(account_id)

    def change(
        self,
        account_id: str,
        *,
        name: str,
        what_for: str,
        role: str,
        ends_at: datetime,
        owner_id: str,
    ) -> ServiceAccount:
        """It counts from the next request on. The project stays: another one needs another account."""
        who.not_in_an_emergency()
        name = " ".join(name.split())
        before = self.get(account_id)
        self._check(role, before.project_id, ends_at, owner_id)
        with self._sessions.session() as session:
            row = _row(session, account_id, lock=True)
            self._check_name(session, name, account_id)
            self._note(
                session, "security.service_account_changed", account_id, row.project_id,
                {"name": name, "role": role, "owner_id": owner_id, "ends_at": ends_at.isoformat()},
            )  # fmt: skip
            row.name, row.what_for, row.role = name, what_for.strip(), role
            row.ends_at, row.owner_id, row.without_owner_since = ends_at, owner_id, None
        return self.get(account_id)

    def end(self, account_id: str) -> None:
        """Its keys stop working now. The account stays in the list, so that the log still makes sense."""
        now = self._now()
        with self._sessions.session() as session:
            row = _row(session, account_id, lock=True)
            if row.ends_at <= now:
                return
            self._note(session, "security.service_account_ended", account_id, row.project_id)
            row.ends_at = now

    def forget_project(self, project_id: str) -> None:
        """The project is deleted, so these accounts could do nothing any more."""
        with self._sessions.session() as session:
            mine = ServiceAccountRow.project_id == project_id
            for account_id in session.scalars(sa.select(ServiceAccountRow.id).where(mine)).all():
                self._note(session, "security.service_account_ended", account_id, project_id)
            session.execute(sa.delete(ServiceAccountRow).where(mine))

    def with_role(self, role: AnyRole) -> Sequence[str]:
        """The names of the accounts that have this role."""
        with self._sessions.read_session() as session:
            return session.scalars(
                sa.select(ServiceAccountRow.name).where(
                    ServiceAccountRow.role == key_of(role),
                    ServiceAccountRow.ends_at > self._now(),
                )
            ).all()

    # -- keys ---------------------------------------------------------------------------------------- #

    def add_key(self, account_id: str, ends_at: datetime) -> NewKey:
        """The key is in the answer, and nowhere else."""
        account = self._checked_for_a_key(account_id, ends_at)
        with self._sessions.session() as session:
            return self._add_key(session, account, ends_at, "security.service_key_made")

    def replace_key(
        self,
        account_id: str,
        key_id: str,
        ends_at: datetime,
        old_stops_after: timedelta,
    ) -> NewKey:
        """A new key, and the old one works a little longer. So the program can change without a break."""
        account = self._checked_for_a_key(account_id, ends_at)
        with self._sessions.session() as session:
            old = _key_row(session, account_id, key_id)
            if not _key(session, old).works(self._now()):
                raise ServiceAccountEndedError(
                    "This key does not work any more, so there is nothing to replace.",
                    next_step="Make a new key.",
                )
            new = self._add_key(
                session,
                account,
                ends_at,
                "security.service_key_replaced",
                replaces=key_id,
            )
            old.ends_at = min(old.ends_at, self._now() + old_stops_after)
            return new

    def take_back(self, account_id: str, key_id: str) -> None:
        self._my_account(account_id)
        with self._sessions.session() as session:
            row = _key_row(session, account_id, key_id)
            if row.taken_back_at is not None:
                return
            project_id = _row(session, account_id).project_id
            self._note(
                session, "security.service_key_taken_back", account_id, project_id,
                {"key_id": key_id, "ending": row.ending},
            )  # fmt: skip
            row.taken_back_at = self._now()

    def _my_account(self, account_id: str) -> ServiceAccount:
        """Nobody else learns that there is such an account."""
        for account in self.mine():
            if account.id == account_id:
                return account
        raise ServiceAccountNotFoundError

    def _checked_for_a_key(self, account_id: str, ends_at: datetime) -> ServiceAccount:
        who.not_in_an_emergency()
        account, now = self._my_account(account_id), self._now()
        if now >= account.ends_at:
            raise ServiceAccountEndedError(
                "This service account has ended.",
                next_step="Give it a later end first.",
            )
        if account.role is None:
            raise ServiceAccountNotValidError(
                "The role of this service account does not exist any more.",
                next_step="Give it another role first.",
            )
        _check_own_rights(account.role, account.project_id)
        _check_end(ends_at, now)
        if ends_at > account.ends_at:
            raise ServiceAccountNotValidError(
                "The key would end after its service account.",
                next_step="Choose an earlier day, or give the account a later end first.",
            )
        return account

    def _add_key(
        self,
        session: Session,
        account: ServiceAccount,
        ends_at: datetime,
        action: str,
        *,
        replaces: str | None = None,
    ) -> NewKey:
        now, token = self._now(), TOKEN_START + secrets.token_urlsafe(32)
        _row(session, account.id, lock=True)  # so that two admins do not make one too many
        working = session.scalar(
            sa.select(sa.func.count()).select_from(ServiceKeyRow).where(
                ServiceKeyRow.account_id == account.id, ServiceKeyRow.ends_at > now,
                ServiceKeyRow.taken_back_at.is_(None),
            )
        )  # fmt: skip
        if (working or 0) >= OPEN_KEYS:
            raise ServiceAccountEndedError(
                f"This service account has {OPEN_KEYS} keys that work, and cannot have more.",
                next_step="Take back a key that no program uses.",
            )
        row = ServiceKeyRow(
            id=new_id(), account_id=account.id, digest=digest(token), ending=token[-4:],
            made_by=_me(), made_at=now, ends_at=ends_at, taken_back_at=None, used_at=None,
        )  # fmt: skip
        details = {
            "key_id": row.id,
            "ending": row.ending,
            "ends_at": ends_at.isoformat(),
        }
        if replaces:
            details["replaces"] = replaces
        self._note(session, action, account.id, account.project_id, details)
        session.add(row)
        return NewKey(token=token, key=_key(session, row))

    # -- the door --------------------------------------------------------------------------------- #

    def find(self, token: str, *, counts_as_use: bool = True) -> who.Caller:
        """The account behind this key. Raises ServiceKeyNotAcceptedError."""
        now = self._now()
        with self._sessions.read_session() as session:
            key = session.scalar(
                sa.select(ServiceKeyRow).where(ServiceKeyRow.digest == digest(token))
            )
            if key is None:
                raise ServiceKeyNotAcceptedError(
                    "This server does not know this key.",
                    next_step="Ask an admin of this server for a new key.",
                )
            row = _row(session, key.account_id)
            account = self._account(session, row)
        actor = Actor(kind=ActorKind.AGENT, name=account.name, id=account.id)
        if refusal := _refusal(account, key, now):
            code, detail, next_step = refusal
            self._note_refusal(account, key, actor, code)
            raise ServiceKeyNotAcceptedError(detail, next_step=next_step)
        if counts_as_use and (key.used_at is None or now - key.used_at >= NOTE_USE_EVERY):
            with self._sessions.session() as session:
                session.execute(
                    sa.update(ServiceKeyRow).where(ServiceKeyRow.id == key.id).values(used_at=now)
                )
        assert account.role is not None
        return who.Caller(
            actor=actor,
            session_id=None,
            grants=[
                Grant(_for_a_program(it.role), it.project_id)
                for it in self._rules.grants_of(account.role, account.project_id)
            ],
            ends_at=min(key.ends_at, account.ends_at),
            service_key=key.id,
        )

    def _note_refusal(
        self, account: ServiceAccount, key: ServiceKeyRow, actor: Actor, reason: str
    ) -> None:
        now = self._now()
        if (last := self._refused.get(key.id)) and timedelta() <= now - last < SAME_REFUSAL:
            return
        self._refused[key.id] = now
        self._audit.record(
            "security.service_key_refused", "service_account", account.id,
            {"key_id": key.id, "ending": key.ending, "reason_code": reason},
            category=AuditCategory.SECURITY, result=AuditResult.REFUSED,
            project_id=account.project_id, actor=actor,
        )  # fmt: skip

    # -- who answers for them ------------------------------------------------------------------------- #

    def look_for_owners(self) -> None:
        """One round of the thread: somebody has left, and the account needs a new owner."""
        now = self._now()
        for account in self.all():
            if now >= account.ends_at:
                continue
            is_gone = self._is_gone(account, now)
            if is_gone == (account.without_owner_since is not None):
                continue
            with self._sessions.session() as session:
                row = _row(session, account.id, lock=True)
                if row.owner_id != account.owner_id:
                    continue  # somebody has just named another one
                row.without_owner_since = now if is_gone else None
                if not is_gone:
                    continue
                last = (now + WITHOUT_OWNER).date().isoformat()
                self._audit.record(
                    "security.service_account_without_owner", "service_account", account.id,
                    {"owner_id": account.owner_id, "works_until": last},
                    category=AuditCategory.SECURITY, project_id=account.project_id,
                    actor=THE_APP, session=session,
                )  # fmt: skip
                self._alerts.add(
                    session, "service_account", account.id,
                    f"Nobody answers for the service account “{account.name}” any more: its owner "
                    "cannot sign in, has no role in the project, or has been away for long. "
                    f"Name a new owner. Otherwise its keys stop working on {last}.",
                )  # fmt: skip
            self._alerts.wake()

    def _is_gone(self, account: ServiceAccount, now: datetime) -> bool:
        try:
            owner = self._people.access(account.owner_id)
        except PersonNotFoundError:
            return True
        if not owner.reach(Right.LOOK).covers(account.project_id):
            return True
        seen = owner.person.signed_in_at
        return owner.groups_at is not None and seen is not None and now - seen >= AWAY

    def people_behind(self, account_ids: Collection[str]) -> set[str]:
        """Everybody who answers for one of these accounts, or has had a key of it. What the program
        made is their own work too."""
        if not account_ids:
            return set()
        with self._sessions.read_session() as session:
            accounts = session.execute(
                sa.select(ServiceAccountRow.owner_id, ServiceAccountRow.made_by).where(
                    ServiceAccountRow.id.in_(account_ids)
                )
            )
            makers = session.scalars(
                sa.select(ServiceKeyRow.made_by).where(ServiceKeyRow.account_id.in_(account_ids))
            )
            return {person for row in accounts for person in row} | set(makers)

    # -- checks ----------------------------------------------------------------------------------------- #

    def _check(self, role: str, project_id: str, ends_at: datetime, owner_id: str) -> None:
        found = self._rules.role(role)
        if rights_of(found) & _NEVER:
            raise ServiceAccountNotValidError(
                f"A program never approves or manages, so it cannot have the role “{title_of(found)}”.",
                next_step="Choose Builder or Viewer, or a role of your own without these rights.",
            )
        _check_end(ends_at, self._now())
        if not self._people.can(owner_id, Right.LOOK, project_id):
            raise ServiceAccountNotValidError(
                "This person cannot answer for the account: they cannot sign in, or have no role in "
                "this project.",
                next_step="Choose somebody who works in this project.",
            )

    @staticmethod
    def _check_name(session: Session, name: str, account_id: str) -> None:
        same = sa.func.lower(ServiceAccountRow.name) == name.lower()
        if session.scalar(
            sa.select(ServiceAccountRow.id).where(same, ServiceAccountRow.id != account_id)
        ):
            raise ServiceAccountNotValidError(
                f"There is a service account “{name}” already.",
                next_step="Choose another name.",
            )

    def _note(
        self,
        session: Session,
        action: str,
        account_id: str,
        project_id: str,
        details: dict[str, str] | None = None,
    ) -> None:
        self._audit.record(
            action, "service_account", account_id, details,
            category=AuditCategory.SECURITY, project_id=project_id, session=session,
        )  # fmt: skip

    def _account(self, session: Session, row: ServiceAccountRow) -> ServiceAccount:
        keys = session.scalars(
            sa.select(ServiceKeyRow)
            .where(ServiceKeyRow.account_id == row.id)
            .order_by(ServiceKeyRow.made_at.desc(), ServiceKeyRow.id)
        ).all()
        try:
            role: AnyRole | None = self._rules.role(row.role)
        except SecurityError:
            role = None
        return ServiceAccount(
            id=row.id, name=row.name, what_for=row.what_for, role=role, project_id=row.project_id,
            ends_at=row.ends_at, owner_id=row.owner_id, owner=_name(session, row.owner_id),
            without_owner_since=row.without_owner_since, made_by=_name(session, row.made_by),
            made_at=row.made_at, keys=[_key(session, it) for it in keys],
        )  # fmt: skip


def _refusal(
    account: ServiceAccount, key: ServiceKeyRow, now: datetime
) -> tuple[str, str, str] | None:
    """The reason for the log, and what the program gets to read."""
    new_key = "Ask an admin of this server for a new key."
    if key.taken_back_at is not None:
        return "taken_back", "Somebody took this key back.", new_key
    if now >= account.ends_at:
        return (
            "account_ended",
            "This service account has ended.",
            "Ask an admin of this server.",
        )
    if now >= key.ends_at:
        return "key_ended", "This key has ended.", new_key
    if (stops := account.stops_at) and now >= stops:
        return (
            "no_owner",
            "The owner of this service account has left, and nobody else answers for it.",
            "Ask an admin of this server to name a new owner.",
        )
    if account.role is None:
        return (
            "no_role",
            "The role of this service account is gone.",
            "Ask an admin of this server.",
        )
    return None


def _for_a_program(role: AnyRole) -> CustomRole:
    return CustomRole("service-account", title_of(role), rights_of(role) & ALLOWED)


def _check_own_rights(role: AnyRole, project_id: str) -> None:
    """Whoever has the key can do what the account may do. So nobody gets more this way than they have."""
    caller = who.caller()
    if caller is None:
        return
    missing = [
        it
        for it in in_order(rights_of(role) & ALLOWED)
        if not reach_of(caller.grants, it).covers(project_id)
    ]
    if missing:
        named = "; ".join(f"“{TITLES[it]}”" for it in missing)
        raise RightRequiredError(
            "Whoever makes a key can do what the program may do. You do not have this right in the "
            f"project yourself: {named}.",
            next_step="Ask the owner of the service account to make the key.",
        )


def _is_admin() -> bool:
    caller = who.caller()
    return caller is not None and reach_of(caller.grants, Right.MANAGE).everywhere


def _me() -> str:
    me = who.current().id
    if me is None:
        raise SignedOutError("Only somebody who has signed in can do this.")
    return me


def _check_end(ends_at: datetime, now: datetime) -> None:
    if not now < ends_at <= now + LONGEST:
        raise ServiceAccountNotValidError(
            f"The end has to be in the future, and at most {LONGEST.days} days away.",
            next_step="Choose another day.",
        )


def _row(session: Session, account_id: str, *, lock: bool = False) -> ServiceAccountRow:
    if row := session.get(ServiceAccountRow, account_id, with_for_update=lock):
        return row
    raise ServiceAccountNotFoundError


def _key_row(session: Session, account_id: str, key_id: str) -> ServiceKeyRow:
    row = session.get(ServiceKeyRow, key_id, with_for_update=True)
    if row is None or row.account_id != account_id:
        raise ServiceKeyNotFoundError
    return row


def _key(session: Session, row: ServiceKeyRow) -> ServiceKey:
    return ServiceKey(
        id=row.id, ending=row.ending, made_by=_name(session, row.made_by), made_at=row.made_at,
        ends_at=row.ends_at, taken_back_at=row.taken_back_at, used_at=row.used_at,
    )  # fmt: skip


def _name(session: Session, person_id: str) -> str:
    person = session.get(PersonRow, person_id)
    return person.name if person else "Somebody who is not known here any more"
