"""The tables of the `evaluation` module. Other modules never read them."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, LargeBinary, String, Text, TypeDecorator
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Utc(TypeDecorator[datetime]):
    """SQLite forgets the time zone, so put it back."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("A time without a time zone cannot be stored.")
        return None if value is None else value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class TestSetRow(Base):
    __tablename__ = "evaluation_test_sets"
    __test__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    line_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Utc)
    latest_version: Mapped[int]
    in_use_version: Mapped[int | None]


class TestSetVersionRow(Base):
    __tablename__ = "evaluation_test_set_versions"
    __test__ = False

    test_set_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(Utc)
    reason: Mapped[str] = mapped_column(Text)
    system_prompt: Mapped[str | None] = mapped_column(Text)
    graders: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    grader_rule: Mapped[str] = mapped_column(String(16))
    blind_run_limit: Mapped[int]
    open_cases: Mapped[int]
    blind_cases: Mapped[int]
    critical_cases: Mapped[int]
    slices: Mapped[dict[str, int]] = mapped_column(JSON)
    overlap: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """The last comparison with the training data: when, and how many cases overlap."""


class CaseRow(Base):
    __tablename__ = "evaluation_cases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(36))
    test_set_id: Mapped[str] = mapped_column(String(36))
    first_version: Mapped[int]
    last_version: Mapped[int | None]
    """None while the case is in the latest version."""
    position: Mapped[int]
    text: Mapped[str | None] = mapped_column(Text)
    """JSON of an open case. NULL for a blind one."""
    sealed: Mapped[bytes | None] = mapped_column(LargeBinary)
    """The same JSON of a blind case, encrypted."""
    search_text: Mapped[str | None] = mapped_column(Text)
    """NULL for a blind case, so that no search can find it."""
    fingerprint: Mapped[str] = mapped_column(String(64))
    slice: Mapped[str] = mapped_column(Text)
    importance: Mapped[str] = mapped_column(String(8))
    critical: Mapped[bool]
    blind: Mapped[bool]
    group: Mapped[str | None] = mapped_column("group_key", Text)
    origin: Mapped[str] = mapped_column(String(16))
    source_ref: Mapped[str | None] = mapped_column(Text)
    source_name: Mapped[str | None] = mapped_column(Text)
    licence: Mapped[str | None] = mapped_column(Text)
    ended_as: Mapped[str | None] = mapped_column(String(16))
    """Why the case is not in later versions: "corrected", "changed" or "removed"."""
    ended_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_evaluation_cases_order", "test_set_id", "position", "id"),
        Index("ix_evaluation_cases_key", "test_set_id", "key"),
        Index("ix_evaluation_cases_fingerprint", "test_set_id", "fingerprint"),
    )


class BlindUseRow(Base):
    __tablename__ = "evaluation_blind_uses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    test_set_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int]
    kind: Mapped[str] = mapped_column(String(8))
    at: Mapped[datetime] = mapped_column(Utc)
    reason: Mapped[str] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(String(36))
    counted: Mapped[bool]


class KeyRow(Base):
    """The key for blind cases. It lies in the workspace, which is encrypted as a whole,
    so that a restored or moved workspace can still read its blind cases."""

    __tablename__ = "evaluation_keys"

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[bytes] = mapped_column(LargeBinary)
