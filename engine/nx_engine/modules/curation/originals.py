"""Delete originals for good when the user no longer wants to keep them (CUR-5).

`sources` keeps every original encrypted, apart from the redacted chunks. The user decides
for how long. After the delete, the chunks that were cut stay as they are. Nothing new can
be made from the document, because no text is left to make it from.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from typing import TYPE_CHECKING

import sqlalchemy as sa

from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import (
    MAX_LIMIT,
    Document,
    DocumentFilter,
    DocumentState,
    Sources,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError
from nx_engine.core.types import utc_now

from .models import DeletedOriginalRow
from .rows import insert
from .runs import Progress

if TYPE_CHECKING:
    from .chunks import Chunks
    from .screening import Screening

REASON = "The original was deleted after redaction, as the user decided."
_STORED = (
    DocumentState.READY,
    DocumentState.DELETED,  # Only at the source. The app still has it.
    DocumentState.STORED,
    DocumentState.NEEDS_REVIEW,
    DocumentState.HELD,
)
"""The states in which `sources` keeps a file. It can also have one of an excluded document, and only
its text tells."""


@dataclass(frozen=True, slots=True)
class OriginalsState:
    """What a person needs to know before originals are deleted."""

    kept: int
    #: Kept originals that nothing waits for: the chunks are up to date, or the file is gone at its
    #: source, so that nothing new is made from it.
    finished: int
    deleted: int


def deleted(project_id: str, document_ids: Iterable[str] | None = None) -> dict[str, Document]:
    """The documents whose chunks stay in use although the user deleted their original, as `sources`
    still lists them."""
    return _deleted(project_id, document_ids, DeletedOriginalRow.in_use)


def without_text(project_id: str, document_ids: Iterable[str] | None = None) -> set[str]:
    """Every document whose original the user deleted."""
    return set(_deleted(project_id, document_ids, sa.true()))


def _deleted(
    project_id: str, document_ids: Iterable[str] | None, only: sa.ColumnExpressionArgument[bool]
) -> dict[str, Document]:
    wanted = None if document_ids is None else tuple(dict.fromkeys(document_ids))
    row = DeletedOriginalRow
    query = sa.select(row.document_id).where(row.project_id == project_id, only)
    with db.read_session() as session:
        if wanted is None:
            known = list(session.scalars(query))
        else:
            known = [
                document_id
                for some in batched(wanted, 500)
                for document_id in session.scalars(query.where(row.document_id.in_(some)))
            ]
    sources = registry.get(Sources)
    return {
        document.id: replace(document, project_id=project_id)
        for some in batched(known, MAX_LIMIT)
        for document in iter_documents(
            sources, DocumentFilter(project_id=project_id, document_ids=some, states=())
        )
        # Deleting may have stopped between our note and the delete itself.
        if document.state not in _STORED
    }


def _kept(project_id: str, document_ids: Sequence[str] = ()) -> dict[str, DocumentState]:
    """The documents whose file `sources` still has."""
    wanted = DocumentFilter(project_id=project_id, document_ids=tuple(document_ids), states=_STORED)
    return {
        document.id: document.state for document in iter_documents(registry.get(Sources), wanted)
    }


class Originals:
    def __init__(self, chunks: Chunks, screening: Screening) -> None:
        self._chunks = chunks
        self._screening = screening

    def state(self, project_id: str) -> OriginalsState:
        kept = _kept(project_id)
        return OriginalsState(
            kept=len(kept),
            finished=len(self._finished(project_id, kept)),
            deleted=len(without_text(project_id)),
        )

    def delete_finished(self, project_id: str, progress: Progress) -> None:
        """Delete every original that nothing waits for."""
        finished = self._finished(project_id, _kept(project_id))
        progress.total = len(finished)
        for some in batched(finished, 100):
            # Rules, categories and documents can change while this runs.
            still = self._finished(project_id, _kept(project_id, some), some)
            progress.counts["changed"] += len(some) - len(still)
            for document_id in some:
                if document_id in still:
                    self._delete(project_id, document_id)
                    progress.counts["deleted"] += 1
                progress.step()

    def delete(self, project_id: str, document_id: str) -> None:
        """Delete one original, whatever the state of the document is."""
        if not self._has_original(document_id):
            raise ConflictError(
                "There is no original of this document any more.",
                next_step="Load the list again.",
                code="curation.no_original",
            )
        self._delete(project_id, document_id)

    def _has_original(self, document_id: str) -> bool:
        document = registry.get(Sources).get_document(document_id)
        if document.state is DocumentState.EXCLUDED:
            return self._screening.has_text(document)
        return document.state in _STORED

    def _finished(
        self,
        project_id: str,
        kept: Mapping[str, DocumentState],
        document_ids: Sequence[str] | None = None,
    ) -> list[str]:
        cut = self._chunks.up_to_date(project_id, document_ids)
        return [id for id, state in kept.items() if id in cut or state is DocumentState.DELETED]

    @staticmethod
    def _delete(project_id: str, document_id: str) -> None:
        # Chunks of a document that is gone at its source, or that somebody left out, are not in use,
        # and stay so.
        in_use = registry.get(Sources).get_document(document_id).state is DocumentState.READY
        with db.session() as session:
            session.execute(
                insert(session, DeletedOriginalRow)
                .values(
                    document_id=document_id,
                    project_id=project_id,
                    deleted_at=utc_now(),
                    in_use=in_use,
                )
                .on_conflict_do_nothing()
            )
            registry.get(Security).audit.record(
                "curation.original_deleted",
                "document",
                document_id,
                project_id=project_id,
                session=session,
            )
        # It deletes the file, the text and the pages, and writes its own entry in the log.
        registry.get(Sources).drop_original(document_id, reason=REASON)
