"""The versions of a document, and which one of them is in use."""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.modules.sources.intake import Content
from nx_engine.modules.sources.models import DocumentRow, ReadingRow, VersionRow
from nx_engine.modules.sources.ports import USE_VERSION, Ports


def corrections_of(version: VersionRow | None) -> int | None:
    """The version whose corrections the next text of this document has to be compared with."""
    if version is None:
        return None
    return version.version if version.corrected else version.corrections_from


def next_version(session: Session, row: DocumentRow) -> int:
    """After a file has changed back, the current version is not the highest one."""
    highest = select(func.max(VersionRow.version)).where(VersionRow.document_id == row.id)
    return max(row.version, session.scalar(highest) or 0) + 1


def earlier_version(session: Session, row: DocumentRow, digest: str) -> VersionRow | None:
    """The last version with this content."""
    found = (
        select(VersionRow)
        .where(VersionRow.document_id == row.id, VersionRow.digest == digest)
        .order_by(VersionRow.version.desc())
    )
    return session.scalars(found).first()


def add_version(
    ports: Ports, session: Session, row: DocumentRow, content: Content, now: datetime
) -> VersionRow:
    """Another version for new content. The document does not use it yet."""
    item = content.item
    version = VersionRow(
        document_id=row.id,
        version=next_version(session, row),
        digest=content.digest,
        media_type=content.detected.media_type,
        size_bytes=content.size,
        path=item.path,
        source_version_label=item.version_label,
        modified_at=item.modified_at,
        changed_by=item.changed_by.key if item.changed_by else None,
        changed_by_name=item.changed_by.name if item.changed_by else None,
        stored_at=now,
        corrected=False,
        corrections_from=corrections_of(session.get(VersionRow, (row.id, row.version))),
    )
    session.add(version)
    keep_file(ports, version)
    return version


def use_version(row: DocumentRow, version: VersionRow) -> None:
    """The document has this content from now on. Its state is not set here."""
    row.version = version.version
    row.digest = version.digest
    row.media_type = version.media_type
    row.size_bytes = version.size_bytes
    row.source_version_label = version.source_version_label
    row.modified_at = version.modified_at
    row.page_count = version.page_count
    row.confidence = version.confidence
    row.corrected = version.corrected


def reading_in(project_id: str, reading: ReadingRow) -> str:
    """The name under which a project keeps the files of a reading. Projects with the same
    document share the reading, and each of them can be deleted."""
    return f"{project_id}/{reading.digest}/{reading.settings_key}"


def keep_file(ports: Ports, version: VersionRow) -> None:
    """Keeps the file in the store for as long as this version of the document exists."""
    name = PurePosixPath(version.path).name
    ports.artifacts.use(
        version.digest,
        USE_VERSION,
        f"{version.document_id}/{version.version}",
        label=f"{name}, version {version.version}",
        file_name=name,
    )
