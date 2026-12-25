"""Turn a passage of `curation` into the citation that a row keeps."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from itertools import batched

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.datasets import Citation, DatasetRow, NewRow, TeacherRecord
from nx_engine.contracts.llm import Provenance
from nx_engine.contracts.sources import Document, DocumentFilter, Sources


def documents_of(sources: Sources, document_ids: Iterable[str]) -> dict[str, Document]:
    """The documents by ID, whatever state they are in. IDs that are not known are left out."""
    found: dict[str, Document] = {}
    for part in batched(dict.fromkeys(document_ids), 50):
        page = sources.list_documents(DocumentFilter(document_ids=part, states=()))
        found |= {document.id: document for document in page.items}
    return found


def citation_of(chunk: Chunk, document: Document | None) -> Citation:
    """Copy all names and digests, so that the trail still reads when the document is gone."""
    return Citation(
        chunk_id=chunk.id,
        chunk_digest=hashlib.sha256(chunk.text.encode("utf-8")).hexdigest(),
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        document_version=chunk.document_version,
        document_digest="" if document is None else document.digest or "",
        folder="" if document is None else document.folder,
        page=chunk.position.first_page,
        last_page=chunk.position.last_page,
        heading=" › ".join(chunk.heading_path) or None,
    )


def teacher_of(provenance: Provenance) -> TeacherRecord:
    """What a row keeps about the model that wrote it (DAT-11)."""
    return TeacherRecord(
        model_id=provenance.model_id,
        provider=provenance.provider,
        terms_version=provenance.terms_version,
        prompt_version=provenance.prompt_version,
        approver=provenance.approved_by,
        model_version=provenance.model_version,
        terms_name=provenance.terms_name,
        approval_id=provenance.approval_id,
    )


def models_of(row: NewRow | DatasetRow) -> list[TeacherRecord]:
    """The models that wrote a part of a row. The worse answer of a pair can have its own."""
    worse = None if row.preference is None else row.preference.rejected_teacher
    return [teacher for teacher in (row.teacher, worse) if teacher is not None]
