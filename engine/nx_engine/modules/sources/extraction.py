"""Turns stored files into text, and decides which text may be used.

A document becomes ``ready`` only when its text was read with enough confidence.
Everything else waits for a person (SRC-9).
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from datetime import datetime
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, AuditCategory
from nx_engine.contracts.sources import (
    TOPIC_DOCUMENT_CHANGED,
    ChangeKind,
    DocumentChange,
    DocumentState,
)
from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.connect import UPLOADS
from nx_engine.modules.sources.connectors.base import Person
from nx_engine.modules.sources.corrections import apply_again, changes_between
from nx_engine.modules.sources.forget import files_of_text
from nx_engine.modules.sources.held import hold, was_released
from nx_engine.modules.sources.models import (
    DecisionRow,
    DocumentRow,
    ReadingRow,
    SourceRow,
    SyncEntryRow,
    SyncRow,
    VersionRow,
)
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    Parser,
    ParserMissingError,
    ParseStoppedError,
    ReaderAwayError,
    ReadSettings,
)
from nx_engine.modules.sources.ports import ARTIFACT_TEXT, USE_READING, USE_VERSION, Ports
from nx_engine.modules.sources.readers import ReaderKind, reader_for
from nx_engine.modules.sources.reading import Reading, from_json, to_json
from nx_engine.modules.sources.states import confidence_limit, doubt_about, settle
from nx_engine.modules.sources.sync import EntryKind, Progress, SyncState
from nx_engine.modules.sources.unusual import (
    LEAST_LEFT,
    NEXT_STEP,
    HoldCode,
    HoldRules,
    share_left,
    too_little_left,
)
from nx_engine.modules.sources.versions import (
    corrections_of,
    keep_file,
    next_version,
    reading_in,
)

NO_PARSER = "parser_missing"
NO_TEXT = "no_text"
WAITS = "waits"
"""In ``SourceRow.reading``: why documents of the source wait for their reader."""
READ_AGAIN = "read_again"
"""The kind of a decision, see ``review.py``."""


_NOT_READ = frozenset({DocumentState.EXCLUDED.value, DocumentState.DELETED.value})


class Extractor:
    def __init__(
        self,
        ports: Ports,
        parser: Parser,
        *,
        progress: Callable[[Progress], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self._ports = ports
        self._parser = parser
        self.report = progress or (lambda _: None)
        self._should_stop = should_stop or (lambda: False)
        self._changes: list[DocumentChange] = []
        self._away: dict[str, ReaderAwayError] = {}
        """Readers that did not answer. Their documents wait, and the others are read."""
        self._waits: dict[str, ReaderAwayError] = {}
        """The sources of those documents."""
        self.counts: Counter[str] = Counter()

    def run(self, project_id: str, source_id: str | None = None) -> None:
        """Reads every document that is stored and not read yet. Raises ``ReaderAwayError`` at
        the end when a reader could not be asked."""
        found = (
            select(DocumentRow.id, DocumentRow.source_id)
            .where(
                DocumentRow.project_id == project_id,
                DocumentRow.state == DocumentState.STORED,
                DocumentRow.is_archive.is_(False),
            )
            .order_by(DocumentRow.id)
        )
        if source_id is not None:
            found = found.where(DocumentRow.source_id == source_id)
        with self._ports.read_session() as session:
            waiting = [(row.id, row.source_id) for row in session.execute(found)]
        for done, (document_id, _) in enumerate(waiting):
            self.report(Progress(done, len(waiting)))
            if self._should_stop():
                break
            self.read(document_id)
        else:
            self.report(Progress(len(waiting), len(waiting)))
            self._say_who_waits({source for _, source in waiting})
        self._finish(project_id, source_id)
        for error in self._away.values():
            raise error

    def read(self, document_id: str) -> None:
        """Reads one document. Uses the stored reading of the same content if there is one."""
        with self._ports.read_session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None or row.state != DocumentState.STORED:
                return  # Somebody decided about it since the list was made.
            source = session.get_one(SourceRow, row.source_id)
            if _is_still_coming_in(session, row):
                return
            digest, media_type, version = row.digest, row.media_type, row.version
            name, project_id = row.name, row.project_id
            again = row.read_again or {}
            settings = settings_of(source, media_type, again)
        if digest is None:
            return
        if settings.reader in self._away and media_type != filetypes.TEXT:
            self._waits[source.id] = self._away[settings.reader]
            return
        try:
            result = self.read_content(
                project_id,
                document_id,
                digest,
                media_type,
                settings,
                name,
                is_new_try=bool(again.get("try")),
            )
        except ParseStoppedError:
            return
        except ReaderAwayError as error:
            self._away[settings.reader] = self._waits[source.id] = error
            return
        if result.text_digest is not None:
            share = self._share_left(source, document_id, version, result.text_digest)
            if share is not None and share < LEAST_LEFT:
                self._hold(document_id, version, result, share)
                return
        corrected = self._correct_again(document_id, version, result.text_digest)
        with self._ports.session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None or row.state != DocumentState.STORED:
                return
            if row.version != version or row.digest != digest:
                return  # The file changed meanwhile, and its new version is read on its own.
            change = apply_reading(session, row, result, corrected, self._ports)
            if again.get("try"):
                row.read_again = {**again, "try": False}
                _note_outcome(session, row, result)
            self.counts[row.state] += 1
        if change is not None:
            self._changes.append(change)

    def _say_who_waits(self, source_ids: Iterable[str]) -> None:
        """The page of a source says why some of its documents are not read yet."""
        with self._ports.session() as session:
            for source_id in source_ids:
                source = session.get(SourceRow, source_id)
                if source is None:
                    continue
                error = self._waits.get(source_id)
                waits = {"message": error.detail, "next_step": error.next_step} if error else None
                if source.reading.get(WAITS) != waits:
                    source.reading = {**source.reading, WAITS: waits}

    def _share_left(
        self, source: SourceRow, document_id: str, version: int, text_digest: str
    ) -> float | None:
        """How much of the text that was in use is still in the new one (SRC-10).

        ``None`` when there is nothing to compare, or when a person has released this version.
        """
        if source.kind == UPLOADS or not HoldRules.from_dict(source.holding).check_rewrites:
            return None
        used_before = (
            select(VersionRow)
            .where(
                VersionRow.document_id == document_id,
                VersionRow.version < version,
                VersionRow.ready_at.is_not(None),
                VersionRow.text_digest.is_not(None),
            )
            .order_by(VersionRow.version.desc())
        )
        with self._ports.read_session() as session:
            now = session.get_one(VersionRow, (document_id, version))
            before = session.scalars(used_before).first()
            if (
                before is None
                or before.text_digest is None
                or before.digest == now.digest
                or now.ready_at is not None
                or was_released(session, now)
            ):
                return None
        return share_left(self.load(before.text_digest).text, self.load(text_digest).text)

    def _hold(self, document_id: str, number: int, result: ReadingRow, share: float) -> None:
        """The document goes back to the text that it had, and the new one waits."""
        now = self._ports.now()
        with self._ports.session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None or row.state != DocumentState.STORED or row.version != number:
                return
            version = session.get_one(VersionRow, (document_id, number))
            # A person can compare the two texts.
            version.read_digest = version.text_digest = result.text_digest
            version.page_count, version.confidence = result.page_count, result.confidence
            stays = session.scalars(
                select(VersionRow)
                .where(
                    VersionRow.document_id == document_id,
                    VersionRow.version < number,
                    VersionRow.ready_at.is_not(None),
                )
                .order_by(VersionRow.version.desc())
            ).first()
            sync_id = session.scalars(
                select(SyncRow.id)
                .where(SyncRow.source_id == row.source_id, SyncRow.started_at <= version.stored_at)
                .order_by(SyncRow.id.desc())
                .limit(1)
            ).one()
            reason = too_little_left(share)
            held = hold(
                session,
                row,
                version,
                {HoldCode.CONTENT: reason},
                now,
                person=_who_made(version),
                sync_id=sync_id,
                stays=stays,
            )
            held.share_left = share
            _change_report(session, sync_id, document_id, reason)
            self.counts[DocumentState.HELD.value] += 1
            self._changes.append(
                DocumentChange(
                    document_id=row.id,
                    project_id=row.project_id,
                    source_id=row.source_id,
                    kind=ChangeKind.CHANGED,
                    version=row.version,
                    at=now,
                    previous_version=number,
                    reason="The new version is held back, so the one before it stays in use.",
                )
            )

    def _correct_again(self, document_id: str, version: int, read_digest: str | None) -> str | None:
        """Puts the corrections of a person into another reading of the same file.

        Returns the new text, or ``None`` when there are no corrections, when one of them does
        not fit, or when the file is another one. Then a person has to look at them.
        """
        with self._ports.read_session() as session:
            now = session.get_one(VersionRow, (document_id, version))
            origin = corrections_of(now)
            before = session.get(VersionRow, (document_id, origin)) if origin is not None else None
            if (
                before is None
                or before.digest != now.digest
                or before.read_digest is None
                or before.text_digest is None
                or read_digest in (None, now.read_digest)
            ):
                return None
            raw_digest, text_digest = before.read_digest, before.text_digest
        assert read_digest is not None
        changes = changes_between(self.load(raw_digest), self.load(text_digest))
        corrected = apply_again(self.load(read_digest), changes)
        return (
            self._ports.artifacts.put(BytesIO(to_json(corrected)), ARTIFACT_TEXT)
            if corrected
            else None
        )

    def load(self, digest: str) -> Reading:
        with self._ports.artifacts.open(digest) as file:
            return from_json(file.read())

    def read_content(
        self,
        project_id: str,
        document_id: str,
        digest: str,
        media_type: str,
        settings: ReadSettings,
        name: str,
        *,
        is_new_try: bool = False,
    ) -> ReadingRow:
        """Uses the stored reading of the same content, or makes one. No document changes."""
        try:
            parser = self._parser.name(media_type, settings)
        except ParserMissingError as error:
            return _without_parser(digest, error, self._ports.now())
        key = settings.key(parser)
        with self._ports.read_session() as session:
            earlier = session.get(ReadingRow, (digest, key))
        # A person who asks again wants another try, for example with more time.
        if earlier is not None and not (is_new_try and earlier.problem):
            self._keep_earlier(project_id, document_id, earlier, name)
            return earlier
        row = ReadingRow(
            digest=digest,
            settings_key=key,
            parser=parser,
            made_at=self._ports.now(),
        )
        files: list[str] = []
        started = time.monotonic()
        try:
            with self._ports.artifacts.open(digest) as file:
                reading = self._parser.parse(file, media_type, digest, settings, self._should_stop)
        except ParserMissingError as error:
            return _without_parser(digest, error, self._ports.now())
        except ParseFailedError as error:
            row.problem = asdict(error.problem)
        else:
            data = to_json(reading)
            row.text_digest = self._ports.artifacts.put(BytesIO(data), ARTIFACT_TEXT)
            files = [row.text_digest, *(p.image_digest for p in reading.pages if p.image_digest)]
            row.page_count = len(reading.pages)
            row.confidence = reading.confidence
            if not reading.text.strip():
                row.problem = {
                    "code": NO_TEXT,
                    "message": "No text was found in this file.",
                    "next_step": "Look at the page. Read it again with OCR, or exclude it.",
                }
        row.seconds = time.monotonic() - started
        with self._ports.session() as session:
            document = session.get(DocumentRow, document_id)
            if document is None or document.state in _NOT_READ:
                # Nothing uses the new files, so the store deletes them.
                return row
            session.merge(row)
            self._keep(project_id, row, files, name)
        return row

    def _keep_earlier(
        self, project_id: str, document_id: str, reading: ReadingRow, name: str
    ) -> None:
        """The text can come from another project, which can be deleted before this one. On a team
        server this project also gets files of its own."""
        if reading.text_digest is None:
            return
        is_kept = exists().where(
            VersionRow.digest == reading.digest,
            VersionRow.read_digest == reading.text_digest,
            DocumentRow.id == VersionRow.document_id,
            DocumentRow.project_id == project_id,
        )
        with self._ports.read_session() as session:
            if session.scalar(select(is_kept)):
                return
        files = files_of_text(self._ports, reading.text_digest)
        with self._ports.session() as session:
            document = session.get(DocumentRow, document_id)
            if document is not None and document.state not in _NOT_READ:
                self._keep(project_id, reading, files, name)

    def _keep(self, project_id: str, reading: ReadingRow, files: Iterable[str], name: str) -> None:
        with self._ports.artifacts.working_for(project_id):
            for stored in files:
                self._ports.artifacts.use(
                    stored,
                    USE_READING,
                    reading_in(project_id, reading),
                    label=f"Text of {name}",
                )

    def _finish(self, project_id: str, source_id: str | None) -> None:
        if not self.counts:
            return
        self._ports.security.audit.record(
            "sources.documents_read",
            "source" if source_id else "project",
            source_id or project_id,
            {f"{state}_count": count for state, count in self.counts.items()},
            category=AuditCategory.JOB,
            project_id=project_id,
            actor=THE_APP,
        )
        for change in self._changes:
            self._ports.events.publish(TOPIC_DOCUMENT_CHANGED, change.as_dict())
        self._changes.clear()


def _without_parser(digest: str, error: ParserMissingError, now: datetime) -> ReadingRow:
    """Not kept, because installing the add-on changes the answer."""
    return ReadingRow(
        digest=digest,
        settings_key="",
        parser="",
        made_at=now,
        seconds=0.0,
        problem={"code": NO_PARSER, "message": error.message, "next_step": error.next_step},
    )


def _is_still_coming_in(session: Session, row: DocumentRow) -> bool:
    """A running sync can still find that too much has changed, and hold this one back as well.
    When it ends, it asks for its documents to be read."""
    running = select(SyncRow.id).where(
        SyncRow.source_id == row.source_id,
        SyncRow.state == SyncState.RUNNING,
        SyncRow.started_at <= row.changed_at,
    )
    return session.scalars(running).first() is not None


def _who_made(version: VersionRow) -> Person | None:
    if version.changed_by is None:
        return None
    return Person(version.changed_by, version.changed_by_name or version.changed_by)


def _change_report(session: Session, sync_id: str, document_id: str, reason: str) -> None:
    """The report of the sync said that the document has changed."""
    entry = session.scalars(
        select(SyncEntryRow).where(
            SyncEntryRow.sync_id == sync_id,
            SyncEntryRow.document_id == document_id,
            SyncEntryRow.kind.in_([EntryKind.ADDED, EntryKind.CHANGED, EntryKind.RESTORED]),
        )
    ).first()
    if entry is None:
        return
    sync = session.get_one(SyncRow, sync_id)
    counts = Counter(sync.counts)
    counts[entry.kind] -= 1
    counts[EntryKind.HELD.value] += 1
    sync.counts = dict(counts)
    if sync.activity is not None:
        sync.activity = {**sync.activity, "held": sync.activity["held"] + 1}
    entry.kind = EntryKind.HELD
    entry.code = HoldCode.CONTENT
    entry.message = reason
    entry.next_step = NEXT_STEP


def apply_reading(
    session: Session, row: DocumentRow, result: ReadingRow, corrected: str | None, ports: Ports
) -> DocumentChange | None:
    """Gives a document its text and its state. Returns a change that others must know.

    ``corrected`` is the text with the corrections that a person made before, if they fit.
    """
    now = ports.now()
    limit = confidence_limit(session, row.project_id)
    version = session.get_one(VersionRow, (row.id, row.version))
    if result.problem is not None and version.ready_at is not None:
        # It could not be read again, so the text that was there stays.
        settle(row, version, doubt_about(version, limit), now)
        return None
    previous = None
    if result.text_digest is None or version.read_digest != result.text_digest:
        if version.ready_at is not None:
            # Pairs may already point at the old text, so that version stays as it is.
            previous = version.version
            version = new_text_version(session, row, version, ports)
        version.read_digest = version.text_digest = result.text_digest
        version.page_count = result.page_count
        version.confidence = result.confidence
        if corrected is not None:
            keep_text(ports, version, corrected)
            version.corrections_from = None
    row.page_count = version.page_count
    row.confidence = version.confidence
    row.corrected = version.corrected
    # A person can have typed the text of a page on which the parser finds none.
    problem = result.problem if version.checked_at is None else None
    settle(row, version, problem or doubt_about(version, limit), now)
    if previous is None:
        return None
    return DocumentChange(
        document_id=row.id,
        project_id=row.project_id,
        source_id=row.source_id,
        kind=ChangeKind.CHANGED,
        version=row.version,
        at=now,
        previous_version=previous,
        reason="The file was read again.",
    )


def new_text_version(
    session: Session, row: DocumentRow, old: VersionRow, ports: Ports
) -> VersionRow:
    """Another version of the same file, for another text."""
    row.version = next_version(session, row)
    version = VersionRow(
        document_id=row.id,
        version=row.version,
        digest=old.digest,
        media_type=old.media_type,
        size_bytes=old.size_bytes,
        path=row.path,
        source_version_label=old.source_version_label,
        modified_at=old.modified_at,
        stored_at=ports.now(),
        corrected=False,
        corrections_from=corrections_of(old),
    )
    session.add(version)
    keep_file(ports, version)
    return version


def keep_text(ports: Ports, version: VersionRow, digest: str) -> None:
    """A corrected text belongs to one version. What a parser read belongs to the file."""
    version.text_digest = digest
    version.corrected = True
    ports.artifacts.use(
        digest,
        USE_VERSION,
        f"{version.document_id}/{version.version}",
        label=f"Corrected text of {PurePosixPath(version.path).name}, version {version.version}",
    )


def _note_outcome(session: Session, row: DocumentRow, result: ReadingRow) -> None:
    """The decision to read again gets its answer, for the history of the document."""
    asked = (
        select(DecisionRow)
        .where(DecisionRow.document_id == row.id, DecisionRow.kind == READ_AGAIN)
        .order_by(DecisionRow.id.desc())
        .limit(1)
    )
    decision = session.scalars(asked).first()
    if decision is None:
        return
    decision.new_version = row.version
    if result.problem is not None:
        decision.outcome = str(result.problem["message"])
    elif row.confidence is None:
        decision.outcome = "It was read again."
    else:
        decision.outcome = f"It was read with a confidence of {row.confidence:.2f}."


def settings_of(
    source: SourceRow, media_type: str, again: Mapping[str, Any] | None = None
) -> ReadSettings:
    """As the source says, or as a person chose for one document."""
    chosen = {**(source.reading.get("settings") or {}), **((again or {}).get("settings") or {})}
    readers = chosen.pop("readers", None) or {}
    if chosen.get("force_ocr"):
        # Only this one can read every page as a picture.
        chosen["reader"] = ReaderKind.DOCUMENTS
    elif not chosen.get("reader"):
        chosen["reader"] = reader_for(media_type, readers)
    return ReadSettings(**{**chosen, "languages": tuple(chosen.get("languages", ("en",)))})
