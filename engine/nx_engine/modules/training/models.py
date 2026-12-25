"""Tables of `training`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `training_`."""

    metadata = db.metadata_for("training")
    type_annotation_map = db.TYPES | {
        dict[str, Any]: JSON(none_as_null=True),
        list[dict[str, Any]]: JSON(),
        list[str]: JSON(),
    }


class LaunchRow(Base):
    """Runs that were started together."""

    __tablename__ = "training_launches"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    created_at: Mapped[datetime]
    left_out: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    """Candidates that were not started, with the reason."""


class RunRow(Base):
    """One run. Its events, checkpoints and result are files in `runs/<id>/`."""

    __tablename__ = "training_runs"

    id: Mapped[str] = mapped_column(primary_key=True)
    launch_id: Mapped[str | None] = mapped_column(
        ForeignKey("training_launches.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    model_id: Mapped[str]
    model_name: Mapped[str]
    run_file: Mapped[str]
    """The file itself, so that a run can be read when its folder is gone."""
    digest: Mapped[str] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(index=True)
    code: Mapped[str | None]
    """A stable name for the reason, such as `out_of_memory`."""
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    target_id: Mapped[str]
    parent_run_id: Mapped[str | None]
    parent_step: Mapped[int | None]
    changes: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """For a fork: field name to its old and its new value."""
    repeats_run_id: Mapped[str | None]
    base_weights_digest: Mapped[str | None]
    start_with: Mapped[dict[str, Any] | None]
    """What the start needs beside the run file. None once `compute` has the run. A run that
    still has it when the engine starts is started again."""
    planned_seconds: Mapped[int | None]
    planned_micros: Mapped[int | None]
    """The upper estimate for the whole run. `money.py` uses these."""
    currency: Mapped[str | None]
    reservation_id: Mapped[str | None]
    held_micros: Mapped[int | None]
    """What is held now, for the time since the last payment."""
    part_started_at: Mapped[datetime | None]
    more_reservations: Mapped[list[str]] = mapped_column(default=list)
    settled_seconds: Mapped[int] = mapped_column(default=0)
    """GPU time that is paid. A run pays at each pause, and at its end."""
    result_files: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    sample: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
