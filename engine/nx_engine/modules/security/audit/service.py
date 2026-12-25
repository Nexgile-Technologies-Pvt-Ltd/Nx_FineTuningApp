"""`security.audit`: a log that shows when somebody changed it.

Each entry has a number that counts up by one, and the digest of the entry before it. The
number, and never the clock, gives the order. The number and the digest of the last entry are
kept a second time, so that missing entries at the end are noticed as well.

What this does not do: whoever can write the workspace file can also write a whole new log with
digests that fit. Only a digest that was kept outside this computer shows that. See
docs/decisions/E20.3.md.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    Actor,
    ActorKind,
    AuditCategory,
    AuditCheck,
    AuditEntry,
    AuditFilter,
    AuditHead,
    AuditPage,
    AuditResult,
    AuditUnavailableError,
    Details,
    check_details,
    check_object,
)
from nx_engine.core.errors import InvalidError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.models import AuditHeadRow, AuditRow, Sessions

_log = logging.getLogger(__name__)

FORMAT = "nx-audit-1"
"""The first thing in each digest. A new way to write entries gets a new name."""
FORMAT_WITH_ID = "nx-audit-2"
"""For the entries of the team server, which also have the ID of the person."""
FIRST_PREVIOUS = "0" * 64
MAX_PAGE = 200
EMERGENCY = "emergency"
"""The detail of each entry that somebody left during emergency access: which use it was (ADM-11)."""
_BATCH = 1000

_entries = cast(sa.Table, AuditRow.__table__)
_reads: ContextVar[list[str] | None] = ContextVar("nx_reads_of_this_request", default=None)


@contextmanager
def noted_by_the_module() -> Iterator[list[str]]:
    """What a module itself notes as read while it answers one request."""
    if (outer := _reads.get()) is not None:
        yield outer
        return
    found: list[str] = []
    token = _reads.set(found)
    try:
        yield found
    finally:
        _reads.reset(token)


_head = cast(sa.Table, AuditHeadRow.__table__)


class AuditService:
    def __init__(
        self,
        sessions: Sessions,
        who_is_acting: Callable[[], Actor] = lambda: LOCAL_USER,
        mark: Callable[[], Details] = dict,
    ) -> None:
        """`mark` gives details that every entry gets, whatever the module says that records it."""
        self._sessions = sessions
        self._who_is_acting = who_is_acting
        self._mark = mark
        self._lock = threading.Lock()
        self._missed = 0
        self._missed_since: datetime | None = None

    # -- write ------------------------------------------------------------------ #

    def record(
        self,
        action: str,
        object_type: str,
        object_id: str,
        details: Details | None = None,
        *,
        category: AuditCategory = AuditCategory.CHANGE,
        result: AuditResult = AuditResult.SUCCEEDED,
        project_id: str | None = None,
        actor: Actor | None = None,
        session: Session | None = None,
    ) -> AuditEntry:
        checked = {**check_details(action, details), **self._mark()}
        check_object(object_type, object_id)
        actor = actor or self._who_is_acting()
        new = {
            "id": new_id(),
            "at": utc_now(),
            "actor_kind": actor.kind.value,
            "actor_name": actor.name[:200],
            "actor_id": actor.id or None,
            "action": action,
            "category": category.value,
            "object_type": object_type,
            "object_id": object_id,
            "project_id": project_id,
            "result": result.value,
            "details": json.dumps(checked, ensure_ascii=False, separators=(",", ":")),
        }
        try:
            if session is not None:
                return _add(session, new)
            return self._add_alone(new)
        except Exception as error:
            _log.error("The activity log cannot be written (%s).", type(error).__name__)
            raise AuditUnavailableError(
                "The activity log cannot be written, so nothing was changed."
            ) from error

    def record_read(
        self,
        object_type: str,
        object_id: str,
        details: Details | None = None,
        *,
        action: str = "data.read",
        project_id: str | None = None,
        actor: Actor | None = None,
    ) -> None:
        if (noted := _reads.get()) is not None:
            noted.append(object_id)
        try:
            self.record(
                action,
                object_type,
                object_id,
                details,
                category=AuditCategory.DATA_READ,
                project_id=project_id,
                actor=actor,
            )
        except AuditUnavailableError:
            self._missed_again(1, utc_now())

    def _add_alone(self, new: dict[str, Any]) -> AuditEntry:
        with self._lock:
            missed, since = self._missed, self._missed_since
            self._missed, self._missed_since = 0, None
        try:
            with self._sessions.session() as session:
                if missed:
                    _add(session, _reads_missed(missed, since))
                return _add(session, new)
        except Exception:
            if missed:
                self._missed_again(missed, since)
            raise

    def _missed_again(self, count: int, since: datetime | None) -> None:
        with self._lock:
            self._missed += count
            if since and (self._missed_since is None or since < self._missed_since):
                self._missed_since = since

    @property
    def missed_reads(self) -> int:
        """How many reads are not in the log yet, because it could not be written."""
        return self._missed

    # -- read ------------------------------------------------------------------- #

    def search(
        self, filter: AuditFilter | None = None, *, cursor: str | None = None, limit: int = 50
    ) -> AuditPage:
        limit = max(1, min(limit, MAX_PAGE))
        wanted = _select(filter or AuditFilter()).order_by(AuditRow.number.desc())
        if cursor is not None:
            wanted = wanted.where(AuditRow.number < _number(cursor))
        with self._sessions.read_session() as session:
            rows = list(session.scalars(wanted.limit(limit + 1)))
        entries = [_entry(row) for row in rows[:limit]]
        more = len(rows) > limit
        return AuditPage(entries=entries, next_cursor=str(entries[-1].number) if more else None)

    def people(self, filter: AuditFilter | None = None) -> Sequence[Actor]:
        who = (AuditRow.actor_kind, AuditRow.actor_id, AuditRow.actor_name)
        wanted = (
            _select(filter or AuditFilter())
            .with_only_columns(*who)
            .group_by(*who)
            .order_by(sa.func.max(AuditRow.number).desc())
        )
        found: dict[tuple[str, str], Actor] = {}
        with self._sessions.read_session() as session:
            for kind, actor_id, name in session.execute(wanted):
                # The newest name comes first, and the ID says that it is the same person.
                actor = Actor(kind=ActorKind(kind), name=name, id=actor_id or "")
                found.setdefault((kind, actor_id or f"name:{name}"), actor)
        return list(found.values())

    def all(self, filter: AuditFilter | None = None) -> Iterator[AuditEntry]:
        """Every entry, the oldest first, for an export. It reads in steps, so that a long
        export does not keep one transaction open."""
        wanted = _select(filter or AuditFilter()).order_by(AuditRow.number).limit(_BATCH)
        after = 0
        while True:
            with self._sessions.read_session() as session:
                rows = list(session.scalars(wanted.where(AuditRow.number > after)))
            yield from map(_entry, rows)
            if len(rows) < _BATCH:
                return
            after = rows[-1].number

    def after(self, number: int, *, limit: int) -> list[AuditEntry]:
        """The next entries, the oldest first, for whoever passes the log on."""
        wanted = sa.select(AuditRow).where(AuditRow.number > number).order_by(AuditRow.number)
        with self._sessions.read_session() as session:
            return [_entry(row) for row in session.scalars(wanted.limit(limit))]

    def head(self) -> AuditHead | None:
        with self._sessions.read_session() as session:
            row = session.scalars(
                sa.select(AuditRow).order_by(AuditRow.number.desc()).limit(1)
            ).first()
        return AuditHead(number=row.number, digest=row.digest) if row else None

    def has(self, head: AuditHead) -> bool:
        """Whether the log still holds this entry, unchanged."""
        with self._sessions.read_session() as session:
            row = session.get(AuditRow, head.number)
        return row is not None and row.digest == head.digest

    def verify(self, expected: AuditHead | None = None) -> AuditCheck:
        damage: tuple[int, str] | None = None
        with self._sessions.read_session() as session:
            kept = session.get(AuditHeadRow, 1)
            first = kept.first_number if kept else 1
            number, previous = first - 1, kept.first_previous if kept else FIRST_PREVIOUS
            if expected and expected.number < first:
                raise InvalidError(
                    f"The log begins with entry {first:,}. Entry {expected.number:,} was deleted "
                    "when its time was over, so the app cannot compare it.",
                    next_step="Compare with a later export.",
                    code="security.entry_deleted_by_time_limit",
                )
            # One transaction, so entries that are added meanwhile do not matter.
            rows = session.execute(
                sa.select(_entries).order_by(_entries.c.number).execution_options(yield_per=_BATCH)
            )
            for row in rows:
                if damage := _damage(row, number + 1, previous):
                    break
                number, previous = row.number, row.digest
                if expected and expected.number == number and expected.digest != previous:
                    damage = number, "It is not the entry that was exported earlier."
                    break
            rows.close()
            if damage is None:
                damage = _damage_at_end(kept, number, previous, expected)
        head, checked = (
            AuditHead(number=number, digest=previous) if number else None,
            number - first + 1,
        )
        if damage is None:
            return AuditCheck(intact=True, checked=checked, head=head)
        return AuditCheck(
            intact=False, checked=checked, head=head, first_damaged=damage[0], reason=damage[1]
        )

    # -- the oldest entries go ----------------------------------------------------- #

    def first_number(self) -> int:
        with self._sessions.read_session() as session:
            return session.get_one(AuditHeadRow, 1).first_number

    def last_before(self, moment: datetime) -> AuditEntry | None:
        """The entry in front of the first one that is not older than this. The entries before it are
        all older. The newest entry of the log never counts."""
        with self._sessions.read_session() as session:
            newest = sa.select(_head.c.number).where(_head.c.id == 1).scalar_subquery()
            stays = (
                sa.select(AuditRow.number)
                .where(AuditRow.at >= moment)
                .order_by(AuditRow.number)
                .limit(1)
            )
            until = min(
                session.scalar(stays) or sys.maxsize, session.scalars(sa.select(newest)).one()
            )
            row = session.get(AuditRow, until - 1)
            return _entry(row) if row else None

    def remove_until(self, number: int, *, at_once: int = 5_000) -> None:
        """Delete the oldest entries, up to this one. The digest of the last one stays, so that the rest
        of the chain can still be checked. After a stop in the middle, a second call goes on."""
        while True:
            with self._sessions.session() as session:
                head = session.get_one(AuditHeadRow, 1, with_for_update=True)
                until = min(number, head.first_number + at_once - 1, head.number - 1)
                if until < head.first_number:
                    return
                head.first_previous = session.get_one(AuditRow, until).digest
                head.first_number = until + 1
                session.flush()
                session.execute(sa.delete(AuditRow).where(AuditRow.number <= until))


def digest_of(entry: Any, number: int, previous: str) -> str:
    """The digest covers every field, the number and the digest of the entry before."""
    at: datetime = entry["at"]
    fields = [
        FORMAT, number, entry["id"], at.astimezone(UTC).isoformat(timespec="microseconds"),
        entry["actor_kind"], entry["actor_name"], entry["action"], entry["category"],
        entry["object_type"], entry["object_id"], entry["project_id"], entry["result"],
        entry["details"], previous,
    ]  # fmt: skip
    if entry["actor_id"] is not None:
        fields = [FORMAT_WITH_ID, *fields[1:], entry["actor_id"]]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _add(session: Session, new: dict[str, Any]) -> AuditEntry:
    """Take the next number and add the entry. SQLite lets one transaction write at a time.
    PostgreSQL holds the row of the head until this one ends."""
    connection = session.connection()
    head = connection.execute(
        sa.select(_head.c.number, _head.c.digest).where(_head.c.id == 1).with_for_update()
    ).one()
    number, previous = head.number + 1, head.digest
    row = {**new, "number": number, "previous_digest": previous}
    row["digest"] = digest_of(row, number, previous)
    connection.execute(sa.insert(_entries), row)
    connection.execute(
        sa.update(_head).where(_head.c.id == 1).values(number=number, digest=row["digest"])
    )
    return _entry(AuditRow(**row))


def _reads_missed(count: int, since: datetime | None) -> dict[str, Any]:
    details = {"count": count, "since": since.isoformat() if since else None}
    return {
        "id": new_id(),
        "at": utc_now(),
        "actor_kind": THE_APP.kind.value,
        "actor_name": THE_APP.name,
        "actor_id": None,
        "action": "security.reads_not_recorded",
        "category": AuditCategory.SYSTEM.value,
        "object_type": "activity_log",
        "object_id": "activity_log",
        "project_id": None,
        "result": AuditResult.FAILED.value,
        "details": json.dumps(details, separators=(",", ":")),
    }


def _damage(row: Any, number: int, previous: str) -> tuple[int, str] | None:
    if row.number != number:
        return number, "It is missing."
    if row.previous_digest != previous:
        return number, "It does not follow the entry before it."
    if row.digest != digest_of(row._mapping, number, previous):
        return number, "It was changed."
    return None


def _damage_at_end(
    kept: AuditHeadRow | None, number: int, digest: str, expected: AuditHead | None
) -> tuple[int, str] | None:
    if kept is None:
        return number + 1, "The note of the last entry is missing."
    if kept.number > number:
        return number + 1, "It is missing."
    if kept.number < number or kept.digest != digest:
        return min(kept.number, number) + 1, "It was added without the app."
    if expected and expected.number > number:
        return number + 1, "It is missing. The log that was exported earlier was longer."
    return None


def _select(wanted: AuditFilter) -> sa.Select[AuditRow]:
    query = sa.select(AuditRow)
    if wanted.text and wanted.text.strip():
        text = wanted.text.strip()
        columns = (
            AuditRow.action, AuditRow.object_type, AuditRow.object_id, AuditRow.details,
            AuditRow.actor_name, AuditRow.actor_id,
        )  # fmt: skip
        query = query.where(
            sa.or_(*(column.icontains(text, autoescape=True) for column in columns))
        )
    if wanted.categories:
        query = query.where(AuditRow.category.in_([item.value for item in wanted.categories]))
    if wanted.results:
        query = query.where(AuditRow.result.in_([item.value for item in wanted.results]))
    for column, value in (
        (AuditRow.action, wanted.action),
        (AuditRow.object_type, wanted.object_type),
        (AuditRow.object_id, wanted.object_id),
        (AuditRow.project_id, wanted.project_id),
    ):
        if value is not None:
            query = query.where(column == value)
    if wanted.since is not None:
        query = query.where(AuditRow.at >= wanted.since)
    if wanted.until is not None:
        query = query.where(AuditRow.at < wanted.until)
    return query


def _number(cursor: str) -> int:
    if not (cursor.isascii() and cursor.isdigit() and len(cursor) < 19):
        raise InvalidError(
            "The position in this list is not valid.",
            next_step="Load the list again from the start.",
            code="security.bad_cursor",
        )
    return int(cursor)


def _entry(row: AuditRow) -> AuditEntry:
    return AuditEntry(
        number=row.number,
        id=row.id,
        at=row.at,
        actor=Actor(kind=ActorKind(row.actor_kind), name=row.actor_name, id=row.actor_id or ""),
        action=row.action,
        category=AuditCategory(row.category),
        object_type=row.object_type,
        object_id=row.object_id,
        project_id=row.project_id,
        result=AuditResult(row.result),
        details=json.loads(row.details),
        previous_digest=row.previous_digest,
        digest=row.digest,
    )


__all__: Sequence[str] = ["AuditService", "digest_of"]
