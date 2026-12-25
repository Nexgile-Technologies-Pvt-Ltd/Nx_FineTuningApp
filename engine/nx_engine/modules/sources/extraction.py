"""Turns stored files into text, and decides which text may be used.

A document becomes ``ready`` only when its text was read with enough confidence.
Everything else waits for a person (SRC-9).
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, AuditCategory
from nx_engine.contracts.sources import (
    TOPIC_DOCUMENT_CHANGED,
    ChangeKind,
    DocumentChange,
    DocumentState,
)
from nx_engine.modules.sources.corrections import apply_again, changes_between
from nx_engine.modules.sources.models import (
    DecisionRow,
    DocumentRow,
    ReadingRow,
    SourceRow,
    VersionRow,
)
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    Parser,
    ParserMissingError,
    ParseStoppedError,
    ReadSettings,
)
from nx_engine.modules.sources.ports import ARTIFACT_TEXT, USE_READING, USE_VERSION, Ports
from nx_engine.modules.sources.reading import Reading, from_json, to_json
from nx_engine.modules.sources.states import confidence_limit, doubt_about, settle
from nx_engine.modules.sources.sync import Progress, corrections_of, keep_file, next_version

NO_PARSER = "parser_missing"
NO_TEXT = "no_text"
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
        self._progress = progress or (lambda _: None)
        self._should_stop = should_stop or (lambda: False)
        self._changes: list[DocumentChange] = []
        self.counts: Counter[str] = Counter()

    def run(self, project_id: str, source_id: str | None = None) -> None:
        """Reads every document that is stored and not read yet."""
        found = (
            select(DocumentRow.id)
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
            waiting = list(session.scalars(found))
        for done, document_id in enumerate(waiting):
            self._progress(Progress(done, len(waiting)))
            if self._should_stop():
                break
            self.read(document_id)
        else:
            self._progress(Progress(len(waiting), len(waiting)))
        self._finish(project_id, source_id)

    def read(self, document_id: str) -> None:
        """Reads one document. Uses the stored reading of the same content if there is one."""
        with self._ports.read_session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None or row.state != DocumentState.STORED:
                return  # Somebody decided about it since the list was made.
            source = session.get_one(SourceRow, row.source_id)
            digest, media_type, version = row.digest, row.media_type, row.version
            name = row.name
            again = row.read_again or {}
            settings = settings_of(source, again)
        if digest is None:
            return
        try:
            result = self._read_content(
                document_id, digest, media_type, settings, name, is_new_try=bool(again.get("try"))
            )
        except ParseStoppedError:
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
        changes = changes_between(self._load(raw_digest), self._load(text_digest))
        corrected = apply_again(self._load(read_digest), changes)
        return (
            self._ports.artifacts.put(BytesIO(to_json(corrected)), ARTIFACT_TEXT)
            if corrected
            else None
        )

    def _load(self, digest: str) -> Reading:
        with self._ports.artifacts.open(digest) as file:
            return from_json(file.read())

    def _read_content(
        self,
        document_id: str,
        digest: str,
        media_type: str,
        settings: ReadSettings,
        name: str,
        *,
        is_new_try: bool,
    ) -> ReadingRow:
        key = settings.key(self._parser.name(media_type))
        with self._ports.read_session() as session:
            earlier = session.get(ReadingRow, (digest, key))
        # A person who asks again wants another try, for example with more time.
        if earlier is not None and not (is_new_try and earlier.problem):
            return earlier
        row = ReadingRow(
            digest=digest,
            settings_key=key,
            parser=self._parser.name(media_type),
            made_at=self._ports.now(),
        )
        files: list[str] = []
        started = time.monotonic()
        try:
            with self._ports.artifacts.open(digest) as file:
                reading = self._parser.parse(file, media_type, digest, settings, self._should_stop)
        except ParserMissingError as error:
            row.problem = {
                "code": NO_PARSER,
                "message": error.message,
                "next_step": error.next_step,
            }
            row.seconds = 0.0
            return row  # Not kept, because installing the add-on changes the answer.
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
            for stored in files:
                self._ports.artifacts.use(
                    stored, USE_READING, f"{digest}/{key}", label=f"Text of {name}"
                )
        return row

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


def settings_of(source: SourceRow, again: Mapping[str, Any] | None = None) -> ReadSettings:
    """As the source says, or as a person chose for one document."""
    chosen = {**(source.reading.get("settings") or {}), **((again or {}).get("settings") or {})}
    return ReadSettings(**{**chosen, "languages": tuple(chosen.get("languages", ("en",)))})
