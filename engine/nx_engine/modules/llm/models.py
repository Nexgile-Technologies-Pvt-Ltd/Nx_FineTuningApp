"""Tables of `llm`. No other module may import this file.

Keys of services are not here. They are in the operating system's secret store.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `llm_`."""

    metadata = db.metadata_for("llm")
    type_annotation_map = db.TYPES


class ConnectionRow(Base):
    """A service that the user set up."""

    __tablename__ = "llm_connections"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    base_url: Mapped[str]
    path: Mapped[str]
    """The way of buying, as in the price book, for example "direct:anthropic"."""

    gpu: Mapped[str | None]
    """The GPU that is paid by the hour, as in the price book. None for a price for each token."""

    gpu_count: Mapped[int]
    max_parallel: Mapped[int]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    models: Mapped[list[OfferedModelRow]] = relationship(
        cascade="all, delete-orphan", order_by="OfferedModelRow.model_id", lazy="selectin"
    )


class OfferedModelRow(Base):
    """Which catalogue model a connection offers, and what the service calls it."""

    __tablename__ = "llm_connection_models"

    connection_id: Mapped[str] = mapped_column(
        ForeignKey("llm_connections.id", ondelete="CASCADE"), primary_key=True
    )
    model_id: Mapped[str] = mapped_column(primary_key=True)
    service_name: Mapped[str]


class AnswerRow(Base):
    """An answer kept for the next time that somebody asks exactly the same.

    The question itself is not stored, only its digest.
    """

    __tablename__ = "llm_answers"
    __table_args__ = (Index("ix_llm_answers_expires_at", "expires_at"),)

    key: Mapped[str] = mapped_column(primary_key=True)
    """SHA-256 over model, version, messages and settings."""

    model_id: Mapped[str]
    model_version: Mapped[str]
    text: Mapped[str]
    reasoning: Mapped[str | None]
    settings_not_used: Mapped[str]
    """Names, with a comma between them."""

    answered_at: Mapped[datetime]
    expires_at: Mapped[datetime]
