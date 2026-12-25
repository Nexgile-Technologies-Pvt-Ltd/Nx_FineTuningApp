"""The tables of this module. No other module reads them."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Dialect, Index, String, Text, TypeDecorator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.modules.sources.ids import new_id


class UtcTime(TypeDecorator[datetime]):
    """SQLite forgets the time zone. This keeps every time in UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("a time without a time zone cannot be stored")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UtcTime, dict[str, Any]: JSON}  # noqa: RUF012


class SourceRow(Base):
    """A connected folder, bucket or site, or the uploads of a project."""

    __tablename__ = "sources_source"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(40))
    settings: Mapped[dict[str, Any]]
    """Never holds a password or a token. Those are in ``security.secrets``."""
    rules: Mapped[dict[str, Any]]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    removed_at: Mapped[datetime | None]
    marker: Mapped[str | None] = mapped_column(Text)
    """Where the next ``list_changes`` starts."""


class DocumentRow(Base):
    """One file at one place. Its content is shared with others through the digest."""

    __tablename__ = "sources_document"
    __table_args__ = (
        Index("ix_sources_document_place", "source_id", "path_key"),
        Index("ix_sources_document_item", "source_id", "item_id"),
        Index("ix_sources_document_state", "project_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(String(36))
    source_id: Mapped[str] = mapped_column(String(36))
    archive_id: Mapped[str | None] = mapped_column(String(36), index=True)
    """The archive that this file was found in."""
    is_archive: Mapped[bool] = mapped_column(default=False)
    """An archive is remembered to see whether it changed. It is not a document."""
    item_id: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text)
    folder: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    digest: Mapped[str | None] = mapped_column(String(64), index=True)
    version: Mapped[int]
    source_version: Mapped[str | None] = mapped_column(Text)
    """Changes when the content changes. Compared before anything is read."""
    source_version_label: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None]
    modified_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    changed_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(String(20))
    state_code: Mapped[str | None] = mapped_column(String(40))
    state_reason: Mapped[str | None] = mapped_column(Text)
    state_next_step: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None]
    confidence: Mapped[float | None]
    corrected: Mapped[bool] = mapped_column(default=False)


class VersionRow(Base):
    """The content of a document at one time. It never changes once written."""

    __tablename__ = "sources_version"

    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    digest: Mapped[str] = mapped_column(String(64), index=True)
    media_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    path: Mapped[str] = mapped_column(Text)
    source_version_label: Mapped[str | None] = mapped_column(Text)
    modified_at: Mapped[datetime | None]
    stored_at: Mapped[datetime]


class SyncRow(Base):
    """One run of a sync, with its report."""

    __tablename__ = "sources_sync"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(String(36), index=True)
    project_id: Mapped[str] = mapped_column(String(36))
    trigger: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    counts: Mapped[dict[str, Any]]
    error: Mapped[str | None] = mapped_column(Text)
    error_next_step: Mapped[str | None] = mapped_column(Text)


class SyncEntryRow(Base):
    """One line of a report: what happened to one file. Unchanged files have none."""

    __tablename__ = "sources_sync_entry"
    __table_args__ = (Index("ix_sources_sync_entry_kind", "sync_id", "kind", "code"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    sync_id: Mapped[str] = mapped_column(String(36))
    document_id: Mapped[str | None] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(20))
    path: Mapped[str] = mapped_column(Text)
    previous_path: Mapped[str | None] = mapped_column(Text)
    code: Mapped[str | None] = mapped_column(String(40))
    message: Mapped[str | None] = mapped_column(Text)
    next_step: Mapped[str | None] = mapped_column(Text)
