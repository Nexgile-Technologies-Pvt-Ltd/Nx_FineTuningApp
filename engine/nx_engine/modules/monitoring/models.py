"""Tables of `monitoring`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

type Json = list[dict[str, Any]]


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `monitoring_`."""

    metadata = db.metadata_for("monitoring")
    type_annotation_map = db.TYPES


class ScheduleRow(Base):
    """One for each model line that ever had a live version."""

    __tablename__ = "monitoring_schedules"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)
    next_at: Mapped[datetime | None]
    """None while the checks are off, or while no version is live."""


class CheckRow(Base):
    __tablename__ = "monitoring_checks"
    __table_args__ = (
        Index("ix_monitoring_checks_line_id_id", "line_id", "id"),
        # Only one check for a version waits or runs.
        Index(
            "uq_monitoring_checks_open",
            "version_id",
            unique=True,
            sqlite_where=text("state IN ('waiting', 'running')"),
            postgresql_where=text("state IN ('waiting', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]
    version_id: Mapped[str]
    version_name: Mapped[str]
    state: Mapped[str] = mapped_column(index=True)
    by_hand: Mapped[bool]
    due_at: Mapped[datetime]
    is_late: Mapped[bool]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    run_id: Mapped[str | None]
    test_set_id: Mapped[str | None]
    test_set_version: Mapped[int | None]
    parts: Mapped[Json] = mapped_column(JSON, default=list)
    findings: Mapped[Json] = mapped_column(JSON, default=list)
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    start_kind: Mapped[str | None]
    is_start: Mapped[bool] = mapped_column(default=False)
    worked_seconds: Mapped[int] = mapped_column(default=0)
    """Without the time in which the computer slept."""
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)


class StartRow(Base):
    """The result that the checks of a version on one version of a test set are compared with."""

    __tablename__ = "monitoring_starts"
    __table_args__ = (UniqueConstraint("version_id", "test_set_id", "test_set_version"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    version_id: Mapped[str]
    test_set_id: Mapped[str]
    test_set_version: Mapped[int]
    kind: Mapped[str]
    run_id: Mapped[str]
    parts: Mapped[Json] = mapped_column(JSON)
    made_at: Mapped[datetime]


class AlertRow(Base):
    __tablename__ = "monitoring_alerts"
    __table_args__ = (
        # The same problem has one open alert, with a count.
        Index(
            "uq_monitoring_alerts_open",
            "subject",
            "kind",
            unique=True,
            sqlite_where=text("closed_at IS NULL"),
            postgresql_where=text("closed_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    subject: Mapped[str]
    """The ID of the version, or a fixed name for the whole workspace."""
    kind: Mapped[str]
    line_id: Mapped[str | None] = mapped_column(index=True)
    version_id: Mapped[str | None]
    check_id: Mapped[str | None]
    title: Mapped[str]
    detail: Mapped[str]
    next_step: Mapped[str]
    findings: Mapped[Json] = mapped_column(JSON, default=list)
    count: Mapped[int]
    first_at: Mapped[datetime]
    last_at: Mapped[datetime]
    shown_at: Mapped[datetime | None]
    """When the operating system showed it. None again when something new was found."""
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[str | None]
    close_reason: Mapped[str | None]


class RoundRow(Base):
    """The checks of the whole workspace, such as the one of all links."""

    __tablename__ = "monitoring_rounds"

    name: Mapped[str] = mapped_column(primary_key=True)
    next_at: Mapped[datetime]
    last_at: Mapped[datetime | None]
