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
    changed_ns: Mapped[int]
    """When the file was written. If this is the same, the content is not read again."""
    created_at: Mapped[datetime]


class ProcessRow(Base):
    """A model server that runs. A row that is still here at the next start of the app names
    one that was left behind, for example after a power cut. It is ended then."""

    __tablename__ = "serving_processes"

    key: Mapped[str] = mapped_column(primary_key=True)
    """For `compute.find_program`."""
    started_at: Mapped[datetime]
