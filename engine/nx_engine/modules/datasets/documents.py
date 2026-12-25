"""Whether the documents behind the rows are still as they were (SRC-5).

A row stays when its document is deleted, excluded or changed. It gets a flag, so that a person
can look at it. `sources` is asked each time, so the flag goes away by itself when the document
comes back.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import Citation, DatasetRow
from nx_engine.contracts.sources import Document, DocumentState
from nx_engine.modules.datasets.models import MemberRecord, PassageRow, RowPassage
from nx_engine.modules.datasets.sources_of import documents_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService


class PassageState(StrEnum):
    AVAILABLE = "available"
    DELETED = "deleted"
    """The document is gone at the source. Its stored text can still be opened."""
    EXCLUDED = "excluded"
    """A person or a rule took the document out. It may no longer be used for training."""
    CHANGED = "changed"
    """The document has another version than the one this row was made from."""
    MISSING = "missing"
    """The passage cannot be opened any more. Only the copied names are left."""


# The worst comes first. A document that this workspace never had, such as one behind an
# imported row, is no reason for a flag.
FLAGS = (PassageState.DELETED, PassageState.EXCLUDED, PassageState.CHANGED)
_OUT = (DocumentState.EXCLUDED, DocumentState.HELD, DocumentState.SKIPPED)


def state_of(document: Document | None, version: str) -> tuple[PassageState, str]:
    """How a document stands to the version that a row was made from, and a sentence about it."""
    if document is None:
        return PassageState.MISSING, "This workspace does not have the document."
    if document.state is DocumentState.DELETED:
        return PassageState.DELETED, "This document was deleted at its source."
    if document.state in _OUT:
        return PassageState.EXCLUDED, document.state_reason or "This document was taken out."
    if str(document.version) != version:
        return PassageState.CHANGED, f"The document now has version {document.version}."
    return PassageState.AVAILABLE, ""


@dataclass(frozen=True, slots=True, kw_only=True)
class FlaggedDocument:
    document_id: str
    name: str
    # The version that the rows were made from.
    version: str
    state: PassageState
    note: str
    row_count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Flagged:
    """The documents of a version that are not as they were."""

    documents: tuple[FlaggedDocument, ...]
    # A row can cite several documents, so this can be less than the sum.
    row_count: int


class Documents:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    def flags(self, rows: Iterable[DatasetRow]) -> dict[str, PassageState]:
        """The flag of each row, by its ID. Rows without a flag are left out."""
        cited: dict[str, tuple[Citation, ...]] = {r.row_id: r.citations for r in rows}
        known = documents_of(
            self._datasets.sources, (c.document_id for some in cited.values() for c in some)
        )
        found = {}
        for row_id, citations in cited.items():
            states = {state_of(known.get(c.document_id), c.document_version)[0] for c in citations}
            flag = next((flag for flag in FLAGS if flag in states), None)
            if flag is not None:
                found[row_id] = flag
        return found

    def _bad(
        self, session: Session, version_key: int
    ) -> dict[tuple[str, str], tuple[PassageState, str]]:
        """The documents of a version that have a flag, each with its version."""
        pairs = session.execute(
            select(PassageRow.document_id, PassageRow.document_version)
            .distinct()
            .where(PassageRow.key.in_(self._cited(version_key)))
        ).all()
        known = documents_of(self._datasets.sources, (p.document_id for p in pairs))
        found = {}
        for document_id, version in pairs:
            state, note = state_of(known.get(document_id), version)
            if state in FLAGS:
                found[document_id, version] = state, note
        return found

    @staticmethod
    def _cited(version_key: int):  # type: ignore[no-untyped-def]
        m = MemberRecord
        return (
            select(RowPassage.passage_key)
            .join(m, m.rev == RowPassage.rev)
            .where(m.version_key == version_key)
        )

    def passages(self, session: Session, version_key: int) -> list[int]:
        """The keys of all passages that come from a document with a flag."""
        bad = self._bad(session, version_key)
        if not bad:
            return []
        return [
            key
            for key, document_id, version in session.execute(
                select(PassageRow.key, PassageRow.document_id, PassageRow.document_version).where(
                    PassageRow.key.in_(self._cited(version_key))
                )
            )
            if (document_id, version) in bad
        ]

    def of_version(self, version_id: str) -> Flagged:
        """Every document with a flag, and how many rows it has. Rows that are left out do not count."""
        m, p = MemberRecord, PassageRow
        with self._datasets.reading() as session:
            key = self._datasets.find(session, version_id)[0].key
            bad = self._bad(session, key)
            if not bad:
                return Flagged(documents=(), row_count=0)
            ids = sorted({document_id for document_id, _ in bad})
            rows: set[int] = set()
            counts: dict[tuple[str, str], int] = {}
            names: dict[tuple[str, str], str] = {}
            for start in range(0, len(ids), 500):
                for document_id, version, name, rev in session.execute(
                    select(p.document_id, p.document_version, func.min(p.document_name), m.rev)
                    .join(RowPassage, RowPassage.passage_key == p.key)
                    .join(m, m.rev == RowPassage.rev)
                    .where(
                        m.version_key == key,
                        m.left_out.is_(None),
                        p.document_id.in_(ids[start : start + 500]),
                    )
                    .group_by(p.document_id, p.document_version, m.rev)
                ):
                    here = (document_id, version)
                    if here in bad:
                        rows.add(rev)
                        counts[here] = counts.get(here, 0) + 1
                        names[here] = name
        return Flagged(
            documents=tuple(
                FlaggedDocument(
                    document_id=here[0],
                    name=names[here],
                    version=here[1],
                    state=bad[here][0],
                    note=bad[here][1],
                    row_count=count,
                )
                for here, count in sorted(counts.items(), key=lambda it: (-it[1], names[it[0]]))
            ),
            row_count=len(rows),
        )
