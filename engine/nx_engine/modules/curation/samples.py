"""The sample check: how much do the rules miss on documents of this customer?

A person marks every value in a few parts of real documents, without seeing what the
rules found. Then the finds are compared with the marks.
"""

from __future__ import annotations

import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import sqlalchemy as sa

from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentText,
    Sources,
    SourcesError,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from .models import MeasurementRow, SampleRow
from .privacy.languages import languages_of
from .privacy.measure import FalseHit, Mark, Miss, RecallReport, SampleDocument, measure
from .privacy.structure import hints_for
from .screening import Screening

#: Characters to mark in one go: about one page and a half (proposed).
PART_LENGTH = 3000
MAX_SAMPLES = 500
MAX_MARKS = 2000


@dataclass(frozen=True, slots=True)
class SampleView:
    """A sample with the text that the person marks."""

    row: SampleRow
    document: Document
    #: The original text from `row.start` to `row.end`.
    text: str


class Samples:
    def __init__(self, screening: Screening, choose: random.Random | None = None) -> None:
        self._screening = screening
        self._random = choose or random.Random()

    # ---- Choose and mark ---------------------------------------------------------------

    def draw(self, project_id: str, count: int) -> list[SampleRow]:
        """Choose parts of documents by chance, from documents that have no sample yet."""
        with db.read_session() as session:
            taken = set(
                session.scalars(
                    sa.select(SampleRow.document_id).where(SampleRow.project_id == project_id)
                )
            )
        if len(taken) + count > MAX_SAMPLES:
            raise InvalidError(
                f"A project can have {MAX_SAMPLES} samples, and {len(taken)} are there already.",
                next_step="Choose fewer, or remove some first.",
                code="curation.too_many_samples",
            )
        ready = [
            document
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
            if document.id not in taken
        ]
        self._random.shuffle(ready)
        rows: list[SampleRow] = []
        for document in ready:
            if len(rows) == count:
                break
            try:
                rows.append(self._sample(project_id, document))
            except SourcesError:
                continue  # withdrawn a moment ago
        if not rows:
            raise ConflictError(
                "There is no document left to choose from.",
                next_step="Add documents in Sources, or mark the samples that you have.",
                code="curation.no_documents_left",
            )
        with db.session() as session:
            session.add_all(rows)
            registry.get(Security).audit.record(
                "curation.samples_added",
                "project",
                project_id,
                {"sample_count": len(rows)},
                project_id=project_id,
                session=session,
            )
        return rows

    def _sample(self, project_id: str, document: Document) -> SampleRow:
        text = registry.get(Sources).get_text(document.id, version=document.version)
        start, end = _choose_part(text, self._random)
        languages = languages_of(text.text[start:end], text.languages)
        now = utc_now()
        return SampleRow(
            id=new_id(),
            project_id=project_id,
            document_id=document.id,
            document_version=document.version,
            start=start,
            end=end,
            language=languages[0],
            marks=[],
            finished_at=None,
            created_at=now,
            updated_at=now,
        )

    def list(self, project_id: str, page: PageRequest) -> Page[SampleRow]:
        query = sa.select(SampleRow).where(SampleRow.project_id == project_id)
        with db.read_session() as session:
            return db.paginate(session, query, page, key=SampleRow.id)

    def view(self, sample_id: str) -> SampleView:
        row = self._get(sample_id)
        sources = registry.get(Sources)
        text = sources.get_text(row.document_id, version=row.document_version)
        document = sources.get_document(row.document_id, version=row.document_version)
        registry.get(Security).audit.record_read(
            "document", row.document_id, {"reason": "privacy_sample"}, project_id=row.project_id
        )
        return SampleView(row, document, text.text[row.start : row.end])

    def save_marks(self, sample_id: str, marks: Sequence[Mark], *, finished: bool) -> SampleRow:
        """Replace all marks. Positions count from the start of the part."""
        row = self._get(sample_id)
        length = row.end - row.start
        ordered = sorted(marks, key=lambda mark: (mark.start, mark.end))
        types = self._screening.rules(row.project_id).rules.types()
        if len(ordered) > MAX_MARKS:
            raise InvalidError(
                f"A sample can have {MAX_MARKS:,} marks.",
                next_step="Choose a sample with less personal data.",
                code="curation.too_many_marks",
            )
        end = 0
        for mark in ordered:
            if not end <= mark.start < mark.end <= length:
                raise InvalidError(
                    "Two marks overlap, or a mark lies outside the text.",
                    next_step="Remove one of the marks.",
                    code="curation.mark_not_valid",
                )
            if mark.type not in types:
                raise InvalidError(
                    f"There is no type “{mark.type}”.",
                    next_step="Choose one of the listed types.",
                    code="curation.mark_not_valid",
                )
            end = mark.end
        with db.session() as session:
            stored = session.get_one(SampleRow, sample_id)
            stored.marks = [
                [row.start + mark.start, row.start + mark.end, mark.type] for mark in ordered
            ]
            stored.updated_at = utc_now()
            stored.finished_at = stored.updated_at if finished else None
            registry.get(Security).audit.record(
                "curation.sample_marked",
                "privacy_sample",
                sample_id,
                {
                    "document_id": row.document_id,
                    "mark_count": len(ordered),
                    "finished": finished,
                },
                project_id=row.project_id,
                session=session,
            )
        return stored

    def remove(self, sample_id: str) -> None:
        row = self._get(sample_id)
        with db.session() as session:
            session.execute(sa.delete(SampleRow).where(SampleRow.id == sample_id))
            registry.get(Security).audit.record(
                "curation.sample_removed",
                "privacy_sample",
                sample_id,
                {"document_id": row.document_id},
                project_id=row.project_id,
                session=session,
            )

    @staticmethod
    def _get(sample_id: str) -> SampleRow:
        with db.read_session() as session:
            row = session.get(SampleRow, sample_id)
        if row is None:
            raise NotFoundError(
                "This sample does not exist any more.",
                next_step="Load the list of samples again.",
                code="curation.sample_not_found",
            )
        return row

    # ---- Measure -----------------------------------------------------------------------

    def measure(self, project_id: str) -> MeasurementRow:
        """Compare the rules of today with every finished sample, and save the result."""
        with db.read_session() as session:
            rows = list(
                session.scalars(
                    sa.select(SampleRow)
                    .where(SampleRow.project_id == project_id, SampleRow.finished_at.is_not(None))
                    .order_by(SampleRow.id)
                )
            )
        if not rows:
            raise ConflictError(
                "No sample is marked yet, so nothing can be measured.",
                next_step="Choose samples, mark every value in them, and finish them.",
                code="curation.no_marked_sample",
            )
        sample = [self._marked(row) for row in rows]
        detector = self._screening.detector(self._screening.rules(project_id).rules)
        report = measure(sample, detector)
        saved = MeasurementRow(
            id=new_id(),
            project_id=project_id,
            rules_version=report.rules_version,
            report=_as_dict(
                report, sum(len(row.marks) for row in rows), {row.id: row.start for row in rows}
            ),
            created_at=utc_now(),
        )
        with db.session() as session:
            session.add(saved)
            registry.get(Security).audit.record(
                "curation.recall_measured",
                "project",
                project_id,
                {
                    "rules_version": report.rules_version,
                    "sample_count": len(sample),
                    "mark_count": saved.report["marks"],
                    "miss_count": len(report.misses),
                },
                project_id=project_id,
                session=session,
            )
        return saved

    @staticmethod
    def _marked(row: SampleRow) -> SampleDocument:
        text = registry.get(Sources).get_text(row.document_id, version=row.document_version)
        return SampleDocument(
            id=row.id,
            text=text.text,
            marks=tuple(Mark(start, end, type) for start, end, type in row.marks),
            language=row.language,
            hints=hints_for(text),
            part=(row.start, row.end),
        )

    @staticmethod
    def latest(project_id: str) -> MeasurementRow | None:
        with db.read_session() as session:
            return session.scalar(
                sa.select(MeasurementRow)
                .where(MeasurementRow.project_id == project_id)
                .order_by(MeasurementRow.id.desc())
                .limit(1)
            )


