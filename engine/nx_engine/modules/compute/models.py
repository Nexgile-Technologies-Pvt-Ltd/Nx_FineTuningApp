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
