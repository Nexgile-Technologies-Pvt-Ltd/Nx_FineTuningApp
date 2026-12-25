"""Tables of `desktop`. The settings of the app itself are not here, because it needs them before the
engine runs."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `desktop_`."""

    metadata = db.metadata_for("desktop")
    type_annotation_map = db.TYPES


class ServerRow(Base):
    """A team server that the user has added. Its key is in `security.secrets`."""

    __tablename__ = "desktop_servers"
    __table_args__ = (
        UniqueConstraint("address"),
        {"info": {"projects": "shared: only the app has it, a team server refuses its routes"}},
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    address: Mapped[str]
    version: Mapped[str]
    sign_in: Mapped[str]
    """`ServerSignIn`."""
    is_signed_in: Mapped[bool]
    person: Mapped[str | None]
    person_id: Mapped[str | None]
    ends_at: Mapped[datetime | None]
    rule_id: Mapped[str | None]
    """The permission that came with this server, to take back with it."""
    added_at: Mapped[datetime]
    is_managed: Mapped[bool]
    """It came with the settings of the organisation, and goes away with them."""
