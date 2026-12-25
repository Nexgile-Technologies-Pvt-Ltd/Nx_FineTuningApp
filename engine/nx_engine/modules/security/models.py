"""Tables of `security`. No other module may import this file."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from sqlalchemy import Index, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from nx_engine.core import db


class Sessions(Protocol):
    """Where the services read and write. `core.db` itself fits, and so does one `Database`."""

    def session(self) -> AbstractContextManager[Session]:
        """Read and write. Commits at the end of the block, rolls back when it raises."""
        ...

    def read_session(self) -> AbstractContextManager[Session]: ...


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `security_`."""

    metadata = db.metadata_for("security")
    type_annotation_map = db.TYPES


class AuditRow(Base):
    """One entry of the activity log. Triggers refuse to change or delete it."""

    __tablename__ = "security_audit_entries"
    __table_args__ = (
        Index(None, "action"),
        Index(None, "category"),
        Index(None, "object_type", "object_id"),
        Index(None, "project_id"),
    )

    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    id: Mapped[str] = mapped_column(unique=True)
    at: Mapped[datetime]
    actor_kind: Mapped[str]
    actor_name: Mapped[str]
    action: Mapped[str]
    category: Mapped[str]
    object_type: Mapped[str]
    object_id: Mapped[str]
    project_id: Mapped[str | None]
    result: Mapped[str]
    details: Mapped[str]
    """JSON, exactly as it went into the digest."""
    previous_digest: Mapped[str]
    digest: Mapped[str]


class AuditHeadRow(Base):
    """The number and the digest of the last entry. Without it, nobody would see that the
    newest entries are missing. The first migration adds the only row."""

    __tablename__ = "security_audit_head"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    number: Mapped[int]
    digest: Mapped[str]


class SecretRow(Base):
    """The list of secrets. The values are in the store of the operating system."""

    __tablename__ = "security_secrets"

    name: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    screen_path: Mapped[str | None]
    version: Mapped[str | None]
    parts: Mapped[int]
    updated_at: Mapped[datetime]


class EgressRuleRow(Base):
    """An address that the user allowed for one purpose."""

    __tablename__ = "security_egress_rules"
    __table_args__ = (UniqueConstraint("purpose", "host", "port"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str]
    host: Mapped[str]
    port: Mapped[int]
    internal: Mapped[bool]
    note: Mapped[str]
    managed: Mapped[bool]
    added_at: Mapped[datetime]


class ConnectionRow(Base):
    """One outgoing connection, or one that was refused. No path, query or content."""

    __tablename__ = "security_connections"
    __table_args__ = (Index(None, "state"), Index(None, "host", "purpose"))

    id: Mapped[str] = mapped_column(primary_key=True)
    """Ordered by time."""
    purpose: Mapped[str]
    host: Mapped[str]
    port: Mapped[int]
    state: Mapped[str]
    refusal: Mapped[str | None]
    via_proxy: Mapped[bool]
    bytes_sent: Mapped[int]
    bytes_received: Mapped[int]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class SettingRow(Base):
    """A choice of the user, such as offline mode or the company's proxy."""

    __tablename__ = "security_settings"

    name: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]
