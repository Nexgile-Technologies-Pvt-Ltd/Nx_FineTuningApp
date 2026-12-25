"""Tables of `curation`. No other module may import this file.

No table holds a found value. Finds are stored as positions in the original text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `curation_`."""

    metadata = db.metadata_for("curation")
    type_annotation_map = db.TYPES


class RunRow(Base):
    """One piece of slow work, such as checking all documents of a project."""

    __tablename__ = "curation_runs"
    __table_args__ = (sa.Index(None, "project_id", "kind"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    kind: Mapped[str]
    state: Mapped[str]
    done: Mapped[int] = mapped_column(default=0)
    total: Mapped[int] = mapped_column(default=0)
    #: Counts for the user, such as how many documents are on hold.
    result: Mapped[dict[str, Any]] = mapped_column(sa.JSON, default=dict)
    error: Mapped[str | None]
    error_next_step: Mapped[str | None]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]


class PrivacyRulesRow(Base):
    """One version of the privacy rules of a project. Rows never change."""

    __tablename__ = "curation_privacy_rules"
    __table_args__ = (sa.UniqueConstraint("project_id", "number"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: Counts up from 1. The highest number holds.
    number: Mapped[int]
    #: Digest over the rules, see `PrivacyRules.version`.
    version: Mapped[str]
    rules: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class ScreeningRow(Base):
    """What the rules found in one version of one document."""

    __tablename__ = "curation_screenings"
    __table_args__ = (
        sa.UniqueConstraint("document_id", "document_version", "rules_version"),
        sa.Index(None, "project_id", "current", "status"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    rules_version: Mapped[str]
    #: The newest result for this document. Older ones stay for older chunk sets.
    current: Mapped[bool] = mapped_column(default=True)
    #: `nothing_found`, `redacted`, `held` or `released`.
    status: Mapped[str]
    #: `release` or `hold`, when a person decided about this result.
    decision: Mapped[str | None]
    #: Why the document waits or waited: types, or `unsupported_language`.
    hold_reasons: Mapped[list[str]] = mapped_column(sa.JSON)
    #: `[start, end, type, rule]` for each find, in the original text.
    findings: Mapped[list[list[Any]]] = mapped_column(sa.JSON)
    #: Finds by type, in the text and in the file name.
    counts: Mapped[dict[str, int]] = mapped_column(sa.JSON)
    languages: Mapped[list[str]] = mapped_column(sa.JSON)
    unchecked_languages: Mapped[list[str]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class PrivacyDecisionRow(Base):
    """A person released a document or held it back. The newest one counts."""

    __tablename__ = "curation_privacy_decisions"
    __table_args__ = (sa.Index(None, "document_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: `release` or `hold`.
    decision: Mapped[str]
    #: The reasons that the person saw. A new reason needs a new decision.
    hold_reasons: Mapped[list[str]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class SampleRow(Base):
    """A part of a document in which a person marks every value by hand."""

    __tablename__ = "curation_samples"
    __table_args__ = (sa.Index(None, "project_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: The part of the original text to mark.
    start: Mapped[int]
    end: Mapped[int]
    language: Mapped[str]
    #: `[start, end, type]` for each mark, in the original text.
    marks: Mapped[list[list[Any]]] = mapped_column(sa.JSON, default=list)
    #: Set when the person said that every value is marked. Only then it counts.
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class MeasurementRow(Base):
    """How much the rules missed on the marked sample."""

    __tablename__ = "curation_measurements"
    __table_args__ = (sa.Index(None, "project_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    rules_version: Mapped[str]
    report: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]
