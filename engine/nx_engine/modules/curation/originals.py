"""Delete originals for good when the user no longer wants to keep them (CUR-5).

`sources` keeps every original encrypted, apart from the redacted chunks. The user decides
for how long. After the delete, the chunks that were cut stay as they are. Nothing new can
be made from the document, because no text is left to make it from.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import batched
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert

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
from .runs import Progress

if TYPE_CHECKING:
    from .chunks import Chunks

REASON = "The original was deleted after redaction, as the user decided."


@dataclass(frozen=True, slots=True)
class OriginalsState:
    """What a person needs to know before originals are deleted."""

    kept: int
    #: Kept originals whose chunks are up to date, so that nothing waits for them.
    finished: int
    deleted: int


def deleted(project_id: str, document_ids: Iterable[str] | None = None) -> dict[str, Document]:
    """The documents whose original the user deleted, as `sources` still lists them."""
    wanted = None if document_ids is None else tuple(dict.fromkeys(document_ids))
    row = DeletedOriginalRow
    query = sa.select(row.document_id).where(row.project_id == project_id)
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
        if document.state is not DocumentState.READY
    }


class Originals:
    def __init__(self, chunks: Chunks) -> None:
        self._chunks = chunks

    def state(self, project_id: str) -> OriginalsState:
        wanted = DocumentFilter(project_id=project_id)
        kept = {document.id for document in iter_documents(registry.get(Sources), wanted)}
        return OriginalsState(
            kept=len(kept),
            finished=len(kept & self._chunks.up_to_date(project_id)),
            deleted=len(deleted(project_id)),
        )

    def delete_finished(self, project_id: str, progress: Progress) -> None:
        """Delete the original of every document whose chunks are up to date."""
        wanted = DocumentFilter(project_id=project_id)
        finished = self._chunks.up_to_date(project_id)
        ready = [document.id for document in iter_documents(registry.get(Sources), wanted)]
        documents = [document_id for document_id in ready if document_id in finished]
        progress.total = len(documents)
        for some in batched(documents, 100):
            # Rules, categories and documents can change while this runs.
            still = self._chunks.up_to_date(project_id, some)
            progress.counts["changed"] += len(some) - len(still)
            for document_id in some:
                if document_id in still:
                    self._delete(project_id, document_id)
                    progress.counts["deleted"] += 1
                progress.step()

    def delete(self, project_id: str, document_id: str) -> None:
        """Delete one original, whatever the state of the document is."""
        if registry.get(Sources).get_document(document_id).state is not DocumentState.READY:
            raise ConflictError(
                "There is no original of this document any more.",
                next_step="Load the list again.",
                code="curation.no_original",
            )
        self._delete(project_id, document_id)

    @staticmethod
    def _delete(project_id: str, document_id: str) -> None:
        with db.session() as session:
            session.execute(
                insert(DeletedOriginalRow)
                .values(document_id=document_id, project_id=project_id, deleted_at=utc_now())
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
