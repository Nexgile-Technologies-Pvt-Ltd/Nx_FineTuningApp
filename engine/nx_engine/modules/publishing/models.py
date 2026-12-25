"""Tables of `publishing`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `publishing_`."""

    metadata = db.metadata_for("publishing")
    type_annotation_map = db.TYPES


# --- On the server -------------------------------------------------------------------------------------------


class ArrivalRow(Base):
    """An export that arrives in parts, and later what became of it."""

    __tablename__ = "publishing_arrivals"
    __table_args__ = (Index(None, "version_id"), Index(None, "project_id", "state"))

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    person_id: Mapped[str]
    person_name: Mapped[str]
    state: Mapped[str]
    size_bytes: Mapped[int]
    digest: Mapped[str]
    announced: Mapped[dict[str, Any]] = mapped_column(JSON)
    """What the desktop said about it before it sent the first byte."""
    job_id: Mapped[str | None]
    version_id: Mapped[str | None]
    """Of the registry here, once it was taken in."""
    scores: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    created_at: Mapped[datetime]
    changed_at: Mapped[datetime]


class KnownLineRow(Base):
    """Which line here stands for a line of a desktop, so that publishing twice makes a version, not a line."""

    __tablename__ = "publishing_known_lines"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    source_line_id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]


# --- On the desktop ------------------------------------------------------------------------------------------


class SendingRow(Base):
    """One version on its way to a server."""

    __tablename__ = "publishing_sendings"
    __table_args__ = (Index(None, "version_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str]
    project_id: Mapped[str]
    """Here."""
    export_id: Mapped[str]
    """What the user saw before they pressed the button."""
    server_id: Mapped[str]
    server_name: Mapped[str]
    project_there: Mapped[str]
    project_name_there: Mapped[str]
    line_there: Mapped[str | None]
    arrival_id: Mapped[str | None]
    version_there: Mapped[str | None]
    with_rows: Mapped[bool]
    size_bytes: Mapped[int | None]
    digest: Mapped[str | None]
    received_bytes: Mapped[int]
    state: Mapped[str]
    job_id: Mapped[str | None]
    person_name: Mapped[str]
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    created_at: Mapped[datetime]
    changed_at: Mapped[datetime]
