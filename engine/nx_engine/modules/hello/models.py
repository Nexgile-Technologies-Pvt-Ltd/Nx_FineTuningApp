"""Tables of `hello`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `hello_`."""

    metadata = db.metadata_for("hello")
    type_annotation_map = db.TYPES


class GreetingRow(Base):
    """One saved greeting."""

    __tablename__ = "hello_greetings"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    message: Mapped[str]
    created_at: Mapped[datetime]
