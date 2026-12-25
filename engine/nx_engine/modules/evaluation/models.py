"""The tables of the `evaluation` module. Other modules never read them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    metadata = db.metadata_for("evaluation")
    type_annotation_map = db.TYPES


class TestSetRow(Base):
    __tablename__ = "evaluation_test_sets"
    __test__ = False

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    created_at: Mapped[datetime]
    latest_version: Mapped[int]
    in_use_version: Mapped[int | None]


class TestSetVersionRow(Base):
    __tablename__ = "evaluation_test_set_versions"
    __test__ = False

    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime]
    reason: Mapped[str]
    system_prompt: Mapped[str | None]
    graders: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    grader_rule: Mapped[str]
    blind_run_limit: Mapped[int]
    open_cases: Mapped[int]
    blind_cases: Mapped[int]
    critical_cases: Mapped[int]
    slices: Mapped[dict[str, int]] = mapped_column(JSON)
    overlap: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """The last comparison with the training data: when, and how many cases overlap."""


class CaseRow(Base):
    __tablename__ = "evaluation_cases"

    id: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str]
    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE")
    )
    first_version: Mapped[int]
    last_version: Mapped[int | None]
    """None while the case is in the latest version."""
    position: Mapped[int]
    text: Mapped[str | None]
    """JSON of an open case. NULL for a blind one."""
    sealed: Mapped[bytes | None]
    """The same JSON of a blind case, encrypted."""
    search_text: Mapped[str | None]
    """NULL for a blind case, so that no search can find it."""
    fingerprint: Mapped[str]
    slice: Mapped[str]
    importance: Mapped[str]
    critical: Mapped[bool]
    blind: Mapped[bool]
    group: Mapped[str | None] = mapped_column("group_key")
    origin: Mapped[str]
    source_ref: Mapped[str | None]
    source_name: Mapped[str | None]
    licence: Mapped[str | None]
    ended_as: Mapped[str | None]
    """Why the case is not in later versions: "corrected", "changed" or "removed"."""
    ended_reason: Mapped[str | None]

    __table_args__ = (
        Index("ix_evaluation_cases_order", "test_set_id", "position", "id"),
        Index("ix_evaluation_cases_key", "test_set_id", "key"),
        Index("ix_evaluation_cases_fingerprint", "test_set_id", "fingerprint"),
    )


class BlindUseRow(Base):
    __tablename__ = "evaluation_blind_uses"

    id: Mapped[str] = mapped_column(primary_key=True)
    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int]
    kind: Mapped[str]
    at: Mapped[datetime]
    reason: Mapped[str]
    run_id: Mapped[str | None]
    counted: Mapped[bool]


class KeyRow(Base):
    """The key for blind cases. It lies in the workspace, which is encrypted as a whole,
    so that a restored or moved workspace can still read its blind cases."""

    __tablename__ = "evaluation_keys"

    name: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[bytes]
