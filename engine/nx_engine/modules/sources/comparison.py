"""Reads the same documents with two readers and counts what each of them finds (SRC-11).

Nothing changes for the documents. Both texts are kept as readings of the file, so a reader that
is chosen afterwards does not have to read these files again.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from itertools import pairwise
from typing import Any

from sqlalchemy import select

from nx_engine.contracts.security import Actor
from nx_engine.contracts.sources import DocumentState, PassageKind, SourcesError
from nx_engine.core.ids import new_id
from nx_engine.modules.sources.extraction import Extractor, settings_of
from nx_engine.modules.sources.models import (
    ComparisonRow,
    DocumentRow,
    ReadingRow,
    SourceRow,
)
from nx_engine.modules.sources.parsers import ParseStoppedError, ReaderAwayError
from nx_engine.modules.sources.ports import JOB_COMPARE, Ports
from nx_engine.modules.sources.reader_server import ReaderServer
from nx_engine.modules.sources.readers import READERS, ReaderChoiceError, ReaderKind, group_of
from nx_engine.modules.sources.reading import Reading, from_json
from nx_engine.modules.sources.sync import Progress

MOST = 10
"""Documents in one comparison, because a person looks at each of them (proposed)."""
KEPT = 20
"""Comparisons that a project keeps (proposed)."""
_HEADINGS = {PassageKind.TITLE, PassageKind.HEADING}
_WORD = re.compile(r"\w+")


class ComparisonNotFoundError(SourcesError):
    code = "sources.comparison_not_found"
    status = 404


class ComparisonState(StrEnum):
    WAITING = "waiting"
    DONE = "done"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Side:
    """What one reader made of one document."""

    parser: str
    seconds: float
    problem: str | None = None
    settings_key: str | None = None
    """With the digest of the file it names the reading, which holds the text."""
    confidence: float | None = None
    pages: int = 0
    words: int = 0
    headings: int = 0
    tables: int = 0
    cells: int = 0
    fields: int = 0
    has_places: bool = False


@dataclass(frozen=True, slots=True)
class Compared:
    id: str
    name: str
    version: int
    digest: str
    media_type: str
    sides: Mapping[str, Side]
    same_words: float | None
    """The share of the words that both readers found, whatever their order."""

    @classmethod
    def of(cls, raw: Mapping[str, Any]) -> Compared:
        sides = {kind: Side(**side) for kind, side in raw["sides"].items()}
        return cls(**{**raw, "sides": sides})


class Comparisons:
    def __init__(self, ports: Ports, server: ReaderServer) -> None:
        self._ports = ports
        self._server = server

    def start(
        self,
        project_id: str,
        document_ids: Sequence[str],
        readers: Sequence[str],
        *,
        actor: Actor | None = None,
    ) -> ComparisonRow:
        kinds = self._checked(readers)
        wanted = list(dict.fromkeys(document_ids))
        if not 1 <= len(wanted) <= MOST:
            raise ReaderChoiceError(
                f"Choose 1 to {MOST} documents.", "A comparison is for looking at each of them."
            )
        comparison_id = new_id()
        with self._ports.session() as session:
            found = session.scalars(
                select(DocumentRow).where(
                    DocumentRow.project_id == project_id, DocumentRow.id.in_(wanted)
                )
            )
            by_id = {row.id: row for row in found}
            documents = [_document(by_id.get(document_id)) for document_id in wanted]
            row = ComparisonRow(
                id=comparison_id,
                project_id=project_id,
                readers=kinds,
                documents=documents,
                state=ComparisonState.WAITING,
                made_by=(actor or self._ports.security.identity.current()).name,
                made_at=self._ports.now(),
            )
            session.add(row)
            session.flush()
            for old in session.scalars(
                select(ComparisonRow)
                .where(ComparisonRow.project_id == project_id)
                .order_by(ComparisonRow.id.desc())
                .offset(KEPT)
            ):
                session.delete(old)
            self._ports.security.audit.record(
                "sources.readers_compared",
                "project",
                project_id,
                {"first": kinds[0], "second": kinds[1], "document_count": len(documents)},
                project_id=project_id,
                actor=actor,
                session=session,
            )
        job_id = self._ports.jobs.submit(
            JOB_COMPARE,
            {"project_id": project_id, "comparison_id": comparison_id},
            project_id,
            title="Compare two readers",
            screen_path=f"/sources/comparisons/{comparison_id}",
        )
        with self._ports.session() as session:
            row = session.get_one(ComparisonRow, comparison_id)
            row.job_id = job_id
        return row

    def run(self, payload: Mapping[str, Any], extractor: Extractor) -> None:
        """The work of the job ``sources.compare``. It goes on where it was stopped."""
        comparison_id = str(payload["comparison_id"])
        row = self.get(comparison_id)
        steps = [(n, kind) for n in range(len(row.documents)) for kind in row.readers]
        for done, (number, kind) in enumerate(steps):
            extractor.report(Progress(done, len(steps)))
            about = Compared.of(row.documents[number])
            if kind in about.sides:
                continue
            try:
                side = self._read(about, kind, extractor)
            except ParseStoppedError:
                self._save(comparison_id, None, ComparisonState.STOPPED)
                return
            about = Compared.of({**asdict(about), "sides": {**_raw(about), kind: asdict(side)}})
            row = self._save(comparison_id, self._with_share(about), ComparisonState.WAITING)
        extractor.report(Progress(len(steps), len(steps)))
        self._save(comparison_id, None, ComparisonState.DONE)

    def get(self, comparison_id: str) -> ComparisonRow:
        with self._ports.read_session() as session:
            row = session.get(ComparisonRow, comparison_id)
        if row is None:
            raise ComparisonNotFoundError(
                "This comparison does not exist.", "Start a new one on the page of a source."
            )
        return row

    def of_project(self, project_id: str) -> list[ComparisonRow]:
        """The newest first."""
        with self._ports.read_session() as session:
            return list(
                session.scalars(
                    select(ComparisonRow)
                    .where(ComparisonRow.project_id == project_id)
                    .order_by(ComparisonRow.id.desc())
                )
            )

    def texts(self, comparison_id: str, document_id: str) -> dict[str, Reading]:
        """What each reader found. A reader that found nothing is left out."""
        row = self.get(comparison_id)
        raw = next((one for one in row.documents if one["id"] == document_id), None)
        if raw is None:
            raise ComparisonNotFoundError(
                "This document is not part of the comparison.", "Load the page again."
            )
        about = Compared.of(raw)
        texts = {kind: self._text(about, side) for kind, side in about.sides.items()}
        return {kind: text for kind, text in texts.items() if text is not None}

    # Inside

    def _checked(self, readers: Sequence[str]) -> list[str]:
        for reader in readers:
            self._server.check_reader(reader)
        if len(set(readers)) != 2:
            raise ReaderChoiceError("A comparison needs two different readers.", "Choose two.")
        return [str(kind) for kind in readers]

    def _read(self, about: Compared, kind: str, extractor: Extractor) -> Side:
        group, reader = group_of(about.media_type), READERS[ReaderKind(kind)]
        if group is not None and group not in reader.reads:
            return Side(reader.label, 0.0, problem="This reader does not read this type of file.")
        with self._ports.read_session() as session:
            document = session.get(DocumentRow, about.id)
            if document is None or document.digest is None:
                return Side(reader.label, 0.0, problem="The document is not in the app any more.")
            source = session.get_one(SourceRow, document.source_id)
            settings = settings_of(
                source, about.media_type, {"settings": {"reader": kind, "force_ocr": False}}
            )
        try:
            made = extractor.read_content(
                document.project_id,
                about.id,
                about.digest,
                about.media_type,
                settings,
                about.name,
            )
        except ReaderAwayError as error:
            return Side(reader.label, 0.0, problem=error.detail)
        problem = str(made.problem["message"]) if made.problem else None
        if made.text_digest is None:
            return Side(made.parser or reader.label, made.seconds, problem=problem)
        text = extractor.load(made.text_digest)
        tables = [passage.table for passage in text.passages if passage.table is not None]
        return Side(
            made.parser,
            made.seconds,
            problem,
            made.settings_key,
            made.confidence,
            pages=len(text.pages),
            words=len(_WORD.findall(text.text)),
            headings=sum(passage.kind in _HEADINGS for passage in text.passages),
            tables=len(tables),
            cells=sum(len(table.cells) for table in tables),
            fields=sum(passage.form_field is not None for passage in text.passages),
            has_places=any(p.box for passage in text.passages for p in passage.positions),
        )

    def _with_share(self, about: Compared) -> dict[str, Any]:
        raw = asdict(about)
        texts = [self._text(about, side) for side in about.sides.values()]
        for first, second in pairwise(texts):
            if first is not None and second is not None:
                raw["same_words"] = same_words(first.text, second.text)
        return raw

    def _text(self, about: Compared, side: Side) -> Reading | None:
        if side.settings_key is None:
            return None
        with self._ports.read_session() as session:
            reading = session.get(ReadingRow, (about.digest, side.settings_key))
        if reading is None or reading.text_digest is None:
            return None  # The document was deleted, and its texts with it.
        with self._ports.artifacts.open(reading.text_digest) as file:
            return from_json(file.read())

    def _save(
        self, comparison_id: str, document: dict[str, Any] | None, state: ComparisonState
    ) -> ComparisonRow:
        with self._ports.session() as session:
            row = session.get(ComparisonRow, comparison_id)
            if row is None:
                raise ComparisonNotFoundError("This comparison was deleted.", "Start a new one.")
            if document is not None:
                row.documents = [
                    document if old["id"] == document["id"] else old for old in row.documents
                ]
            row.state = state
        return row


def same_words(first: str, second: str) -> float | None:
    """How many of the words are in both texts, of those in the longer one."""
    one, other = (Counter(_WORD.findall(text.casefold())) for text in (first, second))
    longest = max(one.total(), other.total())
    return (one & other).total() / longest if longest else None


def _document(row: DocumentRow | None) -> dict[str, Any]:
    usable = {DocumentState.STORED, DocumentState.READY, DocumentState.NEEDS_REVIEW}
    if row is None or row.digest is None or row.is_archive or row.state not in usable:
        raise ReaderChoiceError(
            "One of the documents has no content in the app, or is not in use."
            if row is None
            else f"{row.name} has no content in the app, or is not in use.",
            "Choose other documents.",
        )
    return asdict(Compared(row.id, row.name, row.version, row.digest, row.media_type, {}, None))


def _raw(about: Compared) -> dict[str, Any]:
    return {kind: asdict(side) for kind, side in about.sides.items()}


__all__ = ["Comparisons"]
