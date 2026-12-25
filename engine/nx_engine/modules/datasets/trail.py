"""The trail of a row: from the row to its passage, its document and its folder (DAT-10)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from itertools import batched
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from nx_engine.contracts.curation import ChunkNotFoundError
from nx_engine.contracts.datasets import CheckResult, DatasetRow, ReviewState, RowOrigin
from nx_engine.contracts.sources import DocumentFilter, DocumentState
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.models import ImportRecord, RowRecord
from nx_engine.modules.datasets.review import ReviewDetails, original_rev, scope_of
from nx_engine.modules.datasets.support import SupportDetails

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService, LeftOutReason


class PassageState(StrEnum):
    AVAILABLE = "available"
    DELETED = "deleted"
    """The document is gone at the source. Its stored text can still be opened."""
    CHANGED = "changed"
    """The document has a newer version than the one this row was made from."""
    MISSING = "missing"
    """The passage cannot be opened any more. Only the copied names are left."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TrailStep:
    """One passage of a row: chunk, document and folder."""

    chunk_id: str
    chunk_digest: str
    chunk_text: str | None
    document_id: str
    document_name: str
    document_version: str
    document_digest: str
    folder: str
    page: int | None
    heading: str | None
    state: PassageState
    note: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RowDetails:
    row: DatasetRow
    left_out: LeftOutReason | None
    # The row before its last edit.
    original: DatasetRow | None
    # Who wrote it, in words: "Written by Kim on 2026-12-25".
    written: str
    steps: tuple[TrailStep, ...]
    # What the check found. None as long as nothing was checked.
    support: SupportDetails | None = None
    # What a reviewer decided about it.
    review: ReviewDetails | None = None


class Trails:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    def details(self, version_id: str, row_id: str) -> RowDetails:
        """One row with its trail: row, chunk, document, folder."""
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            found = self._datasets.member(session, version.key, row_id)
            row = store.load(session, [found])[0]
            review, before = None, found.previous_rev
            if found.review_key is not None:
                review = self._datasets.reviews.details(
                    session, found.review_key, scope_of(dataset)
                )
                # An edit of the category after the review does not hide what the reviewer saw.
                before = original_rev(session, found.review_key) or before
            original = None
            if before is not None:
                original = self._stored_row(session, before, row)
            file = None
            if found.import_key is not None:
                file = session.get_one(ImportRecord, found.import_key).file_name
            support = None
            if found.support_key is not None:
                support = self._datasets.support.details(session, found.support_key, row)
        return RowDetails(
            row=row,
            left_out=found.left_out,
            original=original,
            written=self._written(row, file),
            steps=self._steps(row),
            support=support,
            review=review,
        )

    @staticmethod
    def _stored_row(session: Session, rev: int, like: DatasetRow) -> DatasetRow | None:
        """A text that no version may hold any more, shown with the place of `like`."""
        stored = session.get(RowRecord, rev)
        if stored is None:
            return None
        columns = store.member_query().selected_columns.keys()
        values = {
            "position": like.position,
            "split": like.split.value,
            "check": CheckResult.NOT_CHECKED.value,
            "support_key": None,
            "review": ReviewState.UNREVIEWED.value,
            "review_key": None,
            "left_out": None,
        }
        record = _Values({c: values[c] if c in values else getattr(stored, c) for c in columns})
        return store.load(session, [record])[0]  # type: ignore[list-item]

    @staticmethod
    def _written(row: DatasetRow, file: str | None) -> str:
        day = "" if row.written_at is None else f" on {row.written_at.date().isoformat()}"
        if row.origin is RowOrigin.PERSON:
            return f"Written by {row.written_by}{day}"
        if row.origin is RowOrigin.TEACHER and row.teacher is not None:
            first = f"Written by the model {row.teacher.model_id}"
        elif file is None:
            first = "Imported from a file"
        else:
            first = f"Imported from “{file}”"
        if file is not None and row.origin is RowOrigin.TEACHER:
            first += f", and imported from “{file}”"
        elif row.origin is RowOrigin.IMPORT and row.teacher is not None:
            first += f", written by the model {row.teacher.model_id}"
        return first if row.written_by is None else f"{first}, edited by {row.written_by}{day}"

    def _steps(self, row: DatasetRow) -> tuple[TrailStep, ...]:
        if not row.citations:
            return ()
        ids = tuple(dict.fromkeys(c.document_id for c in row.citations))
        documents = {
            d.id: d
            for part in batched(ids, 50)
            for d in self._datasets.sources.list_documents(
                DocumentFilter(document_ids=part, states=())
            ).items
        }
        steps = []
        for citation in row.citations:
            try:
                text: str | None = self._datasets.curation.get_chunk(citation.chunk_id).text
            except ChunkNotFoundError:
                text = None
            document = documents.get(citation.document_id)
            if document is None or document.state is DocumentState.DELETED:
                state = PassageState.DELETED if text is not None else PassageState.MISSING
                note = (
                    "This document was deleted. Its name, version and digest were copied "
                    "when the row was made."
                )
            elif text is None:
                state = PassageState.MISSING
                note = "The passage is not stored on this computer any more."
            elif str(document.version) != citation.document_version:
                state = PassageState.CHANGED
                note = f"The document now has version {document.version}."
            else:
                state = PassageState.AVAILABLE
                note = ""
            steps.append(TrailStep(**asdict(citation), chunk_text=text, state=state, note=note))
        return tuple(steps)


class _Values:
    """Looks like a result row of `store.member_query`."""

    def __init__(self, values: dict[str, Any]) -> None:
        self.__dict__.update(values)
