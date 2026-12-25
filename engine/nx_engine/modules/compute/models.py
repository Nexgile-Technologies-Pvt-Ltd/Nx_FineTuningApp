"""Tables of `compute`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `compute_`."""

    metadata = db.metadata_for("compute")
    type_annotation_map = db.TYPES


class SettingRow(Base):
    """One small value that is kept between two starts, as JSON."""

    __tablename__ = "compute_settings"

    name: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]
    changed_at: Mapped[datetime]


class RunRow(Base):
    """One run that was sent to a computer. What it trains is in its folder."""

    __tablename__ = "compute_runs"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    target_id: Mapped[str]
    state: Mapped[str] = mapped_column(index=True)
    pack_kind: Mapped[str]
    pack_version: Mapped[str]
    """Fixed at the start, so that a run goes on with the same software."""
    run_dir: Mapped[str]
    model_dir: Mapped[str]
    process: Mapped[str | None]
    """Finds the worker again after a restart of the app."""
    events_before: Mapped[int] = mapped_column(default=0)
    """The number of the last event before this worker started. Older ones say nothing
    about how it ended."""
    override_reason: Mapped[str | None]
    override_actor: Mapped[str | None]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    gpu_seconds: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
