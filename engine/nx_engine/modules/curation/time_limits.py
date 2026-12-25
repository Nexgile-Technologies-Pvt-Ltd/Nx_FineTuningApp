"""What `curation` deletes when the time of a document is over (ADM-10).

`security` knows the time limits and the legal holds, and writes the certificate. First `sources` deletes the
document itself. Then everything goes that was made from it here: its passages in every set of chunks, what was
read and measured, and what people decided about it. Only then nobody can find its text any more.

This is not the same as "delete the original after redaction" (CUR-5). There, the redacted passages stay on
purpose.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, DataKind, Security, StoredItem
from nx_engine.contracts.sources import DocumentFilter, Sources, iter_documents
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError

from .duplicates import Duplicates
from .map_look import MapLook
from .models import (
    Base,
    ChunkRow,
    CutRow,
    DuplicatePairRow,
    PairCheckRow,
    TemplatePartRow,
    TemplateUseRow,
    VersionDecisionRow,
    VersionLinkRow,
)
from .project import active_jobs


class StillWorkingError(ConflictError):
    """A run may have read the text before, and write passages of it again."""

    code = "curation.still_working"

    def __init__(self) -> None:
        super().__init__(
            "Curation still works on this project, so its passages were not deleted.",
            next_step="Nothing to do. The app tries it again tomorrow.",
        )


class DocumentKeeper:
    """The time begins when the app saw a document for the last time where it comes from, as in `sources`."""

    module = "curation"
    kinds: Sequence[DataKind] = (DataKind.DOCUMENT,)

    def __init__(self, duplicates: Duplicates, concepts: MapLook) -> None:
        self._duplicates = duplicates
        self._concepts = concepts

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        with db.read_session() as session:
            ours = _documents(session, project_id)
        if not ours:
            return
        wanted = DocumentFilter(project_id=project_id, states=())
        for document in iter_documents(registry.get(Sources), wanted):
            if document.id not in ours or document.last_seen_at >= moment:
                continue
            if active_jobs(project_id):
                return  # The next round takes these, see `StillWorkingError`.
            yield StoredItem(
                kind=kind,
                id=document.id,
                name=document.name,
                project_id=project_id,
                since=document.last_seen_at,
            )

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        """`security` deletes the text in `sources` first, so no later run can read it."""
        if item.project_id and active_jobs(item.project_id):
            raise StillWorkingError
        with db.session() as session:
            its_chunks = sa.select(ChunkRow.id).where(_is_passage_of(item.id))
            session.execute(sa.delete(PairCheckRow).where(PairCheckRow.chunk_id.in_(its_chunks)))
            passages = session.execute(sa.delete(ChunkRow).where(_is_passage_of(item.id)))
            count = passages.rowcount  # type: ignore[attr-defined]
            if item.project_id:
                count += self._concepts.forget(session, item.project_id, item.id)
            _forget_templates(session, item.id)
            if item.project_id:
                self._duplicates.forget(session, item.project_id, item.id)
            others = sa.select(VersionDecisionRow).where(VersionDecisionRow.successor_id == item.id)
            for row in session.scalars(others):
                # The decision about the older version holds. Only the words of this document go.
                row.evidence = {**row.evidence, "successor": None}
            session.flush()
            for table, which in _rows_of(item.id):
                count += session.execute(sa.delete(table).where(which)).rowcount  # type: ignore[attr-defined]
            if count:
                registry.get(Security).audit.record(
                    "curation.document_data_deleted",
                    "document",
                    item.id,
                    {"row_count": count},
                    project_id=item.project_id,
                    actor=THE_APP,
                    session=session,
                )

    def left_of(self, item: StoredItem) -> Sequence[str]:
        with db.read_session() as session:
            passages = session.scalar(_count(ChunkRow.__table__, _is_passage_of(item.id))) or 0
            rows = sum(session.scalar(_count(*each)) or 0 for each in _rows_of(item.id))
        left = []
        if passages:
            left.append(f"{passages:,} {'passage' if passages == 1 else 'passages'} in Curation.")
        if rows:
            left.append(f"{rows:,} {'note' if rows == 1 else 'notes'} about it in Curation.")
        return left


def _is_passage_of(document_id: str) -> sa.ColumnElement[bool]:
    return ChunkRow.cut_id.in_(sa.select(CutRow.id).where(CutRow.document_id == document_id))


def _rows_of(document_id: str) -> Iterator[tuple[Any, sa.ColumnElement[bool]]]:
    """Every table with a column for the document counts, a new one from its first day."""
    for table in Base.metadata.sorted_tables:
        if "document_id" in table.c:
            yield table, table.c.document_id == document_id
    for pair in (DuplicatePairRow, VersionLinkRow):
        yield pair.__table__, sa.or_(pair.one_id == document_id, pair.two_id == document_id)


def _count(table: Any, which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    return sa.select(sa.func.count()).select_from(table).where(which)


def _documents(session: Session, project_id: str) -> set[str]:
    """The documents of which something is here."""
    return {
        document_id
        for table in Base.metadata.sorted_tables
        if "document_id" in table.c
        for document_id in session.scalars(
            sa.select(table.c.document_id).where(table.c.project_id == project_id).distinct()
        )
    }


def _forget_templates(session: Session, document_id: str) -> None:
    """A repeated paragraph goes with the last document that has it."""
    uses = sa.select(TemplateUseRow.template_id)
    mine = uses.where(TemplateUseRow.document_id == document_id)
    others = uses.where(TemplateUseRow.document_id != document_id)
    part = TemplatePartRow
    session.execute(sa.delete(part).where(part.id.in_(mine), part.id.not_in(others)))
