"""The tables of the ledger and the budgets. No other module reads them.

An amount is two whole numbers: micro-units, and millionths of a micro-unit (``picos``). Both can be
added up in the database without any rounding.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    DDL,
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Dialect,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    event,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class UtcDateTime(TypeDecorator[datetime]):
    """Keeps UTC. SQLite has no time zones, so a plain column would lose them."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("a time without a time zone cannot be stored")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class EntryRow(Base):
    """One line of the ledger. The database itself refuses to change or delete it."""

    __tablename__ = "cost_entries"

    sequence: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    id: Mapped[str] = mapped_column(String(36), unique=True)
    key: Mapped[str] = mapped_column(String(300))
    digest: Mapped[str] = mapped_column(String(64))
    """Of the entry as it was sent, to tell a repeat from another use of the same key."""

    recorded_at: Mapped[datetime] = mapped_column(UtcDateTime)
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)

    activity: Mapped[str] = mapped_column(String(20))
    project_id: Mapped[str | None] = mapped_column(String(64), index=True)
    line_id: Mapped[str | None] = mapped_column(String(64), index=True)
    job_id: Mapped[str | None] = mapped_column(String(200), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(200), index=True)
    business_unit: Mapped[str | None] = mapped_column(String(300))
    cost_centre: Mapped[str | None] = mapped_column(String(300))

    source_kind: Mapped[str] = mapped_column(String(10))
    source_id: Mapped[str] = mapped_column(String(300))
    item: Mapped[str | None] = mapped_column(String(300))
    path: Mapped[str | None] = mapped_column(String(200))

    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cached_input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cache_write_tokens: Mapped[int | None] = mapped_column(BigInteger)
    requests: Mapped[int | None] = mapped_column(BigInteger)
    gpu_count: Mapped[int | None] = mapped_column(Integer)
    gpu_time: Mapped[int | None] = mapped_column(BigInteger)  # seconds on each GPU
    usage_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    measured: Mapped[bool] = mapped_column(Boolean, default=False)

    basis: Mapped[str] = mapped_column(String(10))
    amount_micros: Mapped[int | None] = mapped_column(BigInteger)  # None: the price is unknown
    amount_picos: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(3))
    price_id: Mapped[str | None] = mapped_column(String(36))
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    corrects: Mapped[str | None] = mapped_column(String(36), index=True)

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


ONLY_ADD_SQLITE = tuple(
    f"CREATE TRIGGER cost_entries_no_{action.lower()} BEFORE {action} ON cost_entries "
    "BEGIN SELECT RAISE(ABORT, 'a cost entry never changes'); END"
    for action in ("UPDATE", "DELETE")
)
ONLY_ADD_POSTGRESQL = (
    "CREATE FUNCTION cost_entries_only_add() RETURNS trigger LANGUAGE plpgsql AS "
    "$$ BEGIN RAISE EXCEPTION 'a cost entry never changes'; END $$",
    "CREATE TRIGGER cost_entries_only_add BEFORE UPDATE OR DELETE ON cost_entries "
    "FOR EACH ROW EXECUTE FUNCTION cost_entries_only_add()",
)
"""The migration runs these too, so that a workspace of any age is protected."""

for _dialect, _statements in (("sqlite", ONLY_ADD_SQLITE), ("postgresql", ONLY_ADD_POSTGRESQL)):
    for _statement in _statements:
        event.listen(
            EntryRow.__table__,
            "after_create",
            DDL(_statement).execute_if(dialect=_dialect),  # type: ignore[no-untyped-call]
        )


class BudgetRow(Base):
    __tablename__ = "cost_budgets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    scope: Mapped[str] = mapped_column(String(10))
    scope_id: Mapped[str] = mapped_column(String(200))
    spending: Mapped[str] = mapped_column(String(10))  # "" covers training and inference together
    period: Mapped[str] = mapped_column(String(10))
    limit_micros: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    when_reached: Mapped[str] = mapped_column(String(20))
    cheaper_model: Mapped[str | None] = mapped_column(String(300))
    switch_at_percent: Mapped[int] = mapped_column(Integer)
    lowered_below_spent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    changed_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (
        Index("uq_cost_budgets_owner", "scope", "scope_id", "spending", "period", unique=True),
    )


class SpentRow(Base):
    """A running sum for each budget and period, so that a check never reads the whole ledger."""

    __tablename__ = "cost_budget_spent"

    budget_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    period_start: Mapped[str] = mapped_column(String(10), primary_key=True)  # "2026-12" or "total"
    micros: Mapped[int] = mapped_column(BigInteger)
    picos: Mapped[int] = mapped_column(Integer)
    open_entries: Mapped[int] = mapped_column(Integer)
    alerted_percent: Mapped[int] = mapped_column(Integer, default=0)
    """The highest alert that was sent, so that each one is sent once."""


class ReservationRow(Base):
    """Money held for work under way."""

    __tablename__ = "cost_reservations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(300), unique=True)
    activity: Mapped[str] = mapped_column(String(20))
    project_id: Mapped[str | None] = mapped_column(String(64))
    line_id: Mapped[str | None] = mapped_column(String(64))
    job_id: Mapped[str | None] = mapped_column(String(200))
    agent_id: Mapped[str | None] = mapped_column(String(200))
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    amount_picos: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    freed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (
        Index(
            "ix_cost_reservations_held",
            "created_at",
            sqlite_where=text("freed_at IS NULL"),
            postgresql_where=text("freed_at IS NULL"),
        ),
    )
