"""The tables of the ``registry`` module. No other module reads them."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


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


class LineRow(Base):
    """One row for each model line. Every change of a line locks it first, so that two
    changes at once run one after the other, on PostgreSQL too."""

    __tablename__ = "registry_lines"

    line_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    last_number: Mapped[int] = mapped_column(Integer, default=0)


class VersionRow(Base):
    __tablename__ = "registry_versions"
    __table_args__ = (
        UniqueConstraint("line_id", "number", name="uq_registry_versions_number"),
        # The database itself refuses a second live or canary version of a line.
        Index(
            "uq_registry_versions_live",
            "line_id",
            unique=True,
            sqlite_where=text("status = 'live'"),
            postgresql_where=text("status = 'live'"),
        ),
        Index(
            "uq_registry_versions_canary",
            "line_id",
            unique=True,
            sqlite_where=text("status = 'canary'"),
            postgresql_where=text("status = 'canary'"),
        ),
        CheckConstraint("traffic_percent BETWEEN 0 AND 100", name="ck_registry_versions_traffic"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("registry_lines.line_id"), index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    number: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[str] = mapped_column(String(64), unique=True)
    content_digest: Mapped[str] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(32))
    base_model_id: Mapped[str] = mapped_column(Text, index=True)
    base_name: Mapped[str] = mapped_column(Text)
    base_revision: Mapped[str] = mapped_column(Text)
    base_digest: Mapped[str] = mapped_column(String(64))
    base_licence: Mapped[str] = mapped_column(Text)
    method: Mapped[str] = mapped_column(String(32))
    owner_name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    traffic_percent: Mapped[int] = mapped_column(Integer, default=0)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    registered_at: Mapped[datetime] = mapped_column(UtcTime)
    status_changed_at: Mapped[datetime] = mapped_column(UtcTime)
    trained_at: Mapped[datetime | None] = mapped_column(UtcTime)
    parent_version_id: Mapped[str | None] = mapped_column(String(64), index=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)
    teachers: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    precision: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    health: Mapped[str] = mapped_column(String(16))
    health_reason: Mapped[str | None] = mapped_column(Text)

    files: Mapped[list[FileRow]] = relationship(
        order_by="FileRow.position", cascade="all, delete-orphan", lazy="selectin"
    )
    datasets: Mapped[list[DatasetLinkRow]] = relationship(
        order_by="DatasetLinkRow.position", cascade="all, delete-orphan", lazy="selectin"
    )
    scores: Mapped[list[ScoreRow]] = relationship(
        order_by="ScoreRow.id", cascade="all, delete-orphan", lazy="selectin"
    )


class FileRow(Base):
    __tablename__ = "registry_files"

    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    role: Mapped[str] = mapped_column(String(32))


class DatasetLinkRow(Base):
    __tablename__ = "registry_version_datasets"

    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_version_id: Mapped[str] = mapped_column(String(64), index=True)
    digest: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(32))


class ScoreRow(Base):
    __tablename__ = "registry_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    evaluation_id: Mapped[str] = mapped_column(String(64), index=True)
    test_set_version_id: Mapped[str] = mapped_column(String(128))
    against: Mapped[str] = mapped_column(String(32))
    slice_name: Mapped[str | None] = mapped_column(Text)
    value: Mapped[float]
    low: Mapped[float]
    high: Mapped[float]
    cases: Mapped[int] = mapped_column(Integer)
    measured_at: Mapped[datetime] = mapped_column(UtcTime)


class StatusChangeRow(Base):
    """The history of each version. Rows are only ever added."""

    __tablename__ = "registry_status_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    line_id: Mapped[str] = mapped_column(String(64), index=True)
    before: Mapped[str] = mapped_column(String(32))
    after: Mapped[str] = mapped_column(String(32))
    traffic_before: Mapped[int] = mapped_column(Integer)
    traffic_after: Mapped[int] = mapped_column(Integer)
    actor_kind: Mapped[str] = mapped_column(String(16))
    actor_name: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(UtcTime)


class KeyRow(Base):
    """The public part of each key. The private part is only in the secret store."""

    __tablename__ = "registry_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    public_key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(Text)
    is_own: Mapped[bool]
    state: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(UtcTime)
    decided_at: Mapped[datetime | None] = mapped_column(UtcTime)
    decided_by: Mapped[str | None] = mapped_column(Text)


class SignatureRow(Base):
    """A signature of this workspace. The newest one of a version counts."""

    __tablename__ = "registry_signatures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("registry_keys.id"))
    source_key_id: Mapped[str | None] = mapped_column(String(64))
    signed_by: Mapped[str] = mapped_column(String(32))
    statement: Mapped[str] = mapped_column(Text)
    signature: Mapped[str] = mapped_column(String(128))
    reason: Mapped[str] = mapped_column(Text)
    signed_at: Mapped[datetime] = mapped_column(UtcTime)


class StatementRow(Base):
    """The signature that came with an import, kept as it was."""

    __tablename__ = "registry_received_statements"

    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), primary_key=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("registry_keys.id"), index=True)
    statement: Mapped[str] = mapped_column(Text)
    signature: Mapped[str] = mapped_column(String(128))
