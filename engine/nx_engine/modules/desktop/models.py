"""Tables of `desktop`. There are none yet: the app keeps its own settings, because it needs them
before the engine runs."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `desktop_`."""

    metadata = db.metadata_for("desktop")
    type_annotation_map = db.TYPES
