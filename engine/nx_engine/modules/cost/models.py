"""The tables of the ledger and the budgets. No other module reads them.

An amount is two whole numbers: micro-units, and millionths of a micro-unit (``picos``). Both can be
added up in the database without any rounding.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Index, Integer, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `cost_`."""

    metadata = db.metadata_for("cost")
    type_annotation_map = db.TYPES


class EntryRow(Base):
    """One line of the ledger. Triggers in the first migration stop every change and every delete.

    On SQLite, a migration that copies this table has to create the triggers again.
    """

    __tablename__ = "cost_entries"

    sequence: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    id: Mapped[str] = mapped_column(unique=True)
    key: Mapped[str]
    digest: Mapped[str]
    """Of the entry as it was sent, to tell a repeat from another use of the same key."""

    recorded_at: Mapped[datetime]
    occurred_at: Mapped[datetime] = mapped_column(index=True)

    activity: Mapped[str]
    project_id: Mapped[str | None] = mapped_column(index=True)
    line_id: Mapped[str | None] = mapped_column(index=True)
    job_id: Mapped[str | None] = mapped_column(index=True)
    agent_id: Mapped[str | None] = mapped_column(index=True)
    business_unit: Mapped[str | None]
    cost_centre: Mapped[str | None]

    source_kind: Mapped[str]
    source_id: Mapped[str]
    item: Mapped[str | None]
    path: Mapped[str | None]

    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cached_input_tokens: Mapped[int | None]
    cache_write_tokens: Mapped[int | None]
    requests: Mapped[int | None]
    gpu_count: Mapped[int | None]
    gpu_time: Mapped[int | None]  # seconds on each GPU
    usage_estimated: Mapped[bool] = mapped_column(default=False)
    measured: Mapped[bool] = mapped_column(default=False)

    basis: Mapped[str]
    amount_micros: Mapped[int | None]  # None: the price is unknown
    amount_picos: Mapped[int | None]
    currency: Mapped[str | None]
    price_id: Mapped[str | None]
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(default="")
    corrects: Mapped[str | None] = mapped_column(index=True)

    __table_args__ = (
        # the same key counts once. A correction carries the key of the entry it corrects
        Index(
            "uq_cost_entries_key",
            "key",
            unique=True,
            sqlite_where=text("corrects IS NULL"),
            postgresql_where=text("corrects IS NULL"),
        ),
        Index("ix_cost_entries_item", "item", "path", "occurred_at"),
    )


class BudgetRow(Base):
    __tablename__ = "cost_budgets"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    scope: Mapped[str]
    scope_id: Mapped[str]
    spending: Mapped[str]  # "" covers training and inference together
    period: Mapped[str]
    limit_micros: Mapped[int]
    currency: Mapped[str]
    when_reached: Mapped[str]
    cheaper_model: Mapped[str | None]
    switch_at_percent: Mapped[int]
    lowered_below_spent: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    changed_at: Mapped[datetime]

    __table_args__ = (
        Index("uq_cost_budgets_owner", "scope", "scope_id", "spending", "period", unique=True),
    )


class SpentRow(Base):
    """A running sum for each budget and period, so that a check never reads the whole ledger."""

    __tablename__ = "cost_budget_spent"

    budget_id: Mapped[str] = mapped_column(primary_key=True)
    period_start: Mapped[str] = mapped_column(primary_key=True)  # "2026-12" or "total"
    micros: Mapped[int]
    picos: Mapped[int]
    open_entries: Mapped[int]
    alerted_percent: Mapped[int] = mapped_column(default=0)
    """The highest alert that was sent, so that each one is sent once."""


class ReservationRow(Base):
    """Money held for work under way."""

    __tablename__ = "cost_reservations"

    id: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(unique=True)
    activity: Mapped[str]
    project_id: Mapped[str | None]
    line_id: Mapped[str | None]
    job_id: Mapped[str | None]
    agent_id: Mapped[str | None]
    amount_micros: Mapped[int]
    amount_picos: Mapped[int]
    currency: Mapped[str]
    created_at: Mapped[datetime]
    freed_at: Mapped[datetime | None]
    engine_run: Mapped[str]
    """Which start of the engine holds it. After a restart nothing holds the money any more."""

    __table_args__ = (
        Index(
            "ix_cost_reservations_held",
            "created_at",
            sqlite_where=text("freed_at IS NULL"),
            postgresql_where=text("freed_at IS NULL"),
        ),
    )
