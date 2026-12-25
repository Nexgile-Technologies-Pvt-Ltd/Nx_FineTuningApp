"""Tables of the core. Modules use `core.artifacts`, `core.jobs` and `core.events` instead of these."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from . import db


class Base(DeclarativeBase):
    """The tables of the core. Every table name starts with `core_`."""

    metadata = db.metadata_for("core")
    type_annotation_map = db.TYPES


class FileRow(Base):
    """One stored file. Its content never changes, because its digest is its name."""

    __tablename__ = "core_files"

    digest: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    size: Mapped[int]
    stored_at: Mapped[datetime]
    unused_since: Mapped[datetime | None]
    """When the last object let go of it. Empty while something uses it."""
    state: Mapped[str] = mapped_column(default="ok")
    """What the last look at the disk found: `ok`, `missing` or `changed`."""


class FileUseRow(Base):
    """One object that needs a file, such as a dataset version."""

    __tablename__ = "core_file_uses"
    __table_args__ = (Index(None, "object_type", "object_id"),)

    digest: Mapped[str] = mapped_column(
        ForeignKey("core_files.digest", ondelete="CASCADE"), primary_key=True
    )
    object_type: Mapped[str] = mapped_column(primary_key=True)
    object_id: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    """The object in the words of the user, for messages."""
    file_name: Mapped[str | None]
    """The name the file had. It is never used on disk, because a system may not allow it."""
    since: Mapped[datetime]
