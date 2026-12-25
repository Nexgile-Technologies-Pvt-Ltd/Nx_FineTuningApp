"""Deletes content for good: the original of one document, or everything of a project.

Files are shared. Two documents with the same content use one file and one reading, so what
another document still uses stays, and the store refuses to delete it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.models import (
    AccessRow,
    ComparisonRow,
    DecisionRow,
    DocumentRow,
    ForgottenRow,
    HeldRow,
    IdentityRow,
    ProjectRow,
    ReadingRow,
    SourceRow,
    SyncEntryRow,
    SyncRow,
    UploadRow,
    VersionRow,
)
from nx_engine.modules.sources.ports import USE_READING, USE_VERSION, Ports
from nx_engine.modules.sources.reading import from_json

ORIGINAL_DROPPED = "original_dropped"
SOURCE_REMOVED = "source_removed"
_AT_ONCE = 200
"""Documents that are deleted in one step, so that nobody waits long for the database."""


def drop_versions(ports: Ports, session: Session, document_ids: Sequence[str]) -> set[str]:
    """Lets go of the files, texts and pictures of these documents.

    Returns the digests of all of them. Call ``delete_files`` with them after the session.
    """
    versions = list(
        session.scalars(select(VersionRow).where(VersionRow.document_id.in_(document_ids)))
    )
    digests: set[str] = set()
    for version in versions:
        digests.add(version.digest)
        digests |= {text for text in (version.text_digest, version.read_digest) if text}
        version.text_digest = version.read_digest = None
        version.ready_at = None
        ports.artifacts.release(USE_VERSION, f"{version.document_id}/{version.version}")
    session.flush()
    for reading in _readings_of_nobody(session, {version.digest for version in versions}):
        if reading.text_digest is not None:
            digests |= _files_of(ports, reading.text_digest)
        ports.artifacts.release(USE_READING, f"{reading.digest}/{reading.settings_key}")
        session.delete(reading)
    return digests


def delete_files(ports: Ports, digests: Iterable[str]) -> None:
    for digest in digests:
        ports.artifacts.delete_unused(digest)


def delete_project_data(ports: Ports, project_id: str) -> None:
    """Can be called again when it was interrupted."""
    ids = select(DocumentRow.id).where(DocumentRow.project_id == project_id).limit(_AT_ONCE)
    while True:
        with ports.session() as session:
            document_ids = list(session.scalars(ids))
            digests = drop_versions(ports, session, document_ids)
            session.execute(delete(VersionRow).where(VersionRow.document_id.in_(document_ids)))
            session.execute(delete(DecisionRow).where(DecisionRow.document_id.in_(document_ids)))
            session.execute(delete(HeldRow).where(HeldRow.document_id.in_(document_ids)))
            forgotten = delete(ForgottenRow).where(ForgottenRow.document_id.in_(document_ids))
            session.execute(forgotten)
            session.execute(delete(DocumentRow).where(DocumentRow.id.in_(document_ids)))
        delete_files(ports, digests)
        if not document_ids:
            break
    sources = select(SourceRow.id).where(SourceRow.project_id == project_id)
    syncs = select(SyncRow.id).where(SyncRow.project_id == project_id)
    with ports.session() as session:
        session.execute(delete(ComparisonRow).where(ComparisonRow.project_id == project_id))
        session.execute(delete(AccessRow).where(AccessRow.project_id == project_id))
        session.execute(delete(IdentityRow).where(IdentityRow.project_id == project_id))
        session.execute(delete(UploadRow).where(UploadRow.source_id.in_(sources)))
        session.execute(delete(SyncEntryRow).where(SyncEntryRow.sync_id.in_(syncs)))
        session.execute(delete(SyncRow).where(SyncRow.project_id == project_id))
        session.execute(delete(SourceRow).where(SourceRow.project_id == project_id))
        session.execute(delete(ProjectRow).where(ProjectRow.project_id == project_id))


def _readings_of_nobody(session: Session, digests: set[str]) -> list[ReadingRow]:
    """The readings of these files that no document with its original needs any more.

    The versions of the documents that are dropped now have no text, so they do not count.
    """
    needs = exists().where(
        and_(
            VersionRow.digest == ReadingRow.digest,
            DocumentRow.id == VersionRow.document_id,
            or_(
                VersionRow.text_digest.is_not(None),
                # Stored and not read yet, or read again just now.
                DocumentRow.state == DocumentState.STORED,
            ),
        )
    )
    found = select(ReadingRow).where(ReadingRow.digest.in_(digests), ~needs)
    return list(session.scalars(found))


def _files_of(ports: Ports, text_digest: str) -> set[str]:
    with ports.artifacts.open(text_digest) as file:
        reading = from_json(file.read())
    return {text_digest, *(page.image_digest for page in reading.pages if page.image_digest)}
