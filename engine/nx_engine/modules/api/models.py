"""Tables of `api`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

ONLY_HERE = "shared: only the desktop app has these rows, and it has one user"


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `api_`."""

    metadata = db.metadata_for("api")
    type_annotation_map = db.TYPES


class AccessRow(Base):
    """What the user has chosen. There is one row at most, and none means off."""

    __tablename__ = "api_access"
    __table_args__ = {"info": {"projects": ONLY_HERE}}  # noqa: RUF012 - SQLAlchemy reads it

    id: Mapped[str] = mapped_column(primary_key=True)
    is_on: Mapped[bool]
    port: Mapped[int]


class KeyRow(Base):
    """One key. Only its digest is kept."""

    __tablename__ = "api_keys"
    __table_args__ = {"info": {"projects": ONLY_HERE}}  # noqa: RUF012 - SQLAlchemy reads it

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    digest: Mapped[str] = mapped_column(unique=True)
    ending: Mapped[str]
    created_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    taken_back_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
