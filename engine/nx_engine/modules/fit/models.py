"""Tables of `fit`. No other module may import this file."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, ForeignKey, Index, Integer, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `fit_`."""

    metadata = db.metadata_for("fit")
    type_annotation_map = db.TYPES


class UsageImportRow(Base):
    """One import of one file. It stays on the record when its numbers are removed."""

    __tablename__ = "fit_usage_imports"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    file_name: Mapped[str]
    size: Mapped[int]
    sha256: Mapped[str | None]
    """Of the bytes that were read. Known when the last line was read."""
    state: Mapped[str]
    engine_run: Mapped[str]
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    bytes_read: Mapped[int] = mapped_column(default=0)
    lines_read: Mapped[int] = mapped_column(default=0)
    mapping: Mapped[dict[str, Any]] = mapped_column(JSON)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    other_import: Mapped[str | None]
    """The import that already holds this file, or the one that took the place of this one."""

    __table_args__ = (
        # the same file counts once in a project
        Index(
            "uq_fit_usage_imports_file",
            "project_id",
            "sha256",
            unique=True,
            sqlite_where=text("state = 'done'"),
            postgresql_where=text("state = 'done'"),
        ),
    )


class UsageRow(Base):
    """The use of one day, task, agent and model from one file. No prompt is ever kept here."""

    __tablename__ = "fit_usage_rows"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    import_id: Mapped[str] = mapped_column(ForeignKey("fit_usage_imports.id"), index=True)
    project_id: Mapped[str]
    day: Mapped[date]
    task: Mapped[str]
    agent: Mapped[str]
    model: Mapped[str]
    lines: Mapped[int]
    first_line: Mapped[int]
    last_line: Mapped[int]

    requests: Mapped[int]
    lines_without_requests: Mapped[int]
    input_tokens: Mapped[int | None]  # with the cached ones. None: the file does not say
    cached_tokens: Mapped[int]
    cache_write_tokens: Mapped[int]
    output_tokens: Mapped[int | None]
    output_assumed: Mapped[bool]

    spend_basis: Mapped[str]
    spend_micros: Mapped[int | None]
    spend_picos: Mapped[int | None]
    currency: Mapped[str | None]
    spend_why: Mapped[str]
    """Why the spend is estimated or unknown."""
    price_id: Mapped[str | None]

    __table_args__ = (Index("ix_fit_usage_rows_project_day", "project_id", "day"),)


class UsageMappingRow(Base):
    """A saved answer to "which column means what". It belongs to a project, because the names of columns
    can tell something about it."""

    __tablename__ = "fit_usage_mappings"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str | None]
    """Empty for those that were saved before each project had its own."""
    name: Mapped[str]
    mapping: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime]
    used_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("project_id", "name"),
        {"info": {"projects": "project_id"}},
    )


class UsageModelRow(Base):
    """The price behind a model name that the price book does not know."""

    __tablename__ = "fit_usage_models"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    item: Mapped[str]
    path: Mapped[str]
    changed_at: Mapped[datetime]


class EstimateRow(Base):
    """One saved estimate for a model line. It never changes, and it is never overwritten."""

    __tablename__ = "fit_estimates"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    created_at: Mapped[datetime]
    outcome: Mapped[str]
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)

    __table_args__ = (Index("ix_fit_estimates_line", "line_id", "id"),)


class OverrideRow(Base):
    """A named person overruled a "no" (FIT-12). An ended or closed one stays on the record."""

    __tablename__ = "fit_overrides"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    verdict_id: Mapped[str | None]
    estimate_id: Mapped[str | None]
    overrules: Mapped[str]
    """The verdict that it goes against. It does not count against another one."""
    approver: Mapped[str]
    kind: Mapped[str]
    reason: Mapped[str]
    created_at: Mapped[datetime]
    ends_on: Mapped[date]
    closed_at: Mapped[datetime | None]
    closed_because: Mapped[str | None]

    __table_args__ = (Index("ix_fit_overrides_line", "line_id", "id"),)


class PromptRow(Base):
    """One version of the prompt of a model line. A change makes a new version."""

    __tablename__ = "fit_prompts"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    number: Mapped[int]
    source: Mapped[str]
    text: Mapped[str]
    note: Mapped[str]
    based_on: Mapped[str | None]
    created_at: Mapped[datetime]

    __table_args__ = (Index("uq_fit_prompts_number", "line_id", "number", unique=True),)


class ComparisonRow(Base):
    """One test of the cheaper options. The results stay with the evaluation runs."""

    __tablename__ = "fit_comparisons"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    created_at: Mapped[datetime]
    test_set_id: Mapped[str]
    test_set_name: Mapped[str]
    test_set_version: Mapped[int]
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    """Each option with its model, its prompt and its run, or why it was not tested."""
    cancelled_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_fit_comparisons_line", "line_id", "id"),)


