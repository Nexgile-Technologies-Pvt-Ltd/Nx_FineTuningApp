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
from nx_engine.modules.sources.models import DocumentRow, ReadingRow, SourceRow, VersionRow
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    Parser,
    ParserMissingError,
    ParseStoppedError,
    ReadSettings,
)
from nx_engine.modules.sources.ports import ARTIFACT_TEXT, USE_READING, Ports
from nx_engine.modules.sources.reading import to_json
from nx_engine.modules.sources.sync import Progress, keep_file, next_version

DEFAULT_CONFIDENCE_LIMIT = 0.8
"""(proposed)"""
NO_PARSER = "parser_missing"
LOW_CONFIDENCE = "low_confidence"
NO_CONFIDENCE = "no_confidence"
NO_TEXT = "no_text"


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

    def read(self, document_id: str, settings: ReadSettings | None = None) -> None:
        """Reads one document. Uses the stored reading of the same content if there is one."""
        with self._ports.read_session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None or row.state in _NOT_READ:
                return  # Deleted or excluded since the list was made.
            source = session.get_one(SourceRow, row.source_id)
            digest, media_type, version = row.digest, row.media_type, row.version
            name = row.name
            chosen = settings or settings_of(source)
        if digest is None:
            return
        try:
            result = self._read_content(document_id, digest, media_type, chosen, name)
        except ParseStoppedError:
            return
        with self._ports.session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None or row.state in _NOT_READ:
                return
            if row.version != version or row.digest != digest:
                return  # The file changed meanwhile, and its new version is read on its own.
            source = session.get_one(SourceRow, row.source_id)
            change = apply_reading(session, row, result, confidence_limit(source), self._ports)
            self.counts[row.state] += 1
        if change is not None:
            self._changes.append(change)

    def _read_content(
        self, document_id: str, digest: str, media_type: str, settings: ReadSettings, name: str
    ) -> ReadingRow:
        key = settings.key(self._parser.name(media_type))
        with self._ports.read_session() as session:
            earlier = session.get(ReadingRow, (digest, key))
        if earlier is not None:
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
    session: Session, row: DocumentRow, result: ReadingRow, limit: float, ports: Ports
) -> DocumentChange | None:
    """Gives a document its text and its state. Returns a change that others must know."""
    now = ports.now()
    version = session.get_one(VersionRow, (row.id, row.version))
    previous = None
    if version.ready_at is not None and version.text_digest != result.text_digest:
        # Pairs may already point at the old text, so that version stays as it is.
        previous = version.version
        version = new_text_version(session, row, version, ports)
    version.text_digest = result.text_digest
    version.page_count = row.page_count = result.page_count
    version.confidence = row.confidence = result.confidence
    version.corrected = row.corrected = False
    doubt = result.problem or _doubt(result.confidence, limit)
    row.state = DocumentState.NEEDS_REVIEW if doubt else DocumentState.READY
    row.state_code = str(doubt["code"]) if doubt else None
    row.state_reason = str(doubt["message"]) if doubt else None
    row.state_next_step = str(doubt["next_step"]) if doubt else None
    row.changed_at = now
    if doubt is None and version.ready_at is None:
        version.ready_at = now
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
    )
    session.add(version)
    keep_file(ports, version)
    return version


def _doubt(confidence: float | None, limit: float) -> Mapping[str, Any] | None:
    if confidence is None:
        return {
            "code": NO_CONFIDENCE,
            "message": "The parser did not say how sure it is about this text.",
            "next_step": "Compare the text with the page, then accept or correct it.",
        }
    if confidence < limit:
        return {
            "code": LOW_CONFIDENCE,
            "message": f"The text was read with a confidence of {confidence:.2f}. "
            f"The limit is {limit:.2f}.",
            "next_step": "Compare the text with the page, then accept or correct it.",
        }
    return None


def settings_of(source: SourceRow) -> ReadSettings:
    chosen = source.reading.get("settings") or {}
    return ReadSettings(**{**chosen, "languages": tuple(chosen.get("languages", ("en",)))})


def confidence_limit(source: SourceRow) -> float:
    return float(source.reading.get("confidence_limit", DEFAULT_CONFIDENCE_LIMIT))
