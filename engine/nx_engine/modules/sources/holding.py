"""What is held back at each source, and what a person decides about it (SRC-10).

All that one sync brought is one batch, so that a person can release a yearly change of many
files with one decision, and reject a bad batch the same way.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import Actor
from nx_engine.contracts.sources import (
    DEFAULT_LIMIT,
    TOPIC_DOCUMENT_CHANGED,
    ChangeKind,
    DocumentChange,
    DocumentState,
    SourcesError,
)
from nx_engine.modules.sources.approval import place_of
from nx_engine.modules.sources.connect import UPLOADS
from nx_engine.modules.sources.held import HeldState
from nx_engine.modules.sources.models import (
    DocumentRow,
    HeldRow,
    SourceRow,
    SyncRow,
    VersionRow,
)
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.review import Result, clean_reason
from nx_engine.modules.sources.states import BY_PERSON, settle_again
from nx_engine.modules.sources.unusual import HoldRules, Normal, normal_activity
from nx_engine.modules.sources.versions import corrections_of, use_version

MAX_LIMIT_OF_CHANGES = 1_000_000
_AT_ONCE = 200
"""Decisions that are saved in one step, so that nobody waits long for the database."""
_NAMES_IN_THE_LOG = 280


type _Held = tuple[HeldRow, DocumentRow, VersionRow]


class HoldAction(StrEnum):
    RELEASE = "release"
    REJECT = "reject"


class HoldingError(SourcesError):
    code = "sources.holding_not_valid"
    status = 422


@dataclass(slots=True)
class Batch:
    """What one sync brought and what still waits for a decision."""

    source_id: str
    source_name: str
    sync_id: str
    started_at: datetime
    activity: Mapping[str, Any] | None
    waiting: int = 0
    replaces: int = 0
    """So many of them have an earlier version that stays in use."""
    reasons: Counter[str] = field(default_factory=Counter)
    people: Counter[str | None] = field(default_factory=Counter)
    names: dict[str, str] = field(default_factory=dict)
    new_people: set[str] = field(default_factory=set)
    types: Counter[str] = field(default_factory=Counter)
    new_types: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class HeldDocument:
    held: HeldRow
    document: DocumentRow
    version: VersionRow
    can_decide: bool


@dataclass(frozen=True, slots=True)
class Settings:
    """The rules of one source, beside what is normal there."""

    rules: HoldRules
    is_first: bool
    """No sync has taught the app yet what is normal at this place."""
    normal: Normal
    limit: int
    documents: int
    other_people: Mapping[str, str]
    """People whose files were held back, and who are not approved."""
    other_types: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Change:
    """Only what is given changes. ``set_values`` has fields of ``HoldRules``."""

    set_values: Mapping[str, Any] = field(default_factory=dict)
    add_people: Mapping[str, str] = field(default_factory=dict)
    remove_people: Sequence[str] = ()
    add_types: Sequence[str] = ()
    remove_types: Sequence[str] = ()


_CAN_BE_SET = frozenset(
    {"check_people", "check_types", "check_volume", "volume_limit", "check_rewrites"}
)
_NOT_THERE = (DocumentState.DELETED, DocumentState.EXCLUDED)
_WAITS = and_(
    HeldRow.state == HeldState.HELD,
    DocumentRow.held_version == HeldRow.version,
    DocumentRow.state.not_in(_NOT_THERE),
)
_WAS_REJECTED = and_(
    HeldRow.state == HeldState.REJECTED,
    DocumentRow.held_version == HeldRow.version,
    or_(DocumentRow.state.not_in(_NOT_THERE), DocumentRow.state_code == BY_PERSON),
)
"""Rejected, and the source still has the same content. A person can change their mind."""
_ITS_DOCUMENT = DocumentRow.id == HeldRow.document_id
_ITS_VERSION = and_(
    VersionRow.document_id == HeldRow.document_id, VersionRow.version == HeldRow.version
)


class Holding:
    """``SourcesService.holding`` is the one of a workspace."""

    def __init__(self, ports: Ports, start_reading: Callable[[str, str], str]) -> None:
        self._ports = ports
        self._start_reading = start_reading

    # What waits

    def count(self, project_id: str, source_id: str | None = None) -> int:
        found = (
            select(func.count())
            .select_from(HeldRow)
            .join(DocumentRow, _ITS_DOCUMENT)
            .where(HeldRow.project_id == project_id, _WAITS)
        )
        if source_id is not None:
            found = found.where(HeldRow.source_id == source_id)
        with self._ports.read_session() as session:
            return session.scalar(found) or 0

    def batches(self, project_id: str) -> list[Batch]:
        """The newest first."""
        found = (
            select(
                HeldRow.source_id,
                HeldRow.sync_id,
                HeldRow.reasons,
                HeldRow.changed_by,
                HeldRow.changed_by_name,
                HeldRow.previous_version,
                VersionRow.media_type,
            )
            .join(DocumentRow, _ITS_DOCUMENT)
            .join(VersionRow, _ITS_VERSION)
            .where(HeldRow.project_id == project_id, _WAITS)
        )
        batches: dict[str, Batch] = {}
        rules: dict[str, HoldRules] = {}
        with self._ports.read_session() as session:
            for row in session.execute(found):
                batch = batches.get(row.sync_id)
                if batch is None:
                    source = session.get_one(SourceRow, row.source_id)
                    sync = session.get_one(SyncRow, row.sync_id)
                    rules[source.id] = HoldRules.from_dict(source.holding)
                    batch = batches[row.sync_id] = Batch(
                        source.id, source.name, sync.id, sync.started_at, sync.activity
                    )
                _count(batch, row, rules[row.source_id])
        return sorted(batches.values(), key=lambda batch: batch.sync_id, reverse=True)

    def documents(
        self,
        project_id: str,
        *,
        sync_id: str | None = None,
        decided: bool = False,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[HeldDocument], str | None]:
        """What waits, in the order in which it came. Or what was decided, the newest first."""
        can_decide = or_(_WAITS, _WAS_REJECTED)
        found = (
            select(HeldRow, DocumentRow, VersionRow, can_decide)
            .join(DocumentRow, _ITS_DOCUMENT)
            .join(VersionRow, _ITS_VERSION)
            .where(HeldRow.project_id == project_id)
            .limit(limit + 1)
        )
        if sync_id is not None:
            found = found.where(HeldRow.sync_id == sync_id)
        if decided:
            found = found.where(HeldRow.state.in_([HeldState.RELEASED, HeldState.REJECTED]))
            found = found.order_by(HeldRow.id.desc())
        else:
            found = found.where(_WAITS).order_by(HeldRow.id)
        if cursor is not None:
            found = found.where(HeldRow.id < cursor if decided else HeldRow.id > cursor)
        with self._ports.read_session() as session:
            rows = [HeldDocument(*row) for row in session.execute(found)]
        return rows[:limit], rows[limit - 1].held.id if len(rows) > limit else None

    # The decision

    def decide(
        self,
        project_id: str,
        sync_id: str,
        action: HoldAction,
        reason: str,
        as_of: datetime,
        *,
        held_ids: Sequence[str] = (),
        approve_people: bool = False,
        approve_types: bool = False,
        actor: Actor | None = None,
    ) -> Result:
        """About a whole batch, or about the documents of it that were chosen.

        What was held back after ``as_of`` is left as it is, because the person has not seen it.
        A document that was rejected before can be chosen as well.
        """
        words = clean_reason(reason)
        of_batch = (HeldRow.project_id == project_id, HeldRow.sync_id == sync_id)
        if held_ids:
            wanted = list(dict.fromkeys(held_ids))
        else:
            waiting = select(HeldRow.id).join(DocumentRow, _ITS_DOCUMENT).where(*of_batch, _WAITS)
            with self._ports.read_session() as session:
                wanted = list(session.scalars(waiting.order_by(HeldRow.id)))
        done, source_id, must_read = 0, "", False
        for some in batched(wanted, _AT_ONCE):
            changes: list[DocumentChange] = []
            with self._ports.session() as session:
                found = _chosen(session, some, as_of, *of_batch)
                if not found:
                    continue
                source = session.get_one(SourceRow, found[0][0].source_id)
                source_id = source.id
                for held, row, version in found:
                    if action is HoldAction.RELEASE:
                        changes.append(self._release(session, held, row, version))
                        must_read |= row.state == DocumentState.STORED
                    else:
                        self._reject(held, row, version, words)
                    self._note(held, words, actor)
                if action is HoldAction.RELEASE and (approve_people or approve_types):
                    self._approve(session, source, found, approve_people, approve_types, actor)
                self._ports.security.audit.record(
                    _ACTIONS[action],
                    "source",
                    source.id,
                    {
                        "sync_id": sync_id,
                        "document_count": len(found),
                        "decided_together_count": len(wanted),
                        "reason": words,
                    },
                    project_id=project_id,
                    actor=actor,
                    session=session,
                )
                done += len(found)
            for change in changes:
                self._ports.events.publish(TOPIC_DOCUMENT_CHANGED, change.as_dict())
        job_id = self._start_reading(project_id, source_id) if must_read else None
        return Result(done, len(wanted) - done, job_id)

    def _release(
        self, session: Session, held: HeldRow, row: DocumentRow, version: VersionRow
    ) -> DocumentChange:
        now = self._ports.now()
        previous = None
        if row.version != version.version:
            previous = row.version
            if version.ready_at is None:
                before = session.get(VersionRow, (row.id, row.version))
                version.corrections_from = corrections_of(before)
            use_version(row, version)
            kind = ChangeKind.CHANGED
        else:
            was_ready = select(VersionRow.version).where(
                VersionRow.document_id == row.id, VersionRow.ready_at.is_not(None)
            )
            is_known = session.scalars(was_ready).first() is not None
            kind = ChangeKind.RESTORED if is_known else ChangeKind.ADDED
        row.held_version = None
        held.state = HeldState.RELEASED
        settle_again(session, row, now)
        return _change(row, kind, now, previous)

    def _reject(self, held: HeldRow, row: DocumentRow, version: VersionRow, reason: str) -> None:
        """Nobody has heard of this content, so there is nothing to announce."""
        held.state = HeldState.REJECTED
        if row.version != version.version:
            return  # The version that is in use stays.
        row.state = DocumentState.EXCLUDED
        row.state_code = BY_PERSON
        row.state_reason = f"Rejected by a person: {reason}"
        row.state_next_step = "Take it back if you need this document. It is held back then."
        row.changed_at = self._ports.now()

    def _note(self, held: HeldRow, reason: str, actor: Actor | None) -> None:
        held.decided_at = self._ports.now()
        held.decided_by = (actor or self._ports.security.identity.current()).name
        held.decision_reason = reason

    def _approve(
        self,
        session: Session,
        source: SourceRow,
        released: Sequence[_Held],
        people: bool,
        types: bool,
        actor: Actor | None,
    ) -> None:
        change = Change(
            add_people={
                held.changed_by: held.changed_by_name or held.changed_by
                for held, _, _ in released
                if people and held.changed_by is not None
            },
            add_types=[version.media_type for _, _, version in released if types],
        )
        self._change(session, source, change, actor)

    # The rules of a source

    def settings(self, source_id: str) -> Settings:
        with self._ports.read_session() as session:
            source = session.get_one(SourceRow, source_id)
            rules = HoldRules.from_dict(source.holding)
            normal = normal_activity(session, source_id, self._ports.now())
            documents = session.scalar(
                select(func.count())
                .select_from(DocumentRow)
                .where(
                    DocumentRow.source_id == source_id,
                    DocumentRow.archive_id.is_(None),
                    DocumentRow.digest.is_not(None),
                    DocumentRow.state.not_in(_NOT_THERE),
                )
            )
            others = session.execute(
                select(HeldRow.changed_by, HeldRow.changed_by_name, VersionRow.media_type)
                .join(VersionRow, _ITS_VERSION)
                .where(HeldRow.source_id == source_id, HeldRow.state != HeldState.REPLACED)
                .distinct()
            ).all()
        return Settings(
            rules=rules,
            is_first=rules.learned_for != place_of(source),
            normal=normal,
            limit=normal.limit(rules.volume_limit, documents or 0),
            documents=documents or 0,
            other_people={
                key: name or key
                for key, name, _ in others
                if key is not None and key not in rules.people
            },
            other_types=tuple(sorted({found for _, _, found in others} - set(rules.types))),
        )

    def change_settings(
        self, source_id: str, change: Change, *, actor: Actor | None = None
    ) -> None:
        """Counts from the next sync on."""
        limit = change.set_values.get("volume_limit")
        if limit is not None and not 0 <= limit <= MAX_LIMIT_OF_CHANGES:
            raise HoldingError(
                f"The limit is a number from 0 to {MAX_LIMIT_OF_CHANGES:,}.",
                "Choose for example 50, or leave it empty for the automatic limit.",
            )
        with self._ports.session() as session:
            source = session.get_one(SourceRow, source_id)
            if source.kind == UPLOADS:
                raise HoldingError(
                    "Uploads are never held back, because a person chose each file.",
                    "Nothing to do.",
                )
            self._change(session, source, change, actor)

    def _change(
        self, session: Session, source: SourceRow, change: Change, actor: Actor | None
    ) -> None:
        old = HoldRules.from_dict(source.holding)
        assert change.set_values.keys() <= _CAN_BE_SET
        gone_people, gone_types = set(change.remove_people), set(change.remove_types)
        new = replace(old, **change.set_values).approve(change.add_people, change.add_types)
        new = replace(
            new,
            people={key: name for key, name in new.people.items() if key not in gone_people},
            types=tuple(found for found in new.types if found not in gone_types),
        )
        new = replace(
            new,
            people_chosen=old.people_chosen or bool(gone_people),
            types_chosen=old.types_chosen or bool(gone_types),
        )
        if new == old:
            return
        source.holding = new.as_dict()
        details: dict[str, str | int | bool | None] = {}
        for name in sorted(_CAN_BE_SET):
            before, after = getattr(old, name), getattr(new, name)
            if before != after:
                details[f"old_{name}"], details[f"new_{name}"] = _said(before), _said(after)
        for name, some in (
            ("people_approved", _missing_in(old.people, new.people)),
            ("people_taken_off", _missing_in(new.people, old.people)),
            ("types_approved", sorted(set(new.types) - set(old.types))),
            ("types_taken_off", sorted(set(old.types) - set(new.types))),
        ):
            if some:
                details[name] = ", ".join(some)[:_NAMES_IN_THE_LOG]
                details[f"{name}_count"] = len(some)
        self._ports.security.audit.record(
            "sources.holding_changed",
            "source",
            source.id,
            details,
            project_id=source.project_id,
            actor=actor,
            session=session,
        )


_ACTIONS = {
    HoldAction.RELEASE: "sources.held_released",
    HoldAction.REJECT: "sources.held_rejected",
}


def _chosen(
    session: Session, ids: Sequence[str], as_of: datetime, *conditions: ColumnElement[bool]
) -> list[_Held]:
    found = (
        select(HeldRow, DocumentRow, VersionRow)
        .join(DocumentRow, _ITS_DOCUMENT)
        .join(VersionRow, _ITS_VERSION)
        .where(
            *conditions,
            HeldRow.id.in_(ids),
            HeldRow.held_at <= as_of,
            or_(_WAITS, _WAS_REJECTED),
        )
        .order_by(HeldRow.id)
    )
    return [(held, row, version) for held, row, version in session.execute(found)]


def _count(batch: Batch, row: Any, rules: HoldRules) -> None:
    batch.waiting += 1
    batch.replaces += row.previous_version is not None
    batch.reasons.update(row.reasons.keys())
    batch.people[row.changed_by] += 1
    if row.changed_by is not None:
        batch.names[row.changed_by] = row.changed_by_name or row.changed_by
        if row.changed_by not in rules.people:
            batch.new_people.add(row.changed_by)
    batch.types[row.media_type] += 1
    if row.media_type not in rules.types:
        batch.new_types.add(row.media_type)


def _missing_in(some: Mapping[str, str], others: Mapping[str, str]) -> list[str]:
    return sorted(name for key, name in others.items() if key not in some)


def _said(value: bool | int | None) -> str | int | bool:
    return "automatic" if value is None else value


def _change(
    row: DocumentRow, kind: ChangeKind, at: datetime, previous: int | None
) -> DocumentChange:
    return DocumentChange(
        document_id=row.id,
        project_id=row.project_id,
        source_id=row.source_id,
        kind=kind,
        version=row.version,
        at=at,
        previous_version=previous,
        reason="A person released it.",
    )
