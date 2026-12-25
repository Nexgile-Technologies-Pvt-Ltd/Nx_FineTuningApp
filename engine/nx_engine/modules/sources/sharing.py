"""What people see and enter about who may see the documents of a source (SRC-6)."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import Actor
from nx_engine.contracts.sources import (
    DEFAULT_LIMIT,
    TOPIC_DOCUMENT_CHANGED,
    ChangeKind,
    DocumentAccess,
    DocumentChange,
    DocumentNotFoundError,
    DocumentState,
    Grant,
    Grantee,
    GranteeKind,
    GrantOrigin,
    SourcesError,
)
from nx_engine.modules.sources.access import (
    NOBODY_KNOWS,
    AccessBook,
    AccessChange,
    Given,
    access_of,
    as_grantee,
    give,
    lists_of,
    login_of,
)
from nx_engine.modules.sources.connectors.permissions import COMPANY, Gate, Granted, Who
from nx_engine.modules.sources.models import AccessRow, DocumentRow, IdentityRow, SourceRow
from nx_engine.modules.sources.ports import Ports

TELLING_KINDS = frozenset({"sharepoint", "google_drive", "confluence"})
"""The kinds of source that say who may see each document."""
MOST_ENTRIES = 200
"""People and groups that one source can have by hand (proposed)."""
_LISTS_SHOWN = 20
_NAMES_IN_THE_LOG = 280
_IN_USE = (
    DocumentRow.digest.is_not(None),
    DocumentRow.is_archive.is_(False),
    DocumentRow.state.not_in([DocumentState.DELETED, DocumentState.EXCLUDED]),
)


class Audience(StrEnum):
    """What a person can enter for the documents whose source does not say it."""

    NOT_SAID = "not_said"
    """They count as restricted, and the app keeps asking."""
    PROJECT = "project"
    """Nobody but the people of the project in this app."""
    CHOSEN = "chosen"
    """These people and groups."""
    COMPANY = "company"
    """Everybody in the company."""


class SharingError(SourcesError):
    code = "sources.sharing_not_valid"
    status = 422


class IdentityNotFoundError(SourcesError):
    code = "sources.identity_not_found"
    status = 404


@dataclass(frozen=True, slots=True)
class SharedList:
    """Documents with the same access."""

    count: int
    gates: tuple[tuple[Grant, ...], ...]
    is_by_hand: bool


@dataclass(frozen=True, slots=True)
class SharingOverview:
    source_tells: bool
    audience: Audience
    people: tuple[str, ...]
    groups: tuple[str, ...]
    known: int
    by_hand: int
    unknown: int
    reasons: Mapping[str, int]
    """Why the access is not known, and for how many documents."""
    lists: tuple[SharedList, ...]
    """The ones with the most documents."""
    list_count: int
    open_matches: int
    """People and groups of whom nobody knows who they are at the login of the company."""
    narrowed: int
    """Documents that somebody could see before and may not see now."""
    checked_at: datetime | None
    problem: Mapping[str, str] | None

    @property
    def needs_an_answer(self) -> bool:
        return self.unknown > 0 and self.audience is Audience.NOT_SAID


@dataclass(frozen=True, slots=True)
class Identity:
    grantee: Grantee
    matched_by: str | None
    matched_at: datetime | None
    is_there: bool | None
    """Whether the login service knows them. ``None`` when the app cannot ask it."""
    suggestion: str | None
    """A group of the login service with the same name. A person has to confirm it."""


@dataclass(frozen=True, slots=True)
class Narrowed:
    document_id: str
    name: str
    path: str
    source_id: str
    source_name: str
    at: datetime
    lost: tuple[str, ...]
    """The names of the people and groups without access now, or of everybody."""


@dataclass(frozen=True, slots=True)
class Entered:
    """What a person says about a source. Make it with ``Entered.checked``."""

    audience: Audience = Audience.NOT_SAID
    people: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()

    @classmethod
    def of(cls, source: SourceRow) -> Entered:
        kept = source.sharing
        return cls(
            Audience(kept.get("audience", Audience.NOT_SAID)),
            tuple(kept.get("people", ())),
            tuple(kept.get("groups", ())),
        )

    @classmethod
    def checked(
        cls, audience: Audience, people: Sequence[str] = (), groups: Sequence[str] = ()
    ) -> Entered:
        if audience is not Audience.CHOSEN:
            return cls(audience)
        addresses = tuple(sorted({it.strip().casefold() for it in people} - {""}))
        names = tuple(sorted({it.strip() for it in groups} - {""}))
        if not addresses and not names:
            raise SharingError(
                "No person and no group is named.",
                "Name at least one, or choose “Only the people of this project”.",
            )
        strange = next((it for it in addresses if not _is_address(it)), None)
        if strange is not None:
            raise SharingError(
                f"“{strange[:80]}” is not an email address.",
                "Enter the address that this person signs in with, such as ana@company.example.",
            )
        if len(addresses) + len(names) > MOST_ENTRIES:
            raise SharingError(
                f"These are more than {MOST_ENTRIES} people and groups.",
                "Name groups in place of single people.",
            )
        return cls(audience, addresses, names)

    def gates(self) -> tuple[Gate, ...] | None:
        match self.audience:
            case Audience.NOT_SAID:
                return None
            case Audience.PROJECT:
                return ((),)
            case Audience.COMPANY:
                return ((Granted(COMPANY, GrantOrigin.BY_HAND),),)
        people = [Who(GranteeKind.PERSON, f"hand/{it}", it, it) for it in self.people]
        groups = [Who(GranteeKind.GROUP, f"hand/{it}", it, login_id=it) for it in self.groups]
        return (tuple(Granted(who, GrantOrigin.BY_HAND) for who in [*people, *groups]),)


class Sharing:
    """``SourcesService.sharing`` is the one of a workspace."""

    def __init__(self, ports: Ports) -> None:
        self._ports = ports

    # For other parts of the app

    def access(self, document_ids: Collection[str]) -> Mapping[str, DocumentAccess]:
        with self._ports.read_session() as session:
            found = access_of(session, document_ids)
        missing = next((it for it in document_ids if it not in found), None)
        if missing is not None:
            raise DocumentNotFoundError(
                f"There is no document with the ID {missing}.",
                "Load the list of documents again. The document may belong to another project.",
            )
        return found

    # One source

    @staticmethod
    def needs_audience(source: SourceRow) -> bool:
        """Nobody can say who may see its documents before a person has entered it."""
        not_said = Entered.of(source).audience is Audience.NOT_SAID
        return not_said and source.kind not in TELLING_KINDS

    def overview(self, source_id: str) -> SharingOverview:
        here = (DocumentRow.source_id == source_id, *_IN_USE)
        with self._ports.read_session() as session:
            source = session.get_one(SourceRow, source_id)
            counted = session.execute(
                select(DocumentRow.access_id, func.count())
                .where(*here)
                .group_by(DocumentRow.access_id)
                .order_by(func.count().desc())
            ).all()
            by_list = {access_id: count for access_id, count in counted if access_id is not None}
            shown = list(by_list)[:_LISTS_SHOWN]
            lists = lists_of(session, shown)
            by_hand = set(
                session.scalars(
                    select(AccessRow.id).where(
                        AccessRow.source_id == source_id, AccessRow.by_hand.is_(True)
                    )
                )
            )
            reasons = session.execute(
                select(DocumentRow.access_note, func.count())
                .where(*here, DocumentRow.access_id.is_(None))
                .group_by(DocumentRow.access_note)
                .order_by(func.count().desc())
                .limit(_LISTS_SHOWN)
            ).all()
            narrowed = session.scalar(
                select(func.count())
                .select_from(DocumentRow)
                .where(*here, DocumentRow.access_narrowed_at.is_not(None))
            )
            open_matches = len(self._open(session, source_id))
        entered = Entered.of(source)
        entered_count = sum(count for id_, count in by_list.items() if id_ in by_hand)
        checked_at = source.sharing.get("checked_at")
        return SharingOverview(
            source_tells=source.kind in TELLING_KINDS,
            audience=entered.audience,
            people=entered.people,
            groups=entered.groups,
            known=sum(by_list.values()) - entered_count,
            by_hand=entered_count,
            unknown=sum(count for access_id, count in counted if access_id is None),
            reasons={note or NOBODY_KNOWS: count for note, count in reasons},
            lists=tuple(SharedList(by_list[id_], lists[id_][1], id_ in by_hand) for id_ in shown),
            list_count=len(by_list),
            open_matches=open_matches,
            narrowed=narrowed or 0,
            checked_at=datetime.fromisoformat(checked_at) if checked_at else None,
            problem=source.sharing.get("problem"),
        )

    def enter(self, source_id: str, entered: Entered, *, actor: Actor | None = None) -> None:
        """Counts for every document whose source does not say who may see it, from now on."""
        now = self._ports.now()
        with self._ports.session() as session:
            source = session.get_one(SourceRow, source_id)
            before = Entered.of(source)
            if entered == before:
                return
            gates = entered.gates()
            book = AccessBook(source, now)
            access_id = None if gates is None else book.keep(session, gates, by_hand=True)
            source.sharing = {
                **source.sharing,
                "audience": entered.audience.value,
                "people": list(entered.people),
                "groups": list(entered.groups),
                "access_id": access_id,
            }
            changes = give_by_hand(session, source_id, now)
            self._ports.security.audit.record(
                "sources.access_entered",
                "source",
                source_id,
                {
                    "old_audience": before.audience.value,
                    "new_audience": entered.audience.value,
                    "old_names": _in_the_log([*before.people, *before.groups]),
                    "new_names": _in_the_log([*entered.people, *entered.groups]),
                    "document_count": len(changes),
                    "narrowed_count": sum(change.narrowed for change in changes),
                },
                project_id=source.project_id,
                actor=actor,
                session=session,
            )
            project_id = source.project_id
        self.announce(project_id, source_id, changes, now)

    def announce(
        self, project_id: str, source_id: str, changes: Iterable[AccessChange], at: datetime
    ) -> None:
        for change in changes:
            data = as_document_change(project_id, source_id, change, at)
            self._ports.events.publish(TOPIC_DOCUMENT_CHANGED, data.as_dict())

    # Who somebody is

    def identities(
        self,
        source_id: str,
        *,
        only_open: bool = False,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[Identity], str | None]:
        """The people and groups with access to a document of this source."""
        with self._ports.read_session() as session:
            if only_open:
                chosen = self._open(session, source_id)
            else:
                chosen = self._in_use(session, source_id)
            found = (
                select(IdentityRow)
                .where(IdentityRow.id.in_(chosen))
                .order_by(IdentityRow.id)
                .limit(limit + 1)
            )
            if cursor is not None:
                found = found.where(IdentityRow.id > cursor)
            rows = list(session.scalars(found))
            shown = [(as_grantee(row), row.matched_by, row.matched_at) for row in rows[:limit]]
        directory = self._ports.directory()
        logins = {grantee.login for grantee, _, _ in shown if grantee.login}
        there = directory.find(logins) if directory is not None else None
        groups = (
            {group.name.casefold(): group.login for group in directory.groups()}
            if directory is not None
            else {}
        )
        return [
            Identity(
                grantee,
                matched_by,
                matched_at,
                is_there=None if there is None or not grantee.login else grantee.login in there,
                suggestion=groups.get(grantee.name.casefold())
                if grantee.kind is GranteeKind.GROUP and matched_by is None and not grantee.login
                else None,
            )
            for grantee, matched_by, matched_at in shown
        ], rows[limit - 1].id if len(rows) > limit else None

    def match(
        self, identity_id: str, login: str | None, *, undo: bool = False, actor: Actor | None = None
    ) -> Identity:
        """Says who somebody at a source is at the login of the company. Without a ``login`` it is
        nobody there. ``undo`` goes back to what the app finds by itself."""
        now = self._ports.now()
        who = actor or self._ports.security.identity.current()
        with self._ports.session() as session:
            row = session.get(IdentityRow, identity_id)
            if row is None:
                raise IdentityNotFoundError(
                    "There is no such person or group at this source.", "Load the list again."
                )
            if row.kind not in {GranteeKind.PERSON, GranteeKind.GROUP}:
                raise SharingError("This entry is not a person or a group.", "Nothing to do.")
            before = login_of(row)
            row.matched_login = None if undo else _clean_login(row, login)
            row.matched_by = None if undo else who.name
            row.matched_at = None if undo else now
            after = login_of(row)
            affected = self._documents_of(session, row) if before != after else []
            self._ports.security.audit.record(
                "sources.identity_matched",
                "source",
                row.source_id,
                {
                    "identity": row.name[:_NAMES_IN_THE_LOG],
                    "kind": row.kind,
                    "old_login": before,
                    "new_login": after,
                    "document_count": len(affected),
                },
                project_id=row.project_id,
                actor=actor,
                session=session,
            )
            source_id, project_id = row.source_id, row.project_id
        self.announce(
            project_id,
            source_id,
            (
                AccessChange(id_, version, path, False, before is not None, after is not None)
                for id_, version, path in affected
            ),
            now,
        )
        return self._identity(identity_id)

    def _identity(self, identity_id: str) -> Identity:
        with self._ports.read_session() as session:
            row = session.get_one(IdentityRow, identity_id)
            grantee, by, at = as_grantee(row), row.matched_by, row.matched_at
        directory = self._ports.directory()
        there = None
        if directory is not None and grantee.login:
            there = grantee.login in directory.find([grantee.login])
        return Identity(grantee, by, at, there, None)

    @staticmethod
    def _in_use(session: Session, source_id: str) -> set[str]:
        lists = select(AccessRow.gates).where(
            AccessRow.id.in_(
                select(DocumentRow.access_id)
                .where(DocumentRow.source_id == source_id, *_IN_USE)
                .distinct()
            )
        )
        return {
            entry["who"]
            for kept in session.scalars(lists)
            for gate in kept["gates"]
            for entry in gate
        }

    def _open(self, session: Session, source_id: str) -> set[str]:
        found = select(IdentityRow).where(
            IdentityRow.id.in_(self._in_use(session, source_id)),
            IdentityRow.kind.in_([GranteeKind.PERSON, GranteeKind.GROUP]),
            IdentityRow.matched_by.is_(None),
            IdentityRow.gone_at.is_(None),
        )
        return {row.id for row in session.scalars(found) if login_of(row) is None}

    @staticmethod
    def _documents_of(session: Session, identity: IdentityRow) -> list[tuple[str, int, str]]:
        lists = [
            row.id
            for row in session.scalars(
                select(AccessRow).where(AccessRow.source_id == identity.source_id)
            )
            if any(it["who"] == identity.id for gate in row.gates["gates"] for it in gate)
        ]
        found = select(DocumentRow.id, DocumentRow.version, DocumentRow.path).where(
            DocumentRow.access_id.in_(lists), *_IN_USE
        )
        return [(id_, version, path) for id_, version, path in session.execute(found)]

    # What fewer people may see now

    def narrowed(
        self,
        project_id: str,
        *,
        source_id: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[Narrowed], str | None]:
        conditions: list[ColumnElement[bool]] = [
            DocumentRow.project_id == project_id,
            DocumentRow.access_narrowed_at.is_not(None),
        ]
        if source_id is not None:
            conditions.append(DocumentRow.source_id == source_id)
        if cursor is not None:
            conditions.append(DocumentRow.id > cursor)
        found = (
            select(DocumentRow, SourceRow.name)
            .join(SourceRow, SourceRow.id == DocumentRow.source_id)
            .where(*conditions, *_IN_USE)
            .order_by(DocumentRow.id)
            .limit(limit + 1)
        )
        with self._ports.read_session() as session:
            rows = session.execute(found).all()
            ids = {row.access_id for row, _ in rows} | {row.access_before_id for row, _ in rows}
            lists = lists_of(session, {id_ for id_ in ids if id_ is not None})
            nobody: tuple[tuple[Grant, ...], ...] = ((),)
            items = []
            for row, name in rows[:limit]:
                before, after = (
                    lists[id_][1] if id_ is not None else nobody
                    for id_ in (row.access_before_id, row.access_id)
                )
                at = row.access_narrowed_at
                assert at is not None  # by the condition
                lost = who_lost(before, after)
                items.append(Narrowed(row.id, row.name, row.path, row.source_id, name, at, lost))
        return items, items[-1].document_id if len(rows) > limit else None

    def settle(
        self,
        project_id: str,
        document_ids: Collection[str],
        reason: str,
        as_of: datetime,
        *,
        actor: Actor | None = None,
    ) -> int:
        """A person has looked at what was made from these documents. They are marked again when
        somebody else loses the access. ``as_of`` keeps what happened after they had looked."""
        reason = reason.strip()
        if not reason:
            raise SharingError("There is no reason.", "Write in a few words what you did.")
        found = select(DocumentRow).where(
            DocumentRow.project_id == project_id,
            DocumentRow.id.in_(document_ids),
            DocumentRow.access_narrowed_at <= as_of,
        )
        with self._ports.session() as session:
            rows = list(session.scalars(found))
            for row in rows:
                row.access_narrowed_at = row.access_before_id = None
                self._ports.security.audit.record(
                    "sources.narrowing_settled",
                    "document",
                    row.id,
                    {"path": row.path[:_NAMES_IN_THE_LOG], "reason": reason[:_NAMES_IN_THE_LOG]},
                    project_id=project_id,
                    actor=actor,
                    session=session,
                )
        return len(rows)


def give_by_hand(session: Session, source_id: str, now: datetime) -> list[AccessChange]:
    """Brings every document whose source says nothing to what a person entered."""
    entered = session.get_one(SourceRow, source_id).sharing.get("access_id")
    by_hand = select(AccessRow.id).where(
        AccessRow.source_id == source_id, AccessRow.by_hand.is_(True)
    )
    found = select(DocumentRow.id, DocumentRow.access_id, DocumentRow.access_note).where(
        DocumentRow.source_id == source_id,
        DocumentRow.digest.is_not(None),
        DocumentRow.state != DocumentState.DELETED,
        or_(DocumentRow.access_id.is_(None), DocumentRow.access_id.in_(by_hand)),
    )
    others = {
        row.id: Given(entered, row.access_note)
        for row in session.execute(found)
        if row.access_id != entered
    }
    return give(session, others, now, checked=False) if others else []


def as_document_change(
    project_id: str, source_id: str, change: AccessChange, at: datetime
) -> DocumentChange:
    return DocumentChange(
        document_id=change.document_id,
        project_id=project_id,
        source_id=source_id,
        kind=ChangeKind.AUDIENCE_CHANGED,
        version=change.version,
        at=at,
        reason=change.in_words,
        narrowed=change.narrowed,
    )


def who_lost(before: Sequence[Sequence[Grant]], now: Sequence[Sequence[Grant]]) -> tuple[str, ...]:
    """Everybody named before who does not pass every gate now. Not who is in which group."""
    named = {grant.grantee.id: grant.grantee for gate in before for grant in gate}
    lost = []
    for grantee in named.values():
        for gate in now:
            kinds = {grant.grantee.kind for grant in gate}
            passes = (
                GranteeKind.ANYONE in kinds
                or (GranteeKind.COMPANY in kinds and grantee.kind is not GranteeKind.ANYONE)
                or any(grant.grantee.id == grantee.id for grant in gate)
            )
            if not passes and not grantee.is_gone:
                lost.append(grantee.name)
                break
    return tuple(sorted(lost))


def _is_address(text: str) -> bool:
    name, at, domain = text.rpartition("@")
    return bool(name and at and domain) and " " not in text and len(text) <= 254


def _clean_login(row: IdentityRow, login: str | None) -> str | None:
    login = (login or "").strip()
    if not login:
        return None
    if row.kind == GranteeKind.PERSON:
        login = login.casefold()
        if not _is_address(login):
            raise SharingError(
                f"“{login[:80]}” is not an email address.",
                "Enter the address that this person signs in with, such as ana@company.example.",
            )
    return login[:254]


def _in_the_log(names: Sequence[str]) -> str:
    return ", ".join(names)[:_NAMES_IN_THE_LOG]
