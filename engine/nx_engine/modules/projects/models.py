"""Tables of `projects`. No other module may import this file."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `projects_`."""

    metadata = db.metadata_for("projects")
    type_annotation_map = db.TYPES