class ProbeRow(Base):
    """One probe of what a base model knows about the questions of a dataset version."""

    __tablename__ = "fit_probes"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    dataset_version_id: Mapped[str]
    dataset_name: Mapped[str]
    model_id: Mapped[str]
    model_name: Mapped[str]
    test_set_id: Mapped[str]
    test_set_name: Mapped[str]
    test_set_version: Mapped[int]
    answers: Mapped[int]
    """How often each question is asked."""
    state: Mapped[str]
    started_at: Mapped[datetime]
    started_by: Mapped[str]
    ended_at: Mapped[datetime | None]
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    rows_in_version: Mapped[int]
    can_ask: Mapped[int]
    """Training rows that are a question with an answer. The sample is drawn from these."""
    left_out: Mapped[dict[str, int]] = mapped_column(JSON)
    """Why the other rows cannot be asked, and how many."""

    __table_args__ = (Index("ix_fit_probes_line", "line_id", "id"),)


class ProbeRowRow(Base):
    """One row of a sample. The question stays in the dataset, and only the answers of the model are here."""

    __tablename__ = "fit_probe_rows"

    probe_id: Mapped[str] = mapped_column(
        ForeignKey("fit_probes.id", ondelete="CASCADE"), primary_key=True
    )
    place: Mapped[int] = mapped_column(primary_key=True)
    """The order in which the rows are asked."""
    position: Mapped[int]
    """In the dataset version."""
    row_id: Mapped[str]
    outcome: Mapped[str | None]
    """The group. Empty until the row was asked."""
    answers: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class ProbeMarkRow(Base):
    """New facts do not matter for this model line, and why. The activity log keeps the earlier ones."""

    __tablename__ = "fit_probe_marks"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    reason: Mapped[str]
    marked_by: Mapped[str]
    marked_at: Mapped[datetime]


class VerdictRow(Base):
    """One answer of the fit check, with everything that it rests on. It never changes."""

    __tablename__ = "fit_verdicts"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    decided_at: Mapped[datetime]
    rules_version: Mapped[str]
    verdict: Mapped[str]
    headline: Mapped[str]
    facts: Mapped[dict[str, Any]] = mapped_column(JSON)
    limits: Mapped[dict[str, Any]] = mapped_column(JSON)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    decided_by: Mapped[str]
    """The name of the rule."""
    next_step: Mapped[dict[str, Any]] = mapped_column(JSON)
    missing: Mapped[list[str]] = mapped_column(JSON)
    warnings: Mapped[list[str]] = mapped_column(JSON)
    scores: Mapped[list[dict[str, Any]]] = mapped_column(JSON)

    __table_args__ = (Index("ix_fit_verdicts_line", "line_id", "id"),)


class LimitsRow(Base):
    """The limits of the rules that a project has set. Without a row, the usual ones count."""

    __tablename__ = "fit_limits"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    usable_examples: Mapped[int]
    test_cases: Mapped[int]
    reason: Mapped[str]
    changed_at: Mapped[datetime]


class BaselineRow(Base):
    """What the work cost before a tuned model took it over. A trigger in the database refuses every
    change of a row. It goes only together with its model line."""

    __tablename__ = "fit_baselines"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    number: Mapped[int]
    frozen_at: Mapped[datetime]
    frozen_by: Mapped[str]
    reason: Mapped[str]
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    """A `FitBaselineContent`."""

    __table_args__ = (UniqueConstraint("line_id", "number"),)


class CheckRow(Base):
    """One time that the app worked out the answer of a line again."""

    __tablename__ = "fit_checks"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    checked_at: Mapped[datetime]
    by_hand: Mapped[bool]
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    """What had changed by more than the limit. Empty for a check by hand without a change."""
    because: Mapped[str | None]
    """What another part of the app had found. It asked for this check."""
    volume_note: Mapped[str]
    problem: Mapped[str | None]
    """Why there is no new answer."""
    answer_before: Mapped[str]
    answer: Mapped[str]
    verdict_before_id: Mapped[str]
    verdict_id: Mapped[str | None]
    estimate_id: Mapped[str | None]
    advice: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    """Whether to go on with the tuned model. Empty when none is live."""
    seen_at: Mapped[datetime | None]
    seen_by: Mapped[str | None]
    note: Mapped[str]

    __table_args__ = (Index("ix_fit_checks_line", "line_id", "id"),)


class ReviewRow(Base):
    """Whether an answer was right, worked out once after its check date (FIT-15)."""

    __tablename__ = "fit_reviews"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    verdict_id: Mapped[str] = mapped_column(unique=True)
    """The first answer of the case."""
    rules_version: Mapped[str]
    checked_at: Mapped[datetime]
    group: Mapped[str] = mapped_column("case_group")
    outcome: Mapped[str]
    reason: Mapped[str]
    expected: Mapped[dict[str, Any]] = mapped_column(JSON)
    """A `FitReviewExpected`."""
    measured: Mapped[dict[str, Any]] = mapped_column(JSON)
    """A `FitReviewMeasured`."""


class WatchRow(Base):
    """When the answers of a project are worked out again. Without a row, the usual limit counts."""

    __tablename__ = "fit_watch"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    change_percent: Mapped[int]
    changed_at: Mapped[datetime]