def _choose_part(text: DocumentText, choose: random.Random) -> tuple[int, int]:
    """Whole passages from a random place, together about `PART_LENGTH` characters."""
    if len(text.text) <= PART_LENGTH * 1.2:
        return 0, len(text.text)
    starts = [passage.start for passage in text.passages] or [0]
    begin = choose.randrange(len(text.text) - PART_LENGTH)
    start = max((place for place in starts if place <= begin), default=0)
    if begin - start > PART_LENGTH // 2:
        start = _next_space(text.text, begin)  # one very long passage
    ends = [p.end for p in text.passages if start < p.end <= start + PART_LENGTH]
    return start, max(ends, default=_next_space(text.text, start + PART_LENGTH))


def _next_space(text: str, position: int) -> int:
    """The next place between two words, so that no name is cut in two."""
    space = re.compile(r"\s|$").search(text, min(position, len(text)))
    return space.start() if space else len(text)


def _as_dict(report: RecallReport, marks: int, starts: Mapping[str, int]) -> dict[str, object]:
    """Positions in the part and numbers only. The values stay in the documents."""

    def place(item: Miss | FalseHit) -> tuple[int, int]:
        # A false hit can begin before the part.
        first = starts[item.document_id]
        return max(0, item.start - first), item.end - first

    return {
        "samples": report.documents,
        "marks": marks,
        "results": [
            {
                "type": row.type,
                "language": row.language,
                "marked": row.marked,
                "found": row.found,
                "found_as_other_type": row.found_as_other_type,
                "false_hits": row.false_hits,
                "samples": row.documents,
            }
            for row in report.results
        ],
        "misses": [
            [miss.document_id, *place(miss), miss.type, miss.partly_found] for miss in report.misses
        ],
        "false_hits": [
            [hit.document_id, *place(hit), hit.type, hit.rule] for hit in report.false_hits
        ],
    }
