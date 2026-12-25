"""Tables of `projects`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `projects_`."""

    metadata = db.metadata_for("projects")
    type_annotation_map = db.TYPES


class ProjectRow(Base):
    __tablename__ = "projects_projects"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    name_key: Mapped[str] = mapped_column(unique=True)
    """The name as `names.key_of` writes it, so that “Claims” and “claims ” are one name."""
    business_unit: Mapped[str]
    owner_name: Mapped[str]
    cost_centre: Mapped[str | None]
    budget_micros: Mapped[int | None]
    budget_currency: Mapped[str | None]
    data_folder: Mapped[str | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    archived_at: Mapped[datetime | None]


class LineRow(Base):
    __tablename__ = "projects_lines"
    __table_args__ = (sa.UniqueConstraint("project_id", "name_key"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(sa.ForeignKey(ProjectRow.id))
    name: Mapped[str]
    name_key: Mapped[str]
    task_description: Mapped[str]
    owner_name: Mapped[str]
    stage: Mapped[str]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    archived_at: Mapped[datetime | None]


class LogRow(Base):
    """One entry of the run log. The ID keeps the order in which entries came in."""

    __tablename__ = "projects_log"
    __table_args__ = (sa.Index(None, "line_id", "id"), sa.Index(None, "line_id", "run_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(sa.ForeignKey(LineRow.id, ondelete="CASCADE"))
    project_id: Mapped[str]
    stage: Mapped[str]
    summary: Mapped[str]
    trigger_kind: Mapped[str]
    trigger_name: Mapped[str]
    outcome: Mapped[str]
    run_id: Mapped[str | None]
    job_id: Mapped[str | None]
    result_path: Mapped[str | None]
    reason: Mapped[str | None]
    details: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    at: Mapped[datetime]
