"""Who may see a document: how it is kept, and what a change of it means (SRC-6).

Documents with the same access share one ``AccessRow``. It names people and groups by their
``IdentityRow``, so another name, or a match with the login of the company, changes no list.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.sources import (
    AccessState,
    DocumentAccess,
    Grant,
    Grantee,
    GranteeKind,
    GrantOrigin,
)
from nx_engine.modules.sources.connectors.permissions import Gate, Known, Who
from nx_engine.modules.sources.models import AccessRow, DocumentRow, IdentityRow, SourceRow

NOBODY_KNOWS = "Nobody has said yet who may see the documents of this source."
MEMBERS_KEPT = 10_000
"""A larger group is kept without its members (proposed)."""
IDS_AT_ONCE = 500

type Gates = Sequence[Sequence[Mapping[str, str]]]
"""As it is in the database: each entry has ``who``, ``kind``, ``origin`` and ``through``."""


@dataclass(frozen=True, slots=True)
class Given:
    """What is known now about one document."""

    access_id: str | None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class AccessChange:
    document_id: str
    version: int
    path: str
    is_first: bool
    """Nobody knew it before."""
    narrowed: bool
    """Somebody lost the access."""
    widened: bool

    @property
    def in_words(self) -> str:
        if self.narrowed and self.widened:
            return "Other people may see it than before."
        return "Fewer people may see it." if self.narrowed else "More people may see it."


def covers(new: Gates | None, old: Gates | None, gone: Collection[str] = ()) -> bool:
    """Whether everybody who passes ``old`` passes ``new`` too, as far as the lists show it.
    Who is in a group does not count here. ``gone`` are people and groups that were deleted."""
    before = [[it for it in gate if it["who"] not in gone] for gate in old or [[]]]
    return all(any(_lets_all_in(gate, other) for other in before) for gate in new or [[]])


def _lets_all_in(gate: Sequence[Mapping[str, str]], other: Sequence[Mapping[str, str]]) -> bool:
    kinds, others = {it["kind"] for it in gate}, {it["kind"] for it in other}
    if GranteeKind.ANYONE in kinds:
        return True
    if GranteeKind.COMPANY in kinds and GranteeKind.ANYONE not in others:
        return True
    return {it["who"] for it in other} <= {it["who"] for it in gate}


def login_of(row: IdentityRow) -> str | None:
    """Who this is at the login service of the company. What a person said counts first."""
    if row.matched_by is not None:
        return row.matched_login
    if row.kind == GranteeKind.PERSON:
        return row.mail.casefold() if row.mail else None
    if row.kind == GranteeKind.GROUP:
        return row.login_id or (row.mail.casefold() if row.mail else None)
    return None


class AccessBook:
    """Keeps the lists and the people of one source."""

    def __init__(self, source: SourceRow, now: datetime) -> None:
        self._source_id = source.id
        self._project_id = source.project_id
        self._now = now
        self._lists: dict[str, str] = {}
        self._people: dict[tuple[str, str], str] = {}
        self.seen: dict[tuple[str, str], Who] = {}
        """Everybody whom a source named since this was made."""

    def keep(self, session: Session, gates: Sequence[Gate], *, by_hand: bool = False) -> str:
        """The ID of the list with these gates."""
        kept: list[list[dict[str, str]]] = []
        for gate in gates:
            entries = {
                self._identity(session, granted.who): {
                    "kind": granted.who.kind.value,
                    "origin": granted.origin.value,
                    "through": granted.through,
                }
                for granted in gate
            }
            kept.append([{"who": who, **entries[who]} for who in sorted(entries)])
        text = json.dumps([by_hand, kept], sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(text.encode()).hexdigest()
        if digest not in self._lists:
            found = select(AccessRow.id).where(
                AccessRow.source_id == self._source_id, AccessRow.digest == digest
            )
            id_ = session.scalar(found)
            if id_ is None:
                row = AccessRow(
                    project_id=self._project_id,
                    source_id=self._source_id,
                    digest=digest,
                    gates={"gates": kept},
                    by_hand=by_hand,
                    made_at=self._now,
                )
                session.add(row)
                session.flush()
                id_ = row.id
            self._lists[digest] = id_
        return self._lists[digest]

    def _identity(self, session: Session, who: Who) -> str:
        key = (who.kind.value, who.key)
        if key not in self._people:
            found = select(IdentityRow).where(
                IdentityRow.source_id == self._source_id,
                IdentityRow.kind == who.kind,
                IdentityRow.key == who.key,
            )
            row = session.scalar(found)
            if row is None:
                row = IdentityRow(
                    project_id=self._project_id,
                    source_id=self._source_id,
                    kind=who.kind.value,
                    key=who.key,
                )
                session.add(row)
            row.name = who.name
            row.mail = who.mail
            row.login_id = who.login_id
            row.seen_at = self._now
            _mark_gone(row, is_gone=who.is_gone, now=self._now)
            session.flush()
            self._people[key] = row.id
            self.seen[key] = who
        return self._people[key]

    def learn(self, session: Session, who: Who, known: Known) -> None:
        """What the source says about somebody whom it named before."""
        row = session.get(IdentityRow, self._people.get((who.kind.value, who.key), ""))
        if row is None:
            return
        _mark_gone(row, is_gone=known.is_gone or who.is_gone, now=self._now)
        if known.members is not None:
            logins = sorted({it.mail.casefold() for it in known.members if it.mail})
            members: dict[str, Any] = {"count": len(known.members)}
            if len(logins) <= MEMBERS_KEPT:
                members["logins"] = logins
            row.members = members


def _mark_gone(row: IdentityRow, *, is_gone: bool, now: datetime) -> None:
    if not is_gone:
        row.gone_at = None
    elif row.gone_at is None:
        row.gone_at = now


def give(
    session: Session,
    documents: Mapping[str, Given],
    now: datetime,
    *,
    checked: bool = True,
) -> list[AccessChange]:
    """Saves who may see these documents, and says for whom something has changed."""
    changes: list[AccessChange] = []
    known: dict[str, Gates] = {}
    gone = _gone_among(session, documents)

    def gates_of(access_id: str | None) -> Gates | None:
        if access_id is None:
            return None
        if access_id not in known:
            known[access_id] = session.get_one(AccessRow, access_id).gates["gates"]
        return known[access_id]

    updates: list[dict[str, Any]] = []
    for row in _rows(session, documents):
        given = documents[row.id]
        fields: dict[str, Any] = {"id": row.id}
        if checked:
            fields["access_checked_at"] = now
        if given.note != row.access_note:
            fields["access_note"] = given.note
        if given.access_id != row.access_id:
            new, old = gates_of(given.access_id), gates_of(row.access_id)
            narrowed = not covers(new, old, gone)
            before = row.access_before_id or (row.access_id if narrowed else None)
            if before is not None and covers(new, gates_of(before), gone):
                before = None
            fields |= {"access_id": given.access_id, "access_before_id": before}
            if before is None:
                fields["access_narrowed_at"] = None
            elif narrowed:
                fields["access_narrowed_at"] = now
            widened = not covers(old, new, gone)
            is_first = row.access_id is None and row.access_before_id is None
            if narrowed or widened:
                changes.append(
                    AccessChange(row.id, row.version, row.path, is_first, narrowed, widened)
                )
        if len(fields) > 1:
            updates.append(fields)
    by_fields: dict[frozenset[str], list[dict[str, Any]]] = {}
    for fields in updates:
        by_fields.setdefault(frozenset(fields), []).append(fields)
    for some in by_fields.values():
        session.execute(update(DocumentRow), some)
    return changes


def _rows(session: Session, documents: Collection[str]) -> Iterable[Any]:
    columns = (
        DocumentRow.id,
        DocumentRow.version,
        DocumentRow.path,
        DocumentRow.access_id,
        DocumentRow.access_note,
        DocumentRow.access_before_id,
    )
    ids = list(documents)
    for start in range(0, len(ids), IDS_AT_ONCE):
        some = ids[start : start + IDS_AT_ONCE]
        yield from session.execute(select(*columns).where(DocumentRow.id.in_(some))).all()


def _gone_among(session: Session, documents: Collection[str]) -> set[str]:
    first = next(iter(documents), None)
    source_id = session.scalar(select(DocumentRow.source_id).where(DocumentRow.id == first))
    gone = select(IdentityRow.id).where(
        IdentityRow.source_id == source_id, IdentityRow.gone_at.is_not(None)
    )
    return set(session.scalars(gone))


def access_of(session: Session, document_ids: Collection[str]) -> dict[str, DocumentAccess]:
    """For other parts of the app. A document that is not there is not in the answer."""
    rows: list[Any] = []
    ids = list(dict.fromkeys(document_ids))
    for start in range(0, len(ids), IDS_AT_ONCE):
        columns = (
            DocumentRow.id,
            DocumentRow.access_id,
            DocumentRow.access_checked_at,
            DocumentRow.access_note,
            DocumentRow.access_narrowed_at,
        )
        some = ids[start : start + IDS_AT_ONCE]
        rows += session.execute(select(*columns).where(DocumentRow.id.in_(some))).all()
    lists = lists_of(session, {row.access_id for row in rows if row.access_id is not None})
    found = {}
    for row in rows:
        state, gates = lists.get(row.access_id or "", (AccessState.UNKNOWN, ()))
        note = (row.access_note or NOBODY_KNOWS) if state is AccessState.UNKNOWN else None
        found[row.id] = DocumentAccess(
            document_id=row.id,
            state=state,
            gates=gates,
            checked_at=row.access_checked_at,
            note=note,
            narrowed_at=row.access_narrowed_at,
        )
    return found


def lists_of(
    session: Session, access_ids: Collection[str]
) -> dict[str, tuple[AccessState, tuple[tuple[Grant, ...], ...]]]:
    rows: list[AccessRow] = []
    ids = sorted(access_ids)
    for start in range(0, len(ids), IDS_AT_ONCE):
        some = ids[start : start + IDS_AT_ONCE]
        rows += session.scalars(select(AccessRow).where(AccessRow.id.in_(some)))
    people = {entry["who"] for row in rows for gate in row.gates["gates"] for entry in gate}
    grantees = grantees_of(session, people)
    return {
        row.id: (
            AccessState.BY_HAND if row.by_hand else AccessState.KNOWN,
            tuple(
                tuple(
                    Grant(grantees[it["who"]], GrantOrigin(it["origin"]), it["through"])
                    for it in gate
                )
                for gate in row.gates["gates"]
            ),
        )
        for row in rows
    }


def grantees_of(session: Session, identity_ids: Collection[str]) -> dict[str, Grantee]:
    found = {}
    ids = sorted(identity_ids)
    for start in range(0, len(ids), IDS_AT_ONCE):
        some = ids[start : start + IDS_AT_ONCE]
        for row in session.scalars(select(IdentityRow).where(IdentityRow.id.in_(some))):
            found[row.id] = as_grantee(row)
    return found


def as_grantee(row: IdentityRow) -> Grantee:
    logins = (row.members or {}).get("logins")
    return Grantee(
        id=row.id,
        kind=GranteeKind(row.kind),
        name=row.name,
        mail=row.mail,
        login=login_of(row),
        members=tuple(logins) if logins is not None else None,
        is_gone=row.gone_at is not None,
    )
