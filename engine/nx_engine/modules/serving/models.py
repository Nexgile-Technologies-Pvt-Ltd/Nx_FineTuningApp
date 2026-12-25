"""Tables of `serving`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `serving_`."""

    metadata = db.metadata_for("serving")
    type_annotation_map = db.TYPES


class ModelFileRow(Base):
    """A GGUF file that this app made from safetensors it had checked. Only files with a
    row here are ever loaded, so a GGUF file from outside has no way in."""

    __tablename__ = "serving_model_files"

    id: Mapped[str] = mapped_column(primary_key=True)
    """The digest over all that the file was made from."""
    kind: Mapped[str]
    source_digest: Mapped[str]
    """`registry.weights_digest` of a model, or the SHA-256 of an adapter."""
    base_digest: Mapped[str | None]
    precision: Mapped[str]
    converter: Mapped[str]
    sha256: Mapped[str]
    size_bytes: Mapped[int]
    created_at: Mapped[datetime]


class ProcessRow(Base):
    """A model server that runs. A row that is still here at the next start of the app names
    one that was left behind, for example after a power cut. It is ended then."""

    __tablename__ = "serving_processes"

    key: Mapped[str] = mapped_column(primary_key=True)
    """For `compute.find_program`."""
    started_at: Mapped[datetime]


class LineRow(Base):
    """Which version of a model line answers real users. It is started again with the app."""

    __tablename__ = "serving_lines"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str | None]
    """None after somebody took the line down."""
    previous_version_id: Mapped[str | None]
    revision: Mapped[int]
    changed_at: Mapped[datetime]


class SwitchRow(Base):
    """One change of the version of a line, also one that did not work."""

    __tablename__ = "serving_switches"

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    from_version_id: Mapped[str | None]
    to_version_id: Mapped[str]
    is_rollback: Mapped[bool]
    allow_break: Mapped[bool]
    had_break: Mapped[bool]
    state: Mapped[str]
    asked_by: Mapped[str]
    asked_because: Mapped[str | None]
    reason: Mapped[str | None]
    """Why it did not work, or what it needs."""
    next_step: Mapped[str | None]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
