"""Brings one source up to date: list, compare, read only what is new, report.

The order keeps the data right when anything stops halfway:

1. List every file. Nothing is changed while the list is incomplete.
2. Read new and changed files, one after the other, each saved on its own.
3. Only then decide which files were moved and which are gone. When too many are gone
   at once, ask first, because the source may be broken.

A sync that is stopped or fails never marks a file as deleted. The next one
continues, because the files that were already saved are unchanged by then.
"""

from __future__ import annotations

import errno
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from itertools import batched
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, Actor, AuditCategory, AuditResult
from nx_engine.contracts.sources import (
    TOPIC_DOCUMENT_CHANGED,
    TOPIC_SYNC_FINISHED,
    ChangeKind,
    DocumentChange,
    DocumentState,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.sources import problems
from nx_engine.modules.sources.access_sync import AccessSync
from nx_engine.modules.sources.approval import place_of
from nx_engine.modules.sources.archives import ArchiveLimits, read_archive
from nx_engine.modules.sources.connect import UPLOADS
from nx_engine.modules.sources.connectors.base import (
    ConnectionProblemError,
    Connector,
    ItemProblemError,
    Person,
    RemovedItem,
    Scan,
    SourceItem,
    StoppedError,
    match_key,
    search_key,
)
from nx_engine.modules.sources.filetypes import guess_from_name
from nx_engine.modules.sources.forget import ORIGINAL_DROPPED
from nx_engine.modules.sources.forgotten import (
    IF_ANOTHER,
    NEW_NAME,
    NOT_AGAIN,
    Forgotten,
    remember_inside,
    remember_place,
)
from nx_engine.modules.sources.held import (
    HeldState,
    close_open,
    hold,
    is_in_use,
    was_not_released,
)
from nx_engine.modules.sources.intake import Content, fetch, read_content
from nx_engine.modules.sources.models import (
    DocumentRow,
    HeldRow,
    SourceRow,
    SyncEntryRow,
    SyncRow,
    VersionRow,
)
from nx_engine.modules.sources.ports import ARTIFACT_DOCUMENT, Ports
from nx_engine.modules.sources.problems import Problem, ProblemCode
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.sharing import as_document_change
from nx_engine.modules.sources.states import settle_again
from nx_engine.modules.sources.unusual import (
    NEXT_STEP,
    HoldCode,
    HoldRules,
    Watch,
    normal_activity,
)
from nx_engine.modules.sources.vanished import ManyMissingError, looks_broken
from nx_engine.modules.sources.versions import (
    add_version,
    earlier_version,
    next_version,
    use_version,
)

#: These are never documents, so they appear in the report but not in the list.
_NOT_DOCUMENTS = frozenset(
    {
        ProblemCode.LINK,
        ProblemCode.LINK_OUTSIDE,
        ProblemCode.SYSTEM_FILE,
        ProblemCode.NOT_A_FILE,
    }
)


_SHOW_EVERY_SECONDS = 1.0
_ENTRIES_AT_ONCE = 200


class SyncState(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELLED = "cancelled"
    WAITING = "waiting"
    """It stopped with a question, because too many files are missing. None was marked."""


class EntryKind(StrEnum):
    ADDED = "added"
    CHANGED = "changed"
    MOVED = "moved"
    DELETED = "deleted"
    RESTORED = "restored"
    SKIPPED = "skipped"
    HELD = "held"
    """New or changed, and unusual. Nothing uses it until a person has decided."""
    ACCESS = "access"
    """Other people may see it than before. Its content can be the same."""


@dataclass(frozen=True, slots=True)
class Limits:
    file_bytes: int = 500 * 1000**2
    """The largest file that is read (proposed)."""
    archive: ArchiveLimits = field(default_factory=ArchiveLimits)


@dataclass(frozen=True, slots=True)
class Progress:
    done: int
    total: int | None
    """``None`` while the files are still being listed."""


@dataclass(slots=True)
class _Known:
    """What the database holds about one file, in a few small fields."""

    id: str
    path: str
    path_key: str
    item_id: str
    source_version: str | None
    digest: str | None
    state: str
    state_code: str | None
    size: int
    is_archive: bool

    @property
    def is_present(self) -> bool:
        return self.digest is not None and self.state not in (_DELETED, _EXCLUDED)

    @property
    def is_put_aside(self) -> bool:
        """A person excluded it, so a sync leaves it alone, whatever becomes of the file."""
        return _is_put_aside(self)


@dataclass(frozen=True, slots=True)
class _Arrived:
    """New content that this sync let in, in case that too much follows."""

    document_id: str
    entry_id: str
    version: int
    stayed: int | None
    """The version that was in use before."""
    person: Person | None


class Syncer:
    """Runs one sync. Make a new one for each run."""

    def __init__(
        self,
        ports: Ports,
        source: SourceRow,
        connector: Connector,
        *,
        limits: Limits | None = None,
        progress: Callable[[Progress], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        actor: Actor = THE_APP,
        accept_gone: int = 0,
    ) -> None:
        self._ports = ports
        self._source = source
        self._connector = connector
        self._limits = limits or Limits()
        self._progress = progress or (lambda _: None)
        self._should_stop = should_stop or (lambda: False)
        self._actor = actor
        self._accept_gone = accept_gone
        self._rules = Rules.from_dict(source.rules)
        self._sync_id = new_id()
        self._counts: Counter[str] = Counter()
        self._skipped: Counter[str] = Counter()
        self._changes: list[DocumentChange] = []
        self._list_everything_next = False
        self._shown_at = 0.0
        self._watch: Watch | None = None
        """``None`` for uploads, because a person chose each file."""
        self._arrived: list[_Arrived] = []
        self._people: dict[str, str] = {}
        with ports.read_session() as session:
            self._forgotten = Forgotten(session, source.project_id, source.id)

    def run(self, trigger: str = "manual") -> str:
        """Returns the ID of the report. A failure is in the report, not an exception."""
        self._start(trigger)
        try:
            finished = self._sync()
        except StoppedError:
            self._finish(SyncState.CANCELLED)
        except ConnectionProblemError as error:
            self._finish(SyncState.FAILED, error.detail, error.next_step)
        except ManyMissingError as error:
            self._finish(SyncState.WAITING, error.detail, error.next_step, error.question)
        except OSError as error:
            if error.errno not in (errno.ENOSPC, errno.EDQUOT):
                self._finish(SyncState.FAILED, *_UNEXPECTED)
                raise
            self._finish(
                SyncState.FAILED,
                "The disk of this computer is full.",
                "Free some space, then sync again. Files that were already read are kept.",
            )
        except Exception:
            self._finish(SyncState.FAILED, *_UNEXPECTED)
            raise
        else:
            self._finish(SyncState.FINISHED if finished else SyncState.CANCELLED)
        return self._sync_id

    # The three steps

    def _sync(self) -> bool:
        self._connector.check()
        known = self._load_known(archive_id=None)
        by_item = {entry.item_id: entry for entry in known}
        by_key = {entry.path_key: entry for entry in known}
        unseen = {entry.id: entry for entry in known}
        used_keys: set[str] = set()
        pending: list[tuple[SourceItem, str, _Known | None]] = []
        removed: list[str] = []

        self._watch = watch = self._start_watching(sum(entry.is_present for entry in known))
        # The first time, the app learns who works at the source, so it looks at every file.
        is_first = watch is not None and watch.is_first
        scan = self._connector.list_changes(None if is_first else self._source.marker)
        for entry in scan:
            if self._should_stop():
                return False
            if isinstance(entry, RemovedItem):
                removed.append(entry.id)
                continue
            if not self._rules.wants(entry.path):
                self._counts["left_out"] += 1
                outside = by_item.get(entry.id)
                if outside is not None:
                    unseen.pop(outside.id, None)
                    # What the user chose to keep has not moved, and stays as it is.
                    if outside.digest is None or outside.path != entry.path:
                        self._leave_out(outside)
                continue
            self._counts["found"] += 1
            key = match_key(entry.path)
            if key in used_keys:
                # Two names that look the same but are different files on this system.
                key = f"{key}\0{entry.id}"
            used_keys.add(key)
            if self._forgotten.at(entry.id, key):
                self._note_forgotten()
                continue
            if entry.changed_by is not None:
                self._people[entry.changed_by.key] = entry.changed_by.name
            match = by_item.get(entry.id) or by_key.get(key)
            if match is not None:
                unseen.pop(match.id, None)
            if match is not None and match.is_put_aside:
                self._note_put_aside(entry, key, match)
            elif match is not None and self._is_unchanged(entry, match):
                self._note_unchanged(entry, key, match)
            elif entry.problem is not None:
                self._save_problem(entry, key, match, entry.problem)
            else:
                pending.append((entry, key, match))
            self._show(Progress(self._counts["found"], None))

        gone = unseen if scan.full else _named(by_item, removed)
        if not scan.full:
            self._count_the_rest([entry for id_, entry in unseen.items() if id_ not in gone])
        present = sum(entry.is_present for entry in known)
        new_sizes = Counter(item.size for item, _, match in pending if match is None)
        self._ask_when_many_are(missing_for_sure(gone.values(), new_sizes), present)
        movable = _by_digest([*unseen.values()] if scan.full else [])
        for done, (item, key, match) in enumerate(pending):
            self._show(Progress(done, len(pending)))
            if self._should_stop():
                return False
            moved = self._read(item, key, match, movable)
            if moved is not None:
                gone.pop(moved, None)
        self._show(Progress(len(pending), len(pending)))

        self._ask_when_many_are([entry for entry in gone.values() if entry.is_present], present)
        self._mark_deleted(gone.values())
        with self._ports.session() as session:
            session.execute(
                update(DocumentRow)
                .where(DocumentRow.source_id == self._source.id, DocumentRow.state != _DELETED)
                .values(last_seen_at=self._ports.now())
            )
            session.execute(
                update(SourceRow)
                .where(SourceRow.id == self._source.id)
                .values(marker=self._next_marker(scan), question=None)
            )
            if is_first:
                self._learn(session)
        return self._look_who_may_see()

    def _look_who_may_see(self) -> bool:
        """After everything else, because the documents are complete without it."""
        outcome = AccessSync(self._ports, self._source, self._connector, self._should_stop).run()
        later = [change for change in outcome.changes if not change.is_first]
        self._counts["narrowed"] += sum(change.narrowed for change in later)
        for some in batched(later, _ENTRIES_AT_ONCE):
            with self._ports.session() as session:
                for change in some:
                    row = session.get_one(DocumentRow, change.document_id)
                    self._report(session, EntryKind.ACCESS, row, message=change.in_words)
        new = {change.document_id for change in self._changes if change.kind is ChangeKind.ADDED}
        self._changes += [
            as_document_change(self._source.project_id, self._source.id, change, self._ports.now())
            for change in outcome.changes
            if change.document_id not in new
        ]
        return outcome.is_complete

    def _start_watching(self, documents: int) -> Watch | None:
        if self._source.kind == UPLOADS:
            return None
        rules = HoldRules.from_dict(self._source.holding)
        with self._ports.read_session() as session:
            normal = normal_activity(session, self._source.id, self._ports.now())
        return Watch(
            rules,
            normal,
            documents=documents,
            is_first=rules.learned_for != place_of(self._source),
        )

    def _learn(self, session: Session) -> None:
        """What is normal here from now on: everybody and every kind of file that is there."""
        source = session.get_one(SourceRow, self._source.id)
        types = select(DocumentRow.media_type).where(
            DocumentRow.source_id == source.id,
            DocumentRow.is_archive.is_(False),
            DocumentRow.digest.is_not(None),
            DocumentRow.state.not_in([DocumentState.HELD, _DELETED, _EXCLUDED]),
        )
        found = set(session.scalars(types.distinct()))
        if not found:
            return  # An empty place teaches nothing, so the next sync is the first one.
        doubtful = select(HeldRow.changed_by).where(
            HeldRow.source_id == source.id, HeldRow.state != HeldState.RELEASED
        )
        unknown = set(session.scalars(doubtful))
        people = {key: name for key, name in self._people.items() if key not in unknown}
        rules = HoldRules.from_dict(source.holding).learn(people, found, place_of(self._source))
        source.holding = rules.as_dict()

    def _next_marker(self, scan: Scan) -> str | None:
        """Without a marker, the next sync lists everything. That finds a file again that could
        not be read now, and that the source does not name because it has not changed."""
        return None if self._list_everything_next else scan.marker

    def _count_the_rest(self, entries: Iterable[_Known]) -> None:
        """The source only named what changed. The report counts all files all the same."""
        for entry in entries:
            if entry.state == _DELETED or entry.state_code == ProblemCode.OUTSIDE_RULES:
                continue
            self._counts["found"] += 1
            if entry.is_put_aside:
                self._counts["put_aside"] += 1
            elif entry.digest is None and entry.state_code is not None:
                self._skipped[entry.state_code] += 1
            else:
                self._counts["unchanged"] += 1

    def _ask_when_many_are(self, missing: Sequence[_Known], present: int) -> None:
        if looks_broken(len(missing), present) and len(missing) > self._accept_gone:
            raise ManyMissingError(
                self._source.name, [entry.path for entry in missing], present, self._sync_id
            )

    def _is_unchanged(self, item: SourceItem, known: _Known) -> bool:
        if known.state == _DELETED or (known.state == _EXCLUDED and known.digest is None):
            return False
        if item.problem is not None and known.digest is None:
            return known.state_code == item.problem.code
        if item.version is None or item.version != known.source_version:
            return False
        if known.state_code == ProblemCode.TOO_LARGE:
            return known.size > self._limits.file_bytes
        return known.state_code not in problems.RETRY_CODES

    def _note_unchanged(self, item: SourceItem, key: str, known: _Known) -> None:
        if known.state == _EXCLUDED:
            self._let_in(known)
        elif known.digest is None and known.state_code is not None:
            self._skipped[known.state_code] += 1
            if known.state_code in problems.SILENT_CODES:
                self._list_everything_next = True
        else:
            self._counts["unchanged"] += 1
        if item.path != known.path:
            # The source has its own IDs, so a move is visible without reading.
            with self._ports.session() as session:
                row = session.get_one(DocumentRow, known.id)
                self._move(session, row, item, key)

    def _note_put_aside(self, item: SourceItem, key: str, known: _Known) -> None:
        self._counts["put_aside"] += 1
        if self._source.kind == UPLOADS:
            # Somebody just gave the app this file, so they have to know why it does not come in.
            with self._ports.session() as session:
                row = session.get_one(DocumentRow, known.id)
                entry = self._entry(EntryKind.SKIPPED, item.path, row)
                entry.code = row.state_code
                entry.message = f"This document was left out before. {row.state_reason or ''}"
                entry.next_step = row.state_next_step
                session.add(entry)
        if item.path != known.path:
            with self._ports.session() as session:
                self._move(session, session.get_one(DocumentRow, known.id), item, key)

    def _note_forgotten(self) -> None:
        """Its name was deleted for good, so the report does not say it either."""
        self._counts["put_aside"] += 1
        if self._source.kind == UPLOADS:
            with self._ports.session() as session:
                entry = self._entry(EntryKind.SKIPPED, NEW_NAME, None)
                entry.code = ORIGINAL_DROPPED
                entry.message = NOT_AGAIN
                entry.next_step = IF_ANOTHER
                session.add(entry)

    def _leave_out(self, known: _Known) -> None:
        """A document was moved to a place that the rules leave out."""
        with self._ports.session() as session:
            for row in with_members(session, session.get_one(DocumentRow, known.id)):
                if leave_out(row, self._ports.now()):
                    self._announce(row, ChangeKind.EXCLUDED, row.version)

    def _let_in(self, known: _Known) -> None:
        """The rules let a document in again, and its file has not changed meanwhile."""
        with self._ports.session() as session:
            row = session.get_one(DocumentRow, known.id)
            settle_again(session, row, self._ports.now())
            if row.is_held:
                self._report(session, EntryKind.HELD, row, message=_STILL_HELD)
                return
            self._report(session, EntryKind.RESTORED, row, message=_IN_AGAIN)
            self._announce(row, ChangeKind.INCLUDED, row.version)

    # One file

    def _read(
        self,
        item: SourceItem,
        key: str,
        known: _Known | None,
        movable: dict[str, list[_Known]],
    ) -> str | None:
        """Returns the ID of the earlier document when this file turns out to be moved."""
        try:
            with fetch(self._connector, item, max_bytes=self._limits.file_bytes) as content:
                if content.detected.problem is not None:
                    self._save_problem(content.item, key, known, content.detected.problem)
                    return None
                if known is None and (gone := self._forgotten.with_content(content.digest)):
                    with self._ports.session() as session:
                        where = (self._source.project_id, self._source.id, gone)
                        remember_place(session, *where, item.id, key)
                    self._note_forgotten()
                    return None
                origin = known or _take_moved(movable, content)
                if origin is not None and origin.is_put_aside:
                    self._note_put_aside(content.item, key, origin)
                    return origin.id
                if content.detected.is_archive:
                    self._save_archive(content, key, origin)
                else:
                    self._ports.artifacts.put(content.file, ARTIFACT_DOCUMENT)
                    with self._ports.session() as session:
                        self._save(session, content, key, origin)
                return origin.id if origin is not None and known is None else None
        except ItemProblemError as error:
            self._save_problem(item, key, known, error.problem)
            return None

    def _save(
        self,
        session: Session,
        content: Content,
        key: str,
        known: _Known | None,
        archive_id: str | None = None,
    ) -> DocumentRow:
        """Saves the record of a file whose content is already in the store."""
        now = self._ports.now()
        item = content.item
        row = session.get(DocumentRow, known.id) if known is not None else None
        change = None
        message = None
        if row is not None and _is_put_aside(row):
            return row  # Somebody excluded it while this sync ran.
        if row is None:
            row = self._new_row(item, key, archive_id, now)
            session.add(row)
            kind = EntryKind.ADDED
        elif row.state == _EXCLUDED:
            kind, change, message = EntryKind.RESTORED, ChangeKind.INCLUDED, _IN_AGAIN
        elif row.digest is None:
            # It was skipped before, so its content is new to us.
            kind = EntryKind.ADDED
        elif row.state in (_DELETED, _SKIPPED):
            kind = EntryKind.RESTORED
        else:
            kind = EntryKind.CHANGED
        same_content = row.digest == content.digest
        previous = row.version if row.digest is not None else None
        stays = stayed = None
        reasons: dict[str, str] = {}
        if row.is_behind:
            if same_content:
                close_open(session, row, now)  # The file has changed back.
            else:
                waiting = session.get_one(VersionRow, (row.id, row.held_version))
                same_content = waiting.digest == content.digest
        if not same_content and content.detected.is_archive:
            close_open(session, row, now)
            row.digest = content.digest
            row.version = next_version(session, row)
            row.page_count = row.confidence = None
            row.corrected = False
        elif not same_content:
            version = earlier_version(session, row, content.digest)
            if version is not None:
                message = f"The file is the same as in version {version.version} again."
            else:
                version = add_version(self._ports, session, row, content, now)
            reasons = self._look_at(session, row, content)
            if reasons:
                stays = session.get(VersionRow, (row.id, row.version)) if is_in_use(row) else None
                hold(
                    session,
                    row,
                    version,
                    reasons,
                    now,
                    person=item.changed_by,
                    sync_id=self._sync_id,
                    stays=stays,
                )
            else:
                stayed = row.version if is_in_use(row) else None
                use_version(row, version)
        moved = row.path != item.path
        if moved:
            self._move(session, row, item, key)
        self._describe(row, item)
        row.path_key = key
        row.is_archive = content.detected.is_archive
        if not row.is_behind:
            row.size_bytes = content.size
            row.media_type = content.detected.media_type
        if same_content and kind is not EntryKind.RESTORED:
            if not moved:
                self._counts["unchanged"] += 1
            return row
        if not reasons:
            settle_again(session, row, now)
        if row.is_archive:
            return row
        if reasons or row.is_held:
            message = " ".join(reasons.values()) or _STILL_HELD
            entry = self._report(session, EntryKind.HELD, row, message=message)
            entry.code = next(iter(reasons), HoldCode.AGAIN)
            entry.next_step = NEXT_STEP
        else:
            entry = self._report(session, kind, row, message=message)
            self._announce(row, change or _CHANGE_OF[kind], previous)
            if not same_content:
                self._arrived.append(
                    _Arrived(row.id, entry.id, row.version, stayed, item.changed_by)
                )
        if self._watch is not None and not same_content:
            self._hold_the_rest(session, now)
            session.get_one(SyncRow, self._sync_id).activity = self._watch.activity()
        return row

    def _look_at(self, session: Session, row: DocumentRow, content: Content) -> dict[str, str]:
        """Why this new content has to wait for a person."""
        if self._watch is None:
            return {}
        before = row.media_type if row.digest is not None and not row.is_archive else None
        found = self._watch.look_at(content.item.changed_by, content.detected.media_type, before)
        if row.held_version is not None:
            found[HoldCode.AGAIN] = (
                "The version before this one was held back, and nobody has released it."
            )
        elif not found and was_not_released(session, self._source.id, content.digest):
            found[HoldCode.AGAIN] = (
                "A file with the same content was held back, and nobody has released it."
            )
        if found:
            self._watch.held += 1
        return found

    def _hold_the_rest(self, session: Session, now: datetime) -> None:
        """Too much is new, so what this sync let in before that was clear waits as well."""
        watch = self._watch
        if watch is None or not watch.is_over or not self._arrived:
            return
        held = set()
        for arrived in self._arrived:
            row = session.get(DocumentRow, arrived.document_id)
            if row is None or _is_put_aside(row) or row.version != arrived.version:
                continue
            stays = None
            if arrived.stayed is not None:
                stays = session.get(VersionRow, (row.id, arrived.stayed))
            hold(
                session,
                row,
                session.get_one(VersionRow, (row.id, row.version)),
                {HoldCode.VOLUME: watch.too_many},
                now,
                person=arrived.person,
                sync_id=self._sync_id,
                stays=stays,
            )
            entry = session.get_one(SyncEntryRow, arrived.entry_id)
            self._counts[entry.kind] -= 1
            self._counts[EntryKind.HELD.value] += 1
            entry.kind = EntryKind.HELD
            entry.code = HoldCode.VOLUME
            entry.message = watch.too_many
            entry.next_step = NEXT_STEP
            watch.held += 1
            held.add(row.id)
        self._arrived.clear()
        self._changes = [
            change
            for change in self._changes
            if change.document_id not in held or change.kind is ChangeKind.MOVED
        ]

    def _save_archive(self, content: Content, key: str, known: _Known | None) -> None:
        with self._ports.session() as session:
            row = self._save(session, content, key, known)
            # Set again at the end, so that a sync that stops in between starts here again.
            row.source_version = None
            archive_id, archive_path, item_id = row.id, row.path, row.item_id
        members = self._load_known(archive_id=archive_id)
        by_key = {entry.path_key: entry for entry in members}
        unseen = {entry.id: entry for entry in members}
        movable: dict[str, list[_Known]] | None = None
        used: set[str] = set()
        media_type = content.detected.media_type
        for member in read_archive(content.file, media_type, self._limits.archive):
            if self._should_stop():
                return
            path = f"{archive_path}/{member.path}" if member.path else archive_path
            item = SourceItem(
                id=f"{item_id}!/{member.path}",
                path=path,
                size=member.size,
                modified_at=member.modified_at,
                changed_by=content.item.changed_by,
            )
            member_key = match_key(path)
            while member_key in used:
                member_key += "\0"
            used.add(member_key)
            match = by_key.get(member_key)
            if match is not None:
                unseen.pop(match.id, None)
            if not self._rules.wants_inside(path):
                self._counts["left_out"] += 1
                continue
            self._counts["in_archives"] += 1
            inner = path.removeprefix(archive_path)
            if self._forgotten.inside(archive_id, inner):
                self._note_forgotten()
                continue
            if match is not None and match.is_put_aside:
                self._counts["put_aside"] += 1
                continue
            if member.problem is not None or member.file is None:
                problem = member.problem or problems.damaged()
                self._save_problem(item, member_key, match, problem, archive_id)
                continue
            with read_content(member.file, item, max_bytes=self._limits.file_bytes) as copy:
                if match is None and (gone := self._forgotten.with_content(copy.digest)):
                    with self._ports.session() as session:
                        where = (self._source.project_id, self._source.id, gone)
                        remember_inside(session, *where, archive_id, inner)
                    self._note_forgotten()
                    continue
                if match is None:
                    if movable is None:
                        movable = _by_digest(
                            [entry for entry in members if entry.path_key not in used]
                        )
                    match = _take_moved(movable, copy)
                    if match is not None:
                        unseen.pop(match.id, None)
                        if match.is_put_aside:
                            self._note_put_aside(copy.item, member_key, match)
                            continue
                self._ports.artifacts.put(copy.file, ARTIFACT_DOCUMENT)
                with self._ports.session() as session:
                    self._save(session, copy, member_key, match, archive_id)
        self._mark_deleted(unseen.values())
        with self._ports.session() as session:
            session.get_one(DocumentRow, archive_id).source_version = content.item.version

    def _save_problem(
        self,
        item: SourceItem,
        key: str,
        known: _Known | None,
        problem: Problem,
        archive_id: str | None = None,
    ) -> None:
        self._count_skipped(problem)
        if problem.code in problems.SILENT_CODES:
            self._list_everything_next = True
        now = self._ports.now()
        with self._ports.session() as session:
            row = session.get(DocumentRow, known.id) if known is not None else None
            if row is not None and _is_put_aside(row):
                return  # Somebody excluded it while this sync ran.
            if row is None and problem.code not in _NOT_DOCUMENTS:
                row = self._new_row(item, key, archive_id, now)
                session.add(row)
            if row is not None:
                if row.path != item.path:
                    self._move(session, row, item, key)
                if row.digest is None or row.state in (_DELETED, _EXCLUDED):
                    self._describe(row, item)
                    self._set_state(row, DocumentState.SKIPPED, problem, now)
                elif not problem.retry:
                    # The last readable version stays in use. Do not read this one again.
                    row.source_version = item.version
            entry = self._entry(EntryKind.SKIPPED, item.path, row)
            entry.code = problem.code
            entry.message = problem.message
            entry.next_step = problem.next_step
            if row is not None and row.digest is not None:
                entry.message += " The last version that could be read stays in use."
            session.add(entry)

    def _mark_deleted(self, entries: Iterable[_Known]) -> None:
        now = self._ports.now()
        waiting = [e.id for e in entries if e.state != _DELETED and not e.is_put_aside]
        while waiting:
            row_id = waiting.pop()
            with self._ports.session() as session:
                row = session.get_one(DocumentRow, row_id)
                if _is_put_aside(row):
                    continue  # Somebody excluded it while this sync ran.
                if row.is_archive:
                    members = select(DocumentRow.id).where(
                        DocumentRow.archive_id == row.id, DocumentRow.state != _DELETED
                    )
                    waiting.extend(session.scalars(members))
                had_content = row.digest is not None and not row.is_archive
                is_known = had_content and not row.is_held
                self._set_state(row, DocumentState.DELETED, _GONE_AT_SOURCE, now)
                if had_content:
                    self._report(session, EntryKind.DELETED, row)
                if is_known:
                    self._announce(row, ChangeKind.DELETED, row.version)

    # Rows

    def _new_row(
        self, item: SourceItem, key: str, archive_id: str | None, now: datetime
    ) -> DocumentRow:
        row = DocumentRow(
            id=new_id(),
            project_id=self._source.project_id,
            source_id=self._source.id,
            archive_id=archive_id,
            is_archive=False,
            path=item.path,
            path_key=key,
            media_type=guess_from_name(item.path),
            size_bytes=item.size or 0,
            version=0,
            first_seen_at=now,
            changed_at=now,
            state=DocumentState.LISTED,
            corrected=False,
        )
        self._describe(row, item)
        return row

    def _describe(self, row: DocumentRow, item: SourceItem) -> None:
        row.item_id = item.id
        row.path = item.path
        row.folder, _, row.name = item.path.rpartition("/")
        row.name_key = search_key(row.name)
        row.source_version = item.version
        row.url = item.url
        row.author = item.author
        row.created_at = item.created_at
        row.last_seen_at = self._ports.now()
        if row.is_behind:
            return  # The rest is about another content than the one that is in use.
        row.source_version_label = item.version_label
        row.modified_at = item.modified_at
        if item.size is not None:
            row.size_bytes = item.size

    def _move(self, session: Session, row: DocumentRow, item: SourceItem, key: str) -> None:
        if row.is_forgotten:
            return  # Somebody deleted its name while this sync ran.
        previous = row.path
        self._describe(row, item)
        row.path_key = key
        row.changed_at = self._ports.now()
        if row.is_archive:
            members = select(DocumentRow).where(
                DocumentRow.archive_id == row.id, DocumentRow.item_id != ""
            )
            for member in session.scalars(members):
                inner = member.path[len(previous) :]
                member.path = row.path + inner
                member.path_key = match_key(member.path)
                member.folder = member.path.rpartition("/")[0]
                member.item_id = f"{row.item_id}!{inner}"
                member.changed_at = row.changed_at
                if not member.is_held:
                    self._announce(member, ChangeKind.MOVED, member.version)
            return
        self._report(session, EntryKind.MOVED, row, previous)
        if not row.is_held:
            self._announce(row, ChangeKind.MOVED, row.version)

    @staticmethod
    def _set_state(
        row: DocumentRow, state: DocumentState, problem: Problem | None, now: datetime
    ) -> None:
        row.state = state
        row.state_code = problem.code if problem else None
        row.state_reason = problem.message if problem else None
        row.state_next_step = problem.next_step if problem else None
        row.changed_at = now

    def _load_known(self, archive_id: str | None) -> list[_Known]:
        found = select(
            DocumentRow.id,
            DocumentRow.path,
            DocumentRow.path_key,
            DocumentRow.item_id,
            DocumentRow.source_version,
            DocumentRow.digest,
            DocumentRow.state,
            DocumentRow.state_code,
            DocumentRow.size_bytes,
            DocumentRow.is_archive,
        ).where(
            DocumentRow.source_id == self._source.id,
            DocumentRow.archive_id == archive_id,
            DocumentRow.item_id != "",
        )
        with self._ports.read_session() as session:
            return [_Known(*cast("Any", row)) for row in session.execute(found)]

    # Report

    def _show(self, progress: Progress) -> None:
        self._progress(progress)
        now = time.monotonic()
        if now - self._shown_at < _SHOW_EVERY_SECONDS:
            return
        self._shown_at = now
        with self._ports.session() as session:
            session.get_one(SyncRow, self._sync_id).counts = {
                **self._counts,
                "skipped": self._skipped.total(),
                "read": progress.done if progress.total is not None else 0,
                "to_read": progress.total,
            }

    def _start(self, trigger: str) -> None:
        with self._ports.session() as session:
            # Only one sync of a source runs at a time, so an older one was cut off.
            session.execute(
                update(SyncRow)
                .where(SyncRow.source_id == self._source.id, SyncRow.state == SyncState.RUNNING)
                .values(
                    state=SyncState.CANCELLED,
                    finished_at=self._ports.now(),
                    error="The app stopped while this sync ran.",
                    error_next_step="Nothing is lost. The next sync goes on with the rest.",
                )
            )
            session.add(
                SyncRow(
                    id=self._sync_id,
                    source_id=self._source.id,
                    project_id=self._source.project_id,
                    trigger=trigger,
                    state=SyncState.RUNNING,
                    started_at=self._ports.now(),
                    counts={},
                )
            )
            self._audit(session, "sources.sync_started", AuditResult.STARTED)

    def _finish(
        self,
        state: SyncState,
        error: str | None = None,
        next_step: str | None = None,
        question: Mapping[str, Any] | None = None,
    ) -> None:
        counts: dict[str, object] = dict(self._counts)
        counts["skipped"] = self._skipped.total()
        counts["skipped_by_reason"] = dict(self._skipped)
        with self._ports.session() as session:
            row = session.get_one(SyncRow, self._sync_id)
            row.state = state
            row.finished_at = self._ports.now()
            row.counts = counts
            row.error = error
            row.error_next_step = next_step
            if question is not None:
                source = session.get_one(SourceRow, self._source.id)
                source.question = {**question, "asked_at": row.finished_at.isoformat()}
            self._audit(session, "sources.sync_finished", _AUDIT_RESULT[state])
        for change in self._changes:
            self._ports.events.publish(TOPIC_DOCUMENT_CHANGED, change.as_dict())
        self._ports.events.publish(
            TOPIC_SYNC_FINISHED,
            {
                "sync_id": self._sync_id,
                "source_id": self._source.id,
                "project_id": self._source.project_id,
                "state": state.value,
                "counts": counts,
            },
        )

    def _audit(self, session: Session, action: str, result: AuditResult) -> None:
        details: dict[str, str | int | bool | None] = {"sync_id": self._sync_id}
        for name in ("found", "added", "changed", "moved", "deleted", "restored", "held"):
            details[f"{name}_count"] = self._counts[name]
        details["access_changed_count"] = self._counts[EntryKind.ACCESS]
        details["access_narrowed_count"] = self._counts["narrowed"]
        details["skipped_count"] = self._skipped.total()
        self._ports.security.audit.record(
            action,
            "source",
            self._source.id,
            details if result is not AuditResult.STARTED else {"sync_id": self._sync_id},
            category=AuditCategory.JOB,
            result=result,
            project_id=self._source.project_id,
            actor=self._actor,
            session=session,
        )

    def _count_skipped(self, problem: Problem) -> None:
        self._skipped[problem.code.value] += 1

    def _report(
        self,
        session: Session,
        kind: EntryKind,
        row: DocumentRow,
        previous: str | None = None,
        *,
        message: str | None = None,
    ) -> SyncEntryRow:
        self._counts[kind.value] += 1
        entry = self._entry(kind, row.path, row)
        entry.previous_path = previous
        entry.message = message
        session.add(entry)
        return entry

    def _entry(self, kind: EntryKind, path: str, row: DocumentRow | None) -> SyncEntryRow:
        return SyncEntryRow(
            id=new_id(),
            sync_id=self._sync_id,
            document_id=row.id if row is not None else None,
            kind=kind,
            path=path,
        )

    def _announce(self, row: DocumentRow, kind: ChangeKind, previous: int | None) -> None:
        self._changes.append(
            DocumentChange(
                document_id=row.id,
                project_id=row.project_id,
                source_id=row.source_id,
                kind=kind,
                version=row.version,
                at=row.changed_at,
                previous_version=previous,
                reason=row.state_reason,
            )
        )


_DELETED = DocumentState.DELETED.value
_EXCLUDED = DocumentState.EXCLUDED.value
_SKIPPED = DocumentState.SKIPPED.value
_IN_AGAIN = "The rules let it in again."
_STILL_HELD = "It is still held back, because nobody has released it."
_GONE_AT_SOURCE = Problem(
    ProblemCode.GONE,
    "The file is no longer at the source.",
    "Nothing to do. Its earlier versions stay readable.",
)
_UNEXPECTED = (
    "The sync stopped because of an unexpected error in the app.",
    "Sync again. If it stops again, open Diagnostics and send the file to support.",
)
_AUDIT_RESULT = {
    SyncState.FINISHED: AuditResult.SUCCEEDED,
    SyncState.FAILED: AuditResult.FAILED,
    SyncState.CANCELLED: AuditResult.CANCELLED,
    SyncState.WAITING: AuditResult.CANCELLED,
}
_CHANGE_OF = {
    EntryKind.ADDED: ChangeKind.ADDED,
    EntryKind.CHANGED: ChangeKind.CHANGED,
    EntryKind.RESTORED: ChangeKind.RESTORED,
}


def _is_put_aside(row: _Known | DocumentRow) -> bool:
    return row.state == _EXCLUDED and row.state_code != ProblemCode.OUTSIDE_RULES


def with_members(session: Session, row: DocumentRow) -> list[DocumentRow]:
    """The document, and what is in it when it is an archive."""
    members = select(DocumentRow).where(DocumentRow.archive_id == row.id)
    return [row, *(session.scalars(members) if row.is_archive else ())]


def leave_out(row: DocumentRow, now: datetime) -> bool:
    """Excludes a document because of the rules. ``False`` when nobody else has to know."""
    if row.state in (_DELETED, _EXCLUDED):
        return False
    is_known = has_content(row.digest, row.is_archive) and not row.is_held
    problem = problems.outside_rules()
    row.state = DocumentState.EXCLUDED
    row.state_code = problem.code
    row.state_reason = problem.message
    row.state_next_step = problem.next_step
    row.changed_at = now
    return is_known


def has_content(digest: str | None, is_archive: bool) -> bool:
    """Whether others can have used this document. An archive is not one by itself."""
    return digest is not None and not is_archive


def _named(by_item: Mapping[str, _Known], ids: Iterable[str]) -> dict[str, _Known]:
    return {by_item[id_].id: by_item[id_] for id_ in ids if id_ in by_item}


def missing_for_sure(gone: Iterable[_Known], new_sizes: Counter[int | None]) -> list[_Known]:
    """The missing files that cannot be among the new ones, which are not read yet.

    When a folder gets another name, every file in it is missing and as many of the same
    sizes are new. Those were moved, and reading them shows it.
    """
    left = new_sizes.copy()
    missing = []
    for entry in gone:
        if not entry.is_present:
            continue
        size = entry.size if left[entry.size] else None
        if left[size]:
            left[size] -= 1
        else:
            missing.append(entry)
    return missing


def _by_digest(entries: Iterable[_Known]) -> dict[str, list[_Known]]:
    found: dict[str, list[_Known]] = defaultdict(list)
    for entry in entries:
        if entry.digest is not None:
            found[entry.digest].append(entry)
    return found


def _take_moved(movable: dict[str, list[_Known]], content: Content) -> _Known | None:
    """The missing document with this content. The one with the same name comes first."""
    candidates = movable.get(content.digest)
    if not candidates:
        return None
    name = content.item.name
    best = min(candidates, key=lambda entry: entry.path.rpartition("/")[2] != name)
    candidates.remove(best)
    return best


__all__ = ["EntryKind", "Limits", "Progress", "SyncState", "Syncer"]
