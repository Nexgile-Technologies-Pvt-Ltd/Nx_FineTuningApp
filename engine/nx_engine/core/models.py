"""Tables of the core. Modules use `core.artifacts`, `core.jobs` and `core.events` instead of these."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKeyConstraint, Index, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from . import db


class Base(DeclarativeBase):
    """The tables of the core. Every table name starts with `core_`."""

    metadata = db.metadata_for("core")
    type_annotation_map = db.TYPES


class ServerRow(Base):
    """Which team server this database belongs to. Empty in the desktop app."""

    __tablename__ = "core_server"

    id: Mapped[str] = mapped_column(primary_key=True)
    """The ID of the workspace. It stays when the server moves to another cluster."""
    installation: Mapped[str]
    created_at: Mapped[datetime]
    restored_from: Mapped[str | None]
    """The backup that this database was filled from (E02.3)."""
    restored_at: Mapped[datetime | None]
    restore_report: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    on_hold_since: Mapped[datetime | None]
    """The server was restored, and starts no work until an admin says that the old one is off."""
    damaged_pieces: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    """What the last test of a backup found. The next backup writes these pieces again."""
    latest_time: Mapped[datetime | None]
    """The latest time that this server has known. An earlier one means that the clock is wrong (E02.4)."""


class StepRow(Base):
    """What each step of a migration of a team server did (E02.5, `steps.py`). Empty in the desktop app."""

    __tablename__ = "core_steps"
    __table_args__ = (
        {"info": {"projects": "shared: names of tables, and nothing from any project"}},
    )

    revision: Mapped[str] = mapped_column(primary_key=True)
    module: Mapped[str]
    breaks: Mapped[str] = mapped_column(Text)
    """What the version before cannot live with. Empty: it can go on."""


class FileRow(Base):
    """One stored file. Its content never changes, because its digest is its name."""

    __tablename__ = "core_files"

    project_id: Mapped[str] = mapped_column(primary_key=True, server_default="shared")
    """On a team server, each project has files of its own (NFR-4). `shared`: it belongs to none."""
    digest: Mapped[str] = mapped_column(primary_key=True, index=True)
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
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "digest"],
            ["core_files.project_id", "core_files.digest"],
            ondelete="CASCADE",
        ),
        Index(None, "object_type", "object_id"),
    )

    project_id: Mapped[str] = mapped_column(primary_key=True, server_default="shared")
    digest: Mapped[str] = mapped_column(primary_key=True)
    object_type: Mapped[str] = mapped_column(primary_key=True)
    object_id: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    """The object in the words of the user, for messages."""
    file_name: Mapped[str | None]
    """The name the file had. It is never used on disk, because a system may not allow it."""
    since: Mapped[datetime]


class EventRow(Base):
    """One event, kept for a day so that a screen can catch up."""

    __tablename__ = "core_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    topic: Mapped[str]
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    at: Mapped[datetime]


class JobRow(Base):
    """One piece of slow work."""

    __tablename__ = "core_jobs"
    __table_args__ = (Index(None, "state"), Index(None, "project_id"), Index(None, "changed_at"))

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    title: Mapped[str]
    project_id: Mapped[str | None]
    screen_path: Mapped[str | None]
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    key: Mapped[str | None] = mapped_column(unique=True)
    """Given by the caller, so that a second click finds the first job."""
    caller: Mapped[str | None]
    """Who started it, in the words of `security`. Empty in the desktop app, where there is only one user."""
    state: Mapped[str]
    attempt: Mapped[int]
    """How often it was started."""
    interruptions: Mapped[int]
    """How often in a row the engine or the computer stopped under it, without a new checkpoint."""
    failures: Mapped[int]
    """How often it crashed. Compared with the retries of its kind."""
    done: Mapped[int | None]
    total: Mapped[int | None]
    note: Mapped[str | None]
    checkpoint: Mapped[Any | None] = mapped_column(JSON(none_as_null=True))
    result: Mapped[Any | None] = mapped_column(JSON(none_as_null=True))
    code: Mapped[str | None]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    seconds: Mapped[float]
    """How long it has run, without the time it waited or the computer slept. Saved every 15 seconds."""
    saved_seconds: Mapped[float] = mapped_column(default=0.0, server_default="0")
    """How long it had run at its last checkpoint. The rest is lost when the computer stops."""
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    changed_at: Mapped[datetime]
