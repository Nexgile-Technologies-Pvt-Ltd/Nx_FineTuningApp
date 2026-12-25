"""The tables of the `security` module. No other module reads them."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

type Sessions = Callable[[], AbstractContextManager[Session]]
"""`with sessions() as session:` commits at the end of the block, and rolls back when an
error leaves it. `core.db.session` gives this."""


class UtcTime(TypeDecorator[datetime]):
    """Keeps UTC. SQLite has no time zones, so a plain column would lose them."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("a time needs a time zone")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


class SecretRow(Base):
    """The list of secrets. The values are in the store of the operating system."""

    __tablename__ = "security_secrets"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    screen_path: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(String(16))
    parts: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(UtcTime)


class EgressRuleRow(Base):
    """An address that the user allowed for one purpose."""

    __tablename__ = "security_egress_rules"
    __table_args__ = (UniqueConstraint("purpose", "host", "port"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(32))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    internal: Mapped[bool] = mapped_column(Boolean)
    note: Mapped[str] = mapped_column(Text)
    managed: Mapped[bool] = mapped_column(Boolean)
    added_at: Mapped[datetime] = mapped_column(UtcTime)


class ConnectionRow(Base):
    """One outgoing connection, or one that was refused. No path, query or content."""

    __tablename__ = "security_connections"
    __table_args__ = (
        Index("ix_security_connections_state", "state"),
        Index("ix_security_connections_host", "host", "purpose"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    """Ordered by time."""
    purpose: Mapped[str] = mapped_column(String(32))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    refusal: Mapped[str | None] = mapped_column(String(32))
    via_proxy: Mapped[bool] = mapped_column(Boolean)
    bytes_sent: Mapped[int] = mapped_column(BigInteger)
    bytes_received: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[datetime] = mapped_column(UtcTime)
    ended_at: Mapped[datetime | None] = mapped_column(UtcTime)


class SettingRow(Base):
    """A choice of the user, such as offline mode or the company's proxy."""

    __tablename__ = "security_settings"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
