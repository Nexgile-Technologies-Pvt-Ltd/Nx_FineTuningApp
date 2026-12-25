"""The people and groups that a login service has sent, and what they mean for the login.

Each message is one transaction. A login service may send a message twice, or send a large group in
hundreds of parts and stop in between: adding somebody who is there already changes nothing.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import Actor, ActorKind, AuditCategory, SecurityError
from nx_engine.core.ids import new_id
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.options import digest
from nx_engine.modules.security.identity.provider import Refusal
from nx_engine.modules.security.identity.roles import RoleRules, manages_the_server
from nx_engine.modules.security.identity.scim.messages import (
    Document,
    GroupChange,
    ScimError,
    Term,
    email_of,
    name_of,
    not_valid,
    truth,
)
from nx_engine.modules.security.models import (
    IdentityProviderRow,
    PersonRow,
    SessionRow,
    Sessions,
    SignInRow,
    SyncedGroupRow,
    SyncedMemberRow,
    SyncedPersonRow,
    SyncRow,
)

TOKEN_START: Final = "nxsync_"
_PART: Final = 500
"""So many values fit into one question to the database."""

type Now = Callable[[], datetime]


class SyncNotFoundError(SecurityError):
    code = "security.sync_not_found"
    next_step = "Load the page again, and turn it on first."


class NobodyLeftError(SecurityError):
    """After this change nobody could manage the server any more."""

    code = "security.sync_admin_required"


@dataclass(frozen=True, slots=True, kw_only=True)
class Sync:
    provider_id: str
    decides: bool
    token_made_at: datetime
    heard_at: datetime | None
    people: int
    groups: int


@dataclass(frozen=True, slots=True)
class Standing:
    """What the list of the login service says about somebody who has signed in here."""

    refusal: Refusal | None = None
    """Why they may not come in."""
    groups: Sequence[str] | None = None
    """The names and the IDs of their groups. None: the groups of the sign-in count."""


@dataclass(frozen=True, slots=True)
class Found[T]:
    total: int
    items: Sequence[T]


class Directory:
    def __init__(self, sessions: Sessions, audit: AuditService, rules: RoleRules, now: Now) -> None:
        self._sessions = sessions
        self._audit = audit
        self._rules = rules
        self._now = now

    # -- turn it on and off --------------------------------------------------------------- #

    def turn_on(self, provider_id: str) -> str:
        """Return a new token. It is shown once, and an earlier one stops working now."""
        who.not_in_an_emergency()  # with it, anybody could join the group of the approvers
        token, now = TOKEN_START + secrets.token_urlsafe(32), self._now()
        with self._sessions.session() as session:
            row = session.get(SyncRow, provider_id)
            self._note(session, "security.sync_token_made", "identity_provider", provider_id)
            if row:
                row.token_digest, row.token_made_at = digest(token), now
            else:
                session.add(
                    SyncRow(
                        provider_id=provider_id,
                        token_digest=digest(token),
                        token_made_at=now,
                        decides=False,
                        heard_at=None,
                    )
                )
        return token

    def turn_off(self, provider_id: str) -> None:
        """Forget the list. From now on the groups of each sign-in count again."""
        with self._sessions.session() as session:
            self._row(session, provider_id)
            self._note(session, "security.sync_turned_off", "identity_provider", provider_id)
            self.forget(session, provider_id)

    def forget(self, session: Session, provider_id: str) -> None:
        for table in (SyncedGroupRow, SyncedPersonRow, SyncRow):
            session.execute(sa.delete(table).where(table.provider_id == provider_id))

    def let_it_decide(self, provider_id: str, decides: bool) -> None:
        """From then on only people from the list get in, and their roles come from its groups."""
        if decides:
            who.not_in_an_emergency()
        with self._sessions.session() as session:
            row = self._row(session, provider_id)
            if decides and not self._has_admin(session, provider_id):
                raise NobodyLeftError(
                    "The list has nobody yet who may manage this server.",
                    next_step="Let your login service send the group that has the role Admin for "
                    "all projects, with at least one person in it. Then try again.",
                )
            self._note(
                session, "security.sync_decides_changed", "identity_provider", provider_id,
                {"decides": decides},
            )  # fmt: skip
            row.decides = decides

    def all(self) -> Sequence[Sync]:
        with self._sessions.read_session() as session:
            people = _count(session, SyncedPersonRow.provider_id)
            groups = _count(session, SyncedGroupRow.provider_id)
            return [
                Sync(
                    provider_id=row.provider_id,
                    decides=row.decides,
                    token_made_at=row.token_made_at,
                    heard_at=row.heard_at,
                    people=people.get(row.provider_id, 0),
                    groups=groups.get(row.provider_id, 0),
                )
                for row in session.scalars(sa.select(SyncRow))
            ]

    def sender(self, token: str) -> tuple[str, Actor] | None:
        """The login service with this token, and how the activity log calls it."""
        if not token.startswith(TOKEN_START):
            return None
        with self._sessions.read_session() as session:
            row = session.scalar(sa.select(SyncRow).where(SyncRow.token_digest == digest(token)))
            provider = session.get(IdentityProviderRow, row.provider_id) if row else None
        if row is None or provider is None:
            return None
        return row.provider_id, Actor(kind=ActorKind.SYSTEM, name=provider.name, id=provider.id)

    def heard(self, provider_id: str) -> None:
        """At most once a minute, so that a large group does not write all the time."""
        now = self._now()
        with self._sessions.read_session() as session:
            row = session.get(SyncRow, provider_id)
            fresh = row and row.heard_at and (now - row.heard_at).total_seconds() < 60
        if not fresh:
            with self._sessions.session() as session:
                self._row(session, provider_id).heard_at = now

    def _row(self, session: Session, provider_id: str) -> SyncRow:
        if row := session.get(SyncRow, provider_id):
            return row
        raise SyncNotFoundError("This login service does not send people and groups here.")

    def _has_admin(self, session: Session, provider_id: str) -> bool:
        """Whether somebody who has signed in here once would still be an admin. So the IDs at the
        login and in the list are the same, and nobody locks everybody out."""
        groups = session.scalars(
            sa.select(SyncedGroupRow).where(SyncedGroupRow.provider_id == provider_id)
        )
        for group in groups:
            if not manages_the_server(self._rules.grants(provider_id, _names(group))):
                continue
            members = session.scalars(
                sa.select(SyncedPersonRow)
                .join(SyncedMemberRow, SyncedMemberRow.member_id == SyncedPersonRow.id)
                .where(SyncedMemberRow.group_id == group.id)
                .where(SyncedPersonRow.active, SyncedPersonRow.paused.is_(False))
            )
            if any(signed_in_as(session, member) for member in members):
                return True
        return False

    # -- for the login ------------------------------------------------------------------------ #

    def standing(self, provider_id: str, subject: str) -> Standing:
        """What the list says about somebody whom the login service names, or named at the sign-in.
        It is asked at each request, so a change counts from the next one on."""
        with self._sessions.read_session() as session:
            sync = session.get(SyncRow, provider_id)
            if sync is None:
                return Standing()
            found = with_subject(session, provider_id, subject)
            if any(not it.active for it in found):
                return Standing(Refusal.SWITCHED_OFF)
            if any(it.paused for it in found):
                return Standing(Refusal.WAS_AWAY)
            if not sync.decides:
                return Standing()
            if len(found) != 1:
                return Standing(Refusal.NOT_IN_LIST)
            groups = self.groups_of(session, found[0].id)
            return Standing(groups=[name for group in groups for name in _names(group)])

    def name_of_group(self, provider_id: str, name_or_id: str) -> str:
        """A rule can have the ID of a group, which tells people nothing."""
        with self._sessions.read_session() as session:
            named = session.scalar(
                sa.select(SyncedGroupRow.name)
                .where(SyncedGroupRow.provider_id == provider_id)
                .where(SyncedGroupRow.external_id == name_or_id)
                .limit(1)
            )
        return named or name_or_id

    @staticmethod
    def groups_of(session: Session, synced_person_id: str) -> Sequence[SyncedGroupRow]:
        return session.scalars(
            sa.select(SyncedGroupRow)
            .join(SyncedMemberRow, SyncedMemberRow.group_id == SyncedGroupRow.id)
            .where(SyncedMemberRow.member_id == synced_person_id)
            .order_by(SyncedGroupRow.name)
        ).all()

    # -- people ---------------------------------------------------------------------------------- #

    def people(
        self, provider_id: str, terms: Sequence[Term], *, start: int, count: int
    ) -> Found[SyncedPersonRow]:
        which = [SyncedPersonRow.provider_id == provider_id, *map(_person_filter, terms)]
        return self._page(SyncedPersonRow, which, start, count)

    def person(self, provider_id: str, resource_id: str) -> SyncedPersonRow:
        with self._sessions.read_session() as session:
            return _get(session, SyncedPersonRow, provider_id, resource_id)

    def add_person(self, provider_id: str, person: Document) -> SyncedPersonRow:
        now = self._now()
        row = SyncedPersonRow(
            id=new_id(), provider_id=provider_id, paused=False, version=1, created_at=now
        )
        with self._sessions.session() as session:
            self._write(session, row, person, now)
            self._note(
                session, "security.synced_person_added", "synced_person", row.id, _about(person)
            )
            session.add(row)
        return row

    def change_person(
        self,
        provider_id: str,
        resource_id: str,
        change: Callable[[Document], Document],
        *,
        if_match: str | None = None,
    ) -> SyncedPersonRow:
        now = self._now()
        with self._sessions.session() as session:
            row = _get(session, SyncedPersonRow, provider_id, resource_id, lock=True)
            _check_version(row.version, if_match)
            before = document_of(row)
            after = change(before)
            if after == before:
                return row  # the same message again
            people = set(signed_in_as(session, row))
            self._write(session, row, after, now)
            if before["active"] and not after["active"]:
                row.paused = True
                # The same message may bring a new name, so both names count.
                self._shut_out(session, people | set(signed_in_as(session, row)))
            row.version += 1
            self._note(
                session, "security.synced_person_changed", "synced_person", row.id, _about(after)
            )
        return row

    def remove_person(self, provider_id: str, resource_id: str) -> None:
        with self._sessions.session() as session:
            row = _get(session, SyncedPersonRow, provider_id, resource_id, lock=True)
            self._shut_out(session, signed_in_as(session, row))
            self._note(
                session, "security.synced_person_removed", "synced_person", row.id,
                _about(document_of(row)),
            )  # fmt: skip
            session.execute(sa.delete(SyncedMemberRow).where(SyncedMemberRow.member_id == row.id))
            session.delete(row)

    def give_back(self, provider_id: str, synced_person_id: str) -> None:
        """An admin says that somebody who was away may come in again, with the roles of today."""
        with self._sessions.session() as session:
            row = _get(session, SyncedPersonRow, provider_id, synced_person_id, lock=True)
            if not row.active:
                raise SyncNotFoundError("The login service has not switched this person on again.")
            if row.paused:
                self._note(
                    session, "security.access_given_back", "synced_person", row.id,
                    _about(document_of(row)),
                )  # fmt: skip
                row.paused = False

    def _shut_out(self, session: Session, people: Iterable[str]) -> None:
        """All their sessions end now, and a sign-in that is on its way."""
        for person_id in people:
            session.execute(sa.delete(SignInRow).where(SignInRow.person_id == person_id))
            mine = SessionRow.person_id == person_id
            count = session.scalar(sa.select(sa.func.count()).select_from(SessionRow).where(mine))
            self._note(
                session, "security.person_shut_out", "person", person_id,
                {"session_count": count or 0},
            )  # fmt: skip
            session.execute(sa.delete(SessionRow).where(mine))

    def _write(
        self, session: Session, row: SyncedPersonRow, person: Document, now: datetime
    ) -> None:
        key, email = person["userName"].casefold(), email_of(person)
        taken = session.scalar(
            sa.select(SyncedPersonRow.id).where(
                SyncedPersonRow.provider_id == row.provider_id,
                SyncedPersonRow.user_name_key == key,
                SyncedPersonRow.id != row.id,
            )
        )
        if taken:
            raise ScimError(409, "Somebody with this `userName` is in the list.", "uniqueness")
        kept = {name: value for name, value in person.items() if name != "active"}
        row.data = json.dumps(kept, ensure_ascii=False, separators=(",", ":"))
        row.user_name_key, row.external_id = key, person.get("externalId")
        row.email_key = email.casefold() if email else None
        row.active, row.changed_at = person["active"], now

    # -- groups ------------------------------------------------------------------------------------- #

    def groups(
        self, provider_id: str, terms: Sequence[Term], *, start: int, count: int
    ) -> Found[SyncedGroupRow]:
        which = [SyncedGroupRow.provider_id == provider_id, *map(_group_filter, terms)]
        return self._page(SyncedGroupRow, which, start, count)

    def group(self, provider_id: str, resource_id: str) -> SyncedGroupRow:
        with self._sessions.read_session() as session:
            return _get(session, SyncedGroupRow, provider_id, resource_id)

    def members(self, group_id: str) -> Sequence[tuple[str, str]]:
        """The ID and the name of each member."""
        with self._sessions.read_session() as session:
            rows = session.execute(
                sa.select(SyncedPersonRow.id, SyncedPersonRow.data)
                .join(SyncedMemberRow, SyncedMemberRow.member_id == SyncedPersonRow.id)
                .where(SyncedMemberRow.group_id == group_id)
                .order_by(SyncedPersonRow.id)
            )
            return [(row.id, name_of(json.loads(row.data))) for row in rows]

    def add_group(self, provider_id: str, sent: GroupChange) -> SyncedGroupRow:
        now = self._now()
        row = SyncedGroupRow(
            id=new_id(), provider_id=provider_id, external_id=None, version=1, created_at=now
        )
        with self._sessions.session() as session:
            self._name(session, row, sent)
            row.changed_at = now
            session.add(row)
            session.flush()
            added, _ = self._change_members(session, row, sent)
            self._note(
                session, "security.synced_group_added", "synced_group", row.id,
                {"name": row.name, "member_count": added},
            )  # fmt: skip
        return row

    def change_group(
        self, provider_id: str, resource_id: str, sent: GroupChange, *, if_match: str | None = None
    ) -> SyncedGroupRow:
        with self._sessions.session() as session:
            row = _get(session, SyncedGroupRow, provider_id, resource_id, lock=True)
            _check_version(row.version, if_match)
            before = row.name, row.external_id
            self._name(session, row, sent)
            added, removed = self._change_members(session, row, sent)
            if added or removed or before != (row.name, row.external_id):
                row.version += 1
                row.changed_at = self._now()
                self._note(
                    session, "security.synced_group_changed", "synced_group", row.id,
                    {"name": row.name, "added": added, "removed": removed},
                )  # fmt: skip
        return row

    def remove_group(self, provider_id: str, resource_id: str) -> None:
        with self._sessions.session() as session:
            row = _get(session, SyncedGroupRow, provider_id, resource_id, lock=True)
            self._note(
                session, "security.synced_group_removed", "synced_group", row.id,
                {"name": row.name},
            )  # fmt: skip
            session.execute(sa.delete(SyncedMemberRow).where(SyncedMemberRow.group_id == row.id))
            session.delete(row)

    def _name(self, session: Session, row: SyncedGroupRow, sent: GroupChange) -> None:
        if sent.external_id is not None:
            row.external_id = sent.external_id or None
        if sent.name is None:
            return
        key = sent.name.casefold()
        with session.no_autoflush:
            taken = session.scalar(
                sa.select(SyncedGroupRow.id).where(
                    SyncedGroupRow.provider_id == row.provider_id,
                    SyncedGroupRow.name_key == key,
                    SyncedGroupRow.id != row.id,
                )
            )
        if taken:
            raise ScimError(409, "A group with this `displayName` is in the list.", "uniqueness")
        row.name, row.name_key = sent.name, key

    def _change_members(
        self, session: Session, group: SyncedGroupRow, sent: GroupChange
    ) -> tuple[int, int]:
        """How many came and how many went."""
        mine = SyncedMemberRow.group_id == group.id
        there: set[str] = set()
        if sent.replaces_members:
            there.update(session.scalars(sa.select(SyncedMemberRow.member_id).where(mine)))
            gone = [it for it in there if it not in sent.added]
        else:
            for some in _parts([*sent.added, *sent.removed]):
                there.update(
                    session.scalars(
                        sa.select(SyncedMemberRow.member_id).where(
                            mine, SyncedMemberRow.member_id.in_(some)
                        )
                    )
                )
            gone = [it for it in sent.removed if it in there]
        new = [it for it in sent.added if it not in there]
        self._check_known(session, group.provider_id, new)
        for some in _parts(gone):
            session.execute(
                sa.delete(SyncedMemberRow).where(mine, SyncedMemberRow.member_id.in_(some))
            )
        if new:
            session.execute(
                sa.insert(SyncedMemberRow),
                [{"group_id": group.id, "member_id": it} for it in new],
            )
        return len(new), len(gone)

    @staticmethod
    def _check_known(session: Session, provider_id: str, wanted: Sequence[str]) -> None:
        for some in _parts(wanted):
            known = set(
                session.scalars(
                    sa.select(SyncedPersonRow.id).where(
                        SyncedPersonRow.provider_id == provider_id, SyncedPersonRow.id.in_(some)
                    )
                )
            )
            if unknown := [it for it in some if it not in known]:
                raise not_valid(
                    f"{len(unknown)} members are not in the list of people, for example "
                    f"“{unknown[0][:60]}”. Send the people first."
                )

    # -- shared ----------------------------------------------------------------------------------------- #

    def _page[R: (SyncedPersonRow, SyncedGroupRow)](
        self, table: type[R], which: Sequence[sa.ColumnElement[bool]], start: int, count: int
    ) -> Found[R]:
        query = sa.select(table).where(*which)
        with self._sessions.read_session() as session:
            total = session.scalar(sa.select(sa.func.count()).select_from(table).where(*which))
            page = query.order_by(table.id).offset(max(0, start - 1)).limit(max(0, count))
            return Found(total or 0, list(session.scalars(page)))

    def _note(
        self,
        session: Session,
        action: str,
        kind: str,
        object_id: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._audit.record(
            action, kind, object_id, details, category=AuditCategory.SECURITY, session=session
        )


def document_of(row: SyncedPersonRow) -> Document:
    return {**json.loads(row.data), "active": row.active}


def _names(group: SyncedGroupRow) -> list[str]:
    """A rule for a role can name the group, or its ID at the login service."""
    return [group.name, *([group.external_id] if group.external_id else [])]


def with_subject(session: Session, provider_id: str, subject: str) -> Sequence[SyncedPersonRow]:
    """Whom the login service means with this ID: the one with this `externalId`, or else the one
    with this `userName`. The mail address does not count, because some login services let people
    change their own."""
    mine = sa.select(SyncedPersonRow).where(SyncedPersonRow.provider_id == provider_id)
    if by_id := session.scalars(mine.where(SyncedPersonRow.external_id == subject)).all():
        return by_id
    named = session.scalar(mine.where(SyncedPersonRow.user_name_key == subject.casefold()))
    return [named] if named and _is_same_name(json.loads(named.data)["userName"], subject) else []


def signed_in_as(session: Session, row: SyncedPersonRow) -> Sequence[str]:
    """The other way round: the IDs of the people who signed in with one of these names."""
    user_name = json.loads(row.data)["userName"]
    subject = PersonRow.subject
    return session.scalars(
        sa.select(PersonRow.id)
        .where(PersonRow.provider_id == row.provider_id)
        .where(
            sa.or_(
                subject == row.external_id,
                subject == user_name,
                sa.func.lower(subject) == user_name.lower() if user_name.isascii() else sa.false(),
            )
        )
    ).all()


def _is_same_name(first: str, second: str) -> bool:
    """Upper and lower case do not matter in a `userName` (RFC 7643, section 4.1.1). For letters
    outside of ASCII they do here, because some of them turn into another letter: the sign for
    Kelvin turns into a k."""
    return first == second or (
        first.isascii() and second.isascii() and first.lower() == second.lower()
    )


def _about(person: Document) -> dict[str, Any]:
    return {"user_name": person["userName"], "active": person["active"]}


def _check_version(version: int, if_match: str | None) -> None:
    if if_match not in (None, "*", etag(version)):
        raise ScimError(412, "Somebody else has changed it meanwhile. Read it again.")


def etag(version: int) -> str:
    return f'W/"{version}"'


def _get[R: (SyncedPersonRow, SyncedGroupRow)](
    session: Session, table: type[R], provider_id: str, resource_id: str, *, lock: bool = False
) -> R:
    query = sa.select(table).where(table.id == resource_id, table.provider_id == provider_id)
    if row := session.scalar(query.with_for_update() if lock else query):
        return row
    raise ScimError(404, "This server does not know it, or it was removed.")


def _person_filter(term: Term) -> sa.ColumnElement[bool]:
    name, value = _field(term.path), term.value
    match name:
        case "id":
            return SyncedPersonRow.id == value
        case "username":
            return SyncedPersonRow.user_name_key == value.casefold()
        case "externalid":
            return SyncedPersonRow.external_id == value
        case "active":
            return SyncedPersonRow.active.is_(truth(value))
        case "emails" | "emails.value":
            return SyncedPersonRow.email_key == value.casefold()
    raise not_valid(f"This server cannot look for `{term.path[:80]}`.", "invalidFilter")


def _group_filter(term: Term) -> sa.ColumnElement[bool]:
    name, value = _field(term.path), term.value
    match name:
        case "id":
            return SyncedGroupRow.id == value
        case "displayname":
            return SyncedGroupRow.name_key == value.casefold()
        case "externalid":
            return SyncedGroupRow.external_id == value
        case "members" | "members.value":
            return sa.exists().where(
                SyncedMemberRow.group_id == SyncedGroupRow.id,
                SyncedMemberRow.member_id == value,
            )
    raise not_valid(f"This server cannot look for `{term.path[:80]}`.", "invalidFilter")


def _field(path: str) -> str:
    """`emails[type eq "work"].value` and `emails` mean the same here: one address is kept to
    look for."""
    return path.rpartition(":")[2].lower() if "[" not in path else path.partition("[")[0].lower()


def _parts(ids: Sequence[str]) -> Iterator[Sequence[str]]:
    for start in range(0, len(ids), _PART):
        yield ids[start : start + _PART]


def _count(session: Session, column: Any) -> dict[str, int]:
    rows = session.execute(sa.select(column, sa.func.count()).group_by(column))
    return {str(name): int(number) for name, number in rows}
