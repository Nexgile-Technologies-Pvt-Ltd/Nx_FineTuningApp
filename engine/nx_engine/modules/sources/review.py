"""The queue of documents that a person has to look at, and what a person decides (SRC-9).

Nothing in the queue reaches `curation`, because a text that is not ready is never handed out.
Each decision is kept with the document. The activity log gets the same, with the digests of the
old and the new text instead of the texts, because it must not hold what a document says.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from io import BytesIO
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import ProjectNotFoundError
from nx_engine.contracts.security import Actor
from nx_engine.contracts.sources import (
    TOPIC_DOCUMENT_CHANGED,
    ChangeKind,
    DocumentChange,
    DocumentNotFoundError,
    DocumentState,
    SourcesError,
    TextNotAvailableError,
)
from nx_engine.modules.sources.corrections import (
    Change,
    Correction,
    Match,
    changes_between,
    correct,
    find_again,
)
from nx_engine.modules.sources.extraction import (
    NO_PARSER,
    NO_TEXT,
    READ_AGAIN,
    keep_text,
    new_text_version,
    settings_of,
)
from nx_engine.modules.sources.held import ask_again
from nx_engine.modules.sources.languages import ReadingChoice
from nx_engine.modules.sources.models import (
    DecisionRow,
    DocumentRow,
    ProjectRow,
    SourceRow,
    VersionRow,
)
from nx_engine.modules.sources.ports import ARTIFACT_TEXT, Ports
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.reader_server import ReaderServer
from nx_engine.modules.sources.readers import ReaderChoiceError, ReaderKind
from nx_engine.modules.sources.reading import Reading, from_json, to_json
from nx_engine.modules.sources.states import (
    BY_PERSON,
    CORRECTIONS,
    LOW_CONFIDENCE,
    NO_CONFIDENCE,
    SENT_BACK,
    confidence_limit,
    doubt_about,
    settle,
    settle_again,
    wait_for,
)

MAX_REASON = 300
"""What one entry of the activity log can hold."""
_AT_ONCE = 200
_HAVE_CONTENT = (DocumentState.READY, DocumentState.NEEDS_REVIEW)
"""Decisions that are saved in one step, so that nobody waits long for the database."""
_HAVE_TEXT = frozenset({LOW_CONFIDENCE, NO_CONFIDENCE, CORRECTIONS, SENT_BACK})
"""Only these can be accepted as they are. The others have no text that could be right."""
_ITS_VERSION = and_(
    VersionRow.document_id == DocumentRow.id, VersionRow.version == DocumentRow.version
)


class DecisionKind(StrEnum):
    ACCEPT = "accept"
    CORRECT = "correct"
    READ_AGAIN = READ_AGAIN
    EXCLUDE = "exclude"
    INCLUDE = "include"
    SEND_BACK = "send_back"


class DecisionError(SourcesError):
    code = "sources.decision_not_possible"
    status = 409


class TextChangedError(SourcesError):
    code = "sources.text_changed"
    status = 409


class ReasonError(SourcesError):
    code = "sources.reason_not_valid"
    status = 422


class LimitError(SourcesError):
    code = "sources.limit_not_valid"
    status = 422


@dataclass(frozen=True, slots=True)
class HowToRead:
    """What a person chooses when one document is read again."""

    languages: tuple[str, ...]
    force_ocr: bool = False
    seconds: int = 600
    reader: str | None = None
    """Another reader for this document. ``None`` is the one of its source."""


@dataclass(frozen=True, slots=True)
class Group:
    code: str
    count: int
    can_accept: bool


@dataclass(frozen=True, slots=True)
class Queue:
    groups: tuple[Group, ...]
    waiting: int
    ready: int
    reading: int
    limit: float
    lines: tuple[str, ...]
    """The model lines that go on without these documents."""
    as_of: datetime


@dataclass(frozen=True, slots=True)
class Result:
    """What came of a decision about many documents."""

    done: int
    not_done: int
    """Something happened to them after the person had looked."""
    job_id: str | None = None


@dataclass(frozen=True, slots=True)
class ForReview:
    """What a person needs beside the page and its text."""

    text_id: str | None
    """Send it back with a decision, so that it is about the text that the person saw."""
    code: str | None
    earlier: tuple[Match, ...]
    """Corrections of an earlier text of this document, and where they belong in this one."""
    how: Mapping[str, Any]
    is_reading: bool
    can: frozenset[DecisionKind]


class Review:
    """Makes the decisions. ``SourcesService.review`` is the one of a workspace."""

    def __init__(
        self, ports: Ports, start_reading: Callable[..., str], server: ReaderServer
    ) -> None:
        self._ports = ports
        self._start_reading = start_reading
        self._server = server

    # The queue

    def queue(self, project_id: str) -> Queue:
        as_of = self._ports.now()
        code = DocumentRow.state_code
        with self._ports.read_session() as session:
            rows = session.execute(
                select(code, func.count())
                .where(*_waiting(project_id))
                .group_by(code)
                .order_by(func.count().desc(), code)
            ).all()
            others = {
                state: count
                for state, count in session.execute(
                    select(DocumentRow.state, func.count())
                    .where(DocumentRow.project_id == project_id, DocumentRow.is_archive.is_(False))
                    .group_by(DocumentRow.state)
                )
            }
            limit = confidence_limit(session, project_id)
        groups = tuple(Group(code or "", count, code in _HAVE_TEXT) for code, count in rows)
        return Queue(
            groups=groups,
            waiting=sum(group.count for group in groups),
            ready=others.get(DocumentState.READY, 0),
            reading=others.get(DocumentState.STORED, 0),
            limit=limit,
            lines=self._lines(project_id) if groups else (),
            as_of=as_of,
        )

    def _lines(self, project_id: str) -> tuple[str, ...]:
        try:
            return tuple(line.name for line in self._ports.projects().list_lines(project_id))
        except ProjectNotFoundError:
            return ()

    def look_at(self, document_id: str) -> ForReview:
        with self._ports.read_session() as session:
            row = _get(session, document_id)
            source = session.get(SourceRow, row.source_id)
            version = session.get(VersionRow, (row.id, row.version))
            origin = version.corrections_from if version is not None else None
            before = session.get(VersionRow, (row.id, origin)) if origin is not None else None
        text_id = version.text_digest if version is not None else None
        earlier: tuple[Match, ...] = ()
        if before is not None and before.read_digest and before.text_digest and text_id:
            changes = changes_between(
                self._load(before.read_digest), self._load(before.text_digest)
            )
            earlier = tuple(find_again(self._load(text_id), changes))
        chosen = (row.read_again or {}).get("settings") or (
            (source.reading.get("settings") if source is not None else None) or {}
        )
        return ForReview(
            text_id=text_id,
            code=row.state_code,
            earlier=earlier,
            how=asdict(
                HowToRead(
                    ReadingChoice.from_dict(chosen).languages,
                    bool(chosen.get("force_ocr", False)),
                    int(chosen.get("seconds", 600)),
                    settings_of(source, row.media_type, row.read_again).reader if source else None,
                )
            ),
            is_reading=row.state == DocumentState.STORED,
            can=frozenset(kind for kind in DecisionKind if _why_not(kind, row, version) is None),
        )

    def history(self, document_id: str) -> list[DecisionRow]:
        """What people decided about this document, the newest first."""
        found = select(DecisionRow).where(DecisionRow.document_id == document_id)
        with self._ports.read_session() as session:
            _get(session, document_id)
            return list(session.scalars(found.order_by(DecisionRow.id.desc()).limit(200)))

    def changes_of(self, document_id: str, decision_id: str) -> list[Change]:
        """The old and the new words of a correction."""
        with self._ports.read_session() as session:
            row = session.get(DecisionRow, decision_id)
        if row is None or row.document_id != document_id:
            raise DocumentNotFoundError("This decision does not exist.", "Load the page again.")
        if row.old_text_digest is None or row.new_text_digest is None:
            return []
        if not self._has_texts(row):
            raise DecisionError(
                "The texts of this correction were deleted with the original.", "Nothing to do."
            )
        return changes_between(self._load(row.old_text_digest), self._load(row.new_text_digest))

    def _has_texts(self, row: DecisionRow) -> bool:
        wanted = [row.old_text_digest, row.new_text_digest]
        found = select(VersionRow.text_digest, VersionRow.read_digest).where(
            VersionRow.document_id == row.document_id
        )
        with self._ports.read_session() as session:
            kept = {digest for pair in session.execute(found) for digest in pair}
        return kept.issuperset(wanted)

    # The limit

    def set_limit(self, project_id: str, limit: float, *, actor: Actor | None = None) -> None:
        """Changes the limit, and looks at every document again that no person has checked."""
        if not 0 <= limit <= 1:
            raise LimitError("The limit is a number from 0 to 1.", "Choose for example 0.8.")
        now = self._ports.now()
        changes: list[DocumentChange] = []
        with self._ports.session() as session:
            old = confidence_limit(session, project_id)
            if limit == old:
                return
            session.merge(ProjectRow(project_id=project_id, confidence_limit=limit, updated_at=now))
            low, high = sorted((old, limit))
            code = DocumentRow.state_code
            for row, version in session.execute(
                select(DocumentRow, VersionRow)
                .join(VersionRow, _ITS_VERSION)
                .where(
                    DocumentRow.project_id == project_id,
                    or_(DocumentRow.state == DocumentState.READY, code == LOW_CONFIDENCE),
                    VersionRow.confidence >= low,
                    VersionRow.confidence < high,
                    VersionRow.checked_at.is_(None),
                )
            ):
                was_ready = row.state == DocumentState.READY
                settle(row, version, doubt_about(version, limit), now)
                if was_ready != (row.state == DocumentState.READY):
                    kind = ChangeKind.EXCLUDED if was_ready else ChangeKind.INCLUDED
                    changes.append(_change(row, kind, now))
            self._ports.security.audit.record(
                "sources.review_limit_changed",
                "project",
                project_id,
                {
                    "old_limit": f"{old:.2f}",
                    "new_limit": f"{limit:.2f}",
                    "document_count": len(changes),
                },
                project_id=project_id,
                actor=actor,
                session=session,
            )
        self._announce(changes)

    # One document

    def accept(self, document_id: str, text_id: str, *, actor: Actor | None = None) -> None:
        """The text is right as it is."""
        with self._ports.session() as session:
            row, version = self._open_text(session, document_id, DecisionKind.ACCEPT, text_id)
            change = self._accept(session, row, version, actor)
        self._announce([change])

    def correct(
        self, document_id: str, text_id: str, wanted: Correction, *, actor: Actor | None = None
    ) -> None:
        """Replaces words of the text. The document is ready then, as a person has read it."""
        with self._ports.read_session() as session:
            row = _get(session, document_id)
            version = session.get(VersionRow, (row.id, row.version))
            _require(DecisionKind.CORRECT, row, version, text_id)
        new = correct(self._load(text_id), wanted)
        with self._ports.artifacts.working_for(row.project_id):
            change = self._replace(row.id, text_id, new, actor)
        self._announce([change])

    def _replace(
        self, document_id: str, text_id: str, new: Reading, actor: Actor | None
    ) -> DocumentChange:
        digest = self._ports.artifacts.put(BytesIO(to_json(new)), ARTIFACT_TEXT)
        if digest == text_id:
            raise DecisionError(
                "Nothing was changed in this text.", "Accept the text if it is right as it is."
            )
        now = self._ports.now()
        with self._ports.session() as session:
            row, version = self._open_text(session, document_id, DecisionKind.CORRECT, text_id)
            decision = self._decision(row, DecisionKind.CORRECT, actor, now)
            kind, previous = ChangeKind.INCLUDED, None
            if version.ready_at is not None:
                # Pairs may already point at the old text, so that version stays as it is.
                kind, previous = ChangeKind.TEXT_CORRECTED, version.version
                raw = version.read_digest
                version = new_text_version(session, row, version, self._ports)
                version.read_digest = raw
                version.page_count, version.confidence = row.page_count, row.confidence
            keep_text(self._ports, version, digest)
            version.checked_at = now
            version.corrections_from = version.doubt = None
            row.corrected = True
            settle(row, version, None, now)
            decision.new_version = version.version
            decision.old_text_digest, decision.new_text_digest = text_id, digest
            self._save(session, row, decision, actor)
            return _change(row, kind, now, previous)

    def send_back(self, document_id: str, reason: str, *, actor: Actor | None = None) -> None:
        """Somebody saw a mistake in a text that is in use. It waits until a person checked it."""
        words = clean_reason(reason)
        now = self._ports.now()
        with self._ports.session() as session:
            row = _get(session, document_id)
            if row.state == DocumentState.NEEDS_REVIEW:
                return
            version = session.get(VersionRow, (row.id, row.version))
            problem = _why_not(DecisionKind.SEND_BACK, row, version)
            if version is None or problem is not None:
                raise TextNotAvailableError(
                    f"{row.name} has no text that is in use.",
                    problem.next_step if problem else "Sync its source.",
                    DocumentState(row.state),
                )
            decision = self._decision(row, DecisionKind.SEND_BACK, actor, now)
            decision.reason = version.doubt = words
            decision.old_text_digest = decision.new_text_digest = version.text_digest
            settle(row, version, doubt_about(version, 0), now)
            self._save(session, row, decision, actor)
            change = _change(row, ChangeKind.EXCLUDED, now)
        self._announce([change])

    def read_again(self, document_id: str, how: HowToRead, *, actor: Actor | None = None) -> str:
        """Returns the ID of the job. The document waits until it has been read."""
        settings = _checked(how)
        with self._ports.session() as session:
            row, _ = self._open(session, document_id, DecisionKind.READ_AGAIN)
            self._server.check_reader(settings.get("reader"), row.media_type)
            self._ask_to_read(session, row, settings, actor)
            project_id = row.project_id
        return self._start_reading(project_id)

    def exclude(self, document_id: str, reason: str, *, actor: Actor | None = None) -> None:
        """Nothing new is made from the document. What was made of it is flagged."""
        words = clean_reason(reason)
        with self._ports.session() as session:
            row, _ = self._open(session, document_id, DecisionKind.EXCLUDE)
            change = self._exclude(session, row, words, actor)
        self._announce([change] if change else [])

    def include(self, document_id: str, *, actor: Actor | None = None) -> str | None:
        """Takes a document back that a person left out. Returns a job when it is read now."""
        now = self._ports.now()
        change = None
        with self._ports.session() as session:
            row, version = self._open(session, document_id, DecisionKind.INCLUDE)
            source = session.get_one(SourceRow, row.source_id)
            decision = self._decision(row, DecisionKind.INCLUDE, actor, now)
            # The file can have changed since, and no sync has looked at it.
            row.source_version = None
            source.marker = None
            if row.archive_id is not None:
                session.get_one(DocumentRow, row.archive_id).source_version = None
            if version is None:
                wait_for(row, DocumentState.LISTED, now)
                row.state_reason = "The next sync fetches this file."
            elif row.is_held:
                ask_again(session, row, now)
            elif version.ready_at is None:
                wait_for(row, DocumentState.STORED, now)
            else:
                settle_again(session, row, now)
                change = _change(row, ChangeKind.INCLUDED, now)
            self._save(session, row, decision, actor)
            must_read, project_id = row.state == DocumentState.STORED, row.project_id
        self._announce([change] if change else [])
        return self._start_reading(project_id) if must_read else None

    # Many documents

    def decide(
        self,
        project_id: str,
        kind: DecisionKind,
        as_of: datetime,
        *,
        code: str | None = None,
        document_ids: Sequence[str] = (),
        reason: str = "",
        how: HowToRead | None = None,
        actor: Actor | None = None,
    ) -> Result:
        """The same decision for a whole group, or for the documents that were chosen.

        A document that came to the queue or changed after ``as_of`` is left as it is, because
        the person has not seen it.
        """
        if (code is None) == (not document_ids):
            raise DecisionError("Nothing was chosen.", "Choose one group, or some documents.")
        words = clean_reason(reason) if kind is DecisionKind.EXCLUDE else ""
        settings = _checked(how) if how is not None else None
        if kind not in (DecisionKind.ACCEPT, DecisionKind.EXCLUDE, DecisionKind.READ_AGAIN) or (
            kind is DecisionKind.READ_AGAIN and settings is None
        ):
            raise DecisionError(
                "This cannot be decided for several documents at once.", "Open one document."
            )
        found = select(DocumentRow.id).where(*_waiting(project_id))
        if code is not None:
            found = found.where(DocumentRow.state_code == code)
        with self._ports.read_session() as session:
            there = list(session.scalars(found.order_by(DocumentRow.id)))
        wanted = there if code is not None else list(dict.fromkeys(document_ids))
        done = 0
        for some in batched(wanted, _AT_ONCE):
            changes = []
            with self._ports.session() as session:
                rows = session.execute(
                    select(DocumentRow, VersionRow)
                    .outerjoin(VersionRow, _ITS_VERSION)
                    .where(
                        *_waiting(project_id),
                        DocumentRow.id.in_(some),
                        DocumentRow.changed_at <= as_of,
                    )
                ).all()
                for row, version in rows:
                    if _why_not(kind, row, version) is not None:
                        continue
                    if kind is DecisionKind.ACCEPT and version is not None:
                        changes.append(self._accept(session, row, version, actor, len(wanted)))
                    elif kind is DecisionKind.EXCLUDE:
                        change = self._exclude(session, row, words, actor, len(wanted))
                        changes += [change] if change else []
                    elif settings is not None:
                        if not self._server.can_read(settings.get("reader"), row.media_type):
                            continue
                        self._ask_to_read(session, row, settings, actor, len(wanted))
                    done += 1
            self._announce(changes)
        job_id = None
        if done and kind is DecisionKind.READ_AGAIN:
            job_id = self._start_reading(project_id)
        return Result(done, len(wanted) - done, job_id)

    def read_source_again(self, source_id: str, *, actor: Actor | None = None) -> Result:
        """Reads every document of a source with the settings that the source has now. The texts
        that are in use stay until a new one is there, and pairs keep the version they point to."""
        found = select(DocumentRow.id).where(
            DocumentRow.source_id == source_id, DocumentRow.state.in_(_HAVE_CONTENT)
        )
        with self._ports.read_session() as session:
            source = session.get(SourceRow, source_id)
            if source is None:
                raise DecisionError("This source does not exist.", "Load the list again.")
            wanted = list(session.scalars(found.order_by(DocumentRow.id)))
        done = 0
        for some in batched(wanted, _AT_ONCE):
            with self._ports.session() as session:
                rows = session.execute(
                    select(DocumentRow, VersionRow)
                    .outerjoin(VersionRow, _ITS_VERSION)
                    .where(DocumentRow.id.in_(some))
                ).all()
                for row, version in rows:
                    if _why_not(DecisionKind.READ_AGAIN, row, version) is not None:
                        continue
                    # What a person chose for this document alone stays, except for the reader.
                    settings = dict((row.read_again or {}).get("settings") or {})
                    settings.pop("reader", None)
                    self._ask_to_read(session, row, settings, actor, len(wanted))
                    done += 1
        job_id = self._start_reading(source.project_id, source_id) if done else None
        return Result(done, len(wanted) - done, job_id)

    # Inside

    @staticmethod
    def _open(
        session: Session, document_id: str, kind: DecisionKind
    ) -> tuple[DocumentRow, VersionRow | None]:
        row = _get(session, document_id)
        version = session.get(VersionRow, (row.id, row.version))
        _require(kind, row, version)
        return row, version

    @staticmethod
    def _open_text(
        session: Session, document_id: str, kind: DecisionKind, text_id: str
    ) -> tuple[DocumentRow, VersionRow]:
        row = _get(session, document_id)
        version = session.get(VersionRow, (row.id, row.version))
        _require(kind, row, version, text_id)
        return row, session.get_one(VersionRow, (row.id, row.version))

    def _accept(
        self,
        session: Session,
        row: DocumentRow,
        version: VersionRow,
        actor: Actor | None,
        together: int = 1,
    ) -> DocumentChange:
        now = self._ports.now()
        decision = self._decision(row, DecisionKind.ACCEPT, actor, now)
        decision.old_text_digest = decision.new_text_digest = version.text_digest
        version.checked_at = now
        version.corrections_from = version.doubt = None
        settle(row, version, None, now)
        self._save(session, row, decision, actor, together)
        return _change(row, ChangeKind.INCLUDED, now)

    def _exclude(
        self,
        session: Session,
        row: DocumentRow,
        reason: str,
        actor: Actor | None,
        together: int = 1,
    ) -> DocumentChange | None:
        now = self._ports.now()
        decision = self._decision(row, DecisionKind.EXCLUDE, actor, now)
        decision.reason = reason
        row.state = DocumentState.EXCLUDED
        row.state_code = BY_PERSON
        row.state_reason = f"Left out by a person: {reason}"
        row.state_next_step = "Take it back if you need this document."
        row.changed_at = now
        self._save(session, row, decision, actor, together)
        return _change(row, ChangeKind.EXCLUDED, now) if row.digest is not None else None

    def _ask_to_read(
        self,
        session: Session,
        row: DocumentRow,
        settings: Mapping[str, Any],
        actor: Actor | None,
        together: int = 1,
    ) -> None:
        now = self._ports.now()
        decision = self._decision(row, DecisionKind.READ_AGAIN, actor, now)
        source = session.get_one(SourceRow, row.source_id)
        used = settings_of(source, row.media_type, {"settings": settings})
        decision.settings = {
            "languages": list(used.languages),
            "force_ocr": used.force_ocr,
            "seconds": used.seconds,
            "reader": str(used.reader),
        }
        row.read_again = {"settings": dict(settings), "try": True}
        wait_for(row, DocumentState.STORED, now)
        self._save(session, row, decision, actor, together)

    def _decision(
        self, row: DocumentRow, kind: DecisionKind, actor: Actor | None, now: datetime
    ) -> DecisionRow:
        return DecisionRow(
            project_id=row.project_id,
            document_id=row.id,
            kind=kind,
            about=row.state_reason,
            version=row.version,
            new_version=row.version,
            made_by=(actor or self._ports.security.identity.current()).name,
            made_at=now,
        )

    def _save(
        self,
        session: Session,
        row: DocumentRow,
        decision: DecisionRow,
        actor: Actor | None,
        together: int = 1,
    ) -> None:
        session.add(decision)
        details: dict[str, str | int | bool | None] = {
            "version": decision.version,
            "new_version": decision.new_version,
            "old_text_digest": decision.old_text_digest,
            "new_text_digest": decision.new_text_digest,
            "reason": decision.reason,
            "decided_together_count": together,
        }
        if decision.settings is not None:
            details |= {
                "languages": ", ".join(decision.settings["languages"]),
                "force_ocr": decision.settings["force_ocr"],
                "seconds": decision.settings["seconds"],
                "reader": decision.settings["reader"],
            }
        self._ports.security.audit.record(
            _ACTIONS[DecisionKind(decision.kind)],
            "document",
            row.id,
            {key: value for key, value in details.items() if value is not None},
            project_id=row.project_id,
            actor=actor,
            session=session,
        )

    def _load(self, digest: str) -> Reading:
        with self._ports.artifacts.open(digest) as file:
            return from_json(file.read())

    def _announce(self, changes: Iterable[DocumentChange]) -> None:
        for change in changes:
            self._ports.events.publish(TOPIC_DOCUMENT_CHANGED, change.as_dict())


_ACTIONS = {
    DecisionKind.ACCEPT: "sources.document_accepted",
    DecisionKind.CORRECT: "sources.document_corrected",
    DecisionKind.READ_AGAIN: "sources.document_read_again",
    DecisionKind.EXCLUDE: "sources.document_excluded",
    DecisionKind.INCLUDE: "sources.document_included",
    DecisionKind.SEND_BACK: "sources.document_sent_back",
}


def _waiting(project_id: str) -> tuple[ColumnElement[bool], ...]:
    return (
        DocumentRow.project_id == project_id,
        DocumentRow.state == DocumentState.NEEDS_REVIEW,
        DocumentRow.is_archive.is_(False),
    )


def _get(session: Session, document_id: str) -> DocumentRow:
    row = session.get(DocumentRow, document_id)
    if row is None or row.is_archive:
        raise DocumentNotFoundError(
            "This document is not in the workspace.",
            "Check whether its source was removed, or choose another document.",
        )
    return row


def _require(
    kind: DecisionKind, row: DocumentRow, version: VersionRow | None, text_id: str | None = None
) -> None:
    problem = _why_not(kind, row, version)
    if problem is not None:
        raise problem
    if text_id is not None and (version is None or version.text_digest != text_id):
        raise TextChangedError(
            f"The text of {row.name} has changed since you opened it.",
            "Load the page again, and look at the new text.",
        )


def _why_not(
    kind: DecisionKind, row: DocumentRow, version: VersionRow | None
) -> SourcesError | None:
    """Why this cannot be decided now."""
    state = row.state
    if kind is DecisionKind.INCLUDE:
        if row.state_code == BY_PERSON:
            return None
        if state == DocumentState.EXCLUDED:
            return DecisionError(
                f"{row.name} was not left out by a decision about it.",
                row.state_next_step or "Open its source.",
            )
        return DecisionError(f"{row.name} is not left out.", "Load the page again.")
    if state in (DocumentState.EXCLUDED, DocumentState.DELETED):
        return DecisionError(
            f"{row.name} is not in use. {row.state_reason or ''}".strip(),
            row.state_next_step or "Load the page again.",
        )
    if kind is DecisionKind.EXCLUDE:
        return None
    if state == DocumentState.STORED:
        return DecisionError(
            f"{row.name} is being read right now.", "Wait until it has been read, then decide."
        )
    if version is None or state not in (DocumentState.READY, DocumentState.NEEDS_REVIEW):
        return DecisionError(
            f"The app has no content of {row.name}.", row.state_next_step or "Sync its source."
        )
    if kind is DecisionKind.READ_AGAIN:
        return None
    if version.text_digest is None:
        return DecisionError(
            f"{row.name} has no text.", "Read it again with other settings, or leave it out."
        )
    if kind is DecisionKind.SEND_BACK and state == DocumentState.NEEDS_REVIEW:
        return DecisionError(f"{row.name} waits for a person already.", "Nothing to do.")
    if kind is DecisionKind.ACCEPT and row.state_code not in _HAVE_TEXT:
        if state == DocumentState.READY:
            return DecisionError(f"{row.name} is ready already.", "Nothing to do.")
        return DecisionError(
            f"{row.name} has no text to accept.",
            "Type the text, read the document again, or leave it out.",
        )
    return None


def _checked(how: HowToRead) -> dict[str, Any]:
    settings = {
        "languages": list(ReadingChoice.of(how.languages).languages),
        "force_ocr": how.force_ocr,
        "seconds": max(60, min(how.seconds, 24 * 60 * 60)),
    }
    if how.reader is None:
        return settings
    if how.force_ocr and how.reader != ReaderKind.DOCUMENTS:
        raise ReaderChoiceError(
            "Only the document reader can read every page as a picture.",
            "Choose the document reader, or leave that out.",
        )
    return {**settings, "reader": how.reader}


def clean_reason(reason: str) -> str:
    clean = " ".join(reason.split())
    if not clean or len(clean) > MAX_REASON:
        raise ReasonError(
            f"A reason needs 1 to {MAX_REASON} characters.",
            "Write the reason in a few words. Others see it later.",
        )
    return clean


def _change(
    row: DocumentRow, kind: ChangeKind, at: datetime, previous: int | None = None
) -> DocumentChange:
    return DocumentChange(
        document_id=row.id,
        project_id=row.project_id,
        source_id=row.source_id,
        kind=kind,
        version=row.version,
        at=at,
        previous_version=previous,
        reason=row.state_reason,
    )


WORDS = {
    LOW_CONFIDENCE: "Read with low confidence",
    NO_CONFIDENCE: "Read without a confidence value",
    CORRECTIONS: "Changed after a correction",
    SENT_BACK: "Sent back by a person",
    NO_TEXT: "No text found",
    NO_PARSER: "The document reader is not installed",
    ProblemCode.TOO_SLOW: "Took too long to read",
    ProblemCode.NOT_PARSED: "The document reader could not make sense of it",
    ProblemCode.DAMAGED: "Damaged",
    ProblemCode.PASSWORD: "Protected with a password",
    ProblemCode.TOO_LARGE: "Too large when it is unpacked",
}
"""The groups of the queue, for a person."""
