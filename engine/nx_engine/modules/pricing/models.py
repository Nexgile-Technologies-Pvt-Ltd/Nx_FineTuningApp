"""The table of the price book. Rates never change after they are saved."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Index, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `pricing_`."""

    metadata = db.metadata_for("pricing")
    type_annotation_map = db.TYPES


class PriceRow(Base):
    """One price. A built-in price has a row only after somebody confirmed or withdrew it."""

    __tablename__ = "pricing_prices"

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]  # "token" or "gpu"
    item: Mapped[str]  # the model ID or the GPU
    path: Mapped[str]
    currency: Mapped[str]
    starts_on: Mapped[date]
    read_on: Mapped[date]
    source_url: Mapped[str | None]
    source_note: Mapped[str]
    built_in: Mapped[bool]
    replaces: Mapped[str | None]
    rates: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)  # whole micro-units
    hourly_micros: Mapped[int | None]
    created_at: Mapped[datetime]
    withdrawn_at: Mapped[datetime | None]
    withdrawn_because: Mapped[str | None]

    __table_args__ = (
        # two prices that count cannot start on the same day
        Index(
            "uq_pricing_prices_start",
            "kind",
            "item",
            "path",
            "starts_on",
            unique=True,
            sqlite_where=text("withdrawn_at IS NULL"),
            postgresql_where=text("withdrawn_at IS NULL"),
        ),
    )
