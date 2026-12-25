"""Tables of `distill`. No other module may import this file."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `distill_`."""

    metadata = db.metadata_for("distill")
    type_annotation_map = db.TYPES | {
        dict[str, Any]: JSON(),
        list[dict[str, Any]]: JSON(),
        list[str]: JSON(),
    }


class PromptSetRow(Base):
    """The prompts of one or more runs. A set never changes."""

    __tablename__ = "distill_prompt_sets"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    source: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """Where the prompts come from: the name of the file, the dataset version or the passages."""
    digest: Mapped[str] = mapped_column(index=True)
    count: Mapped[int]
    found: Mapped[int]
    """How many there were before some were left out."""
    left_out: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """Reason to count."""
    problems: Mapped[list[str]] = mapped_column(default=list)
    """The first lines of a file that could not be read."""
    passage_in_prompt: Mapped[bool]
    created_at: Mapped[datetime]


class PromptRow(Base):
    __tablename__ = "distill_prompts"
    __table_args__ = (UniqueConstraint("set_id", "position"),)

    key: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    set_id: Mapped[str] = mapped_column(ForeignKey("distill_prompt_sets.id", ondelete="CASCADE"))
    position: Mapped[int]
    """Counted from 0, in the order of the source."""
    digest: Mapped[str]
    """Of the texts, without differences in case, spaces and punctuation."""
    messages: Mapped[list[dict[str, Any]]]
    category: Mapped[str | None]
    citations: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    tokens: Mapped[int]
    """A guess, for the estimate."""
    passage_tokens: Mapped[int]
    """Of the cited passages that are not part of the prompt."""


class RunRow(Base):
    """One distillation, from the test to the report."""

    __tablename__ = "distill_runs"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    run_file: Mapped[str]
    digest: Mapped[str] = mapped_column(index=True)
    teacher_id: Mapped[str]
    teacher_name: Mapped[str]
    student_id: Mapped[str]
    student_name: Mapped[str]
    prompt_set_id: Mapped[str] = mapped_column(
        ForeignKey("distill_prompt_sets.id", ondelete="RESTRICT"), index=True
    )
    test_set_id: Mapped[str | None]
    test_set_version: Mapped[int | None]
    teacher_test_id: Mapped[str | None]
    """The run of `evaluation` with the teacher."""
    student_test_id: Mapped[str | None]
    test_attempt: Mapped[int] = mapped_column(default=1, server_default="1")
    """Counted from 1. A new attempt makes new runs."""
    test_result: Mapped[dict[str, Any] | None]
    """A `DistilTestResult`. None until both have finished."""
    override_id: Mapped[str | None]
    """The decision of a person that let the run go on although the test said no."""
    target_id: Mapped[str]
    state: Mapped[str] = mapped_column(index=True)
    step: Mapped[str]
    code: Mapped[str | None]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    estimate: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """What the plan said when somebody confirmed it."""
    override_reason: Mapped[str | None]
    """Why the training may start although it probably does not fit."""
    dataset_version_id: Mapped[str | None]
    training_run_id: Mapped[str | None]
    sample: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class OverrideRow(Base):
    """A person who goes on although the test of teacher and student says no."""

    __tablename__ = "distill_overrides"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    run_id: Mapped[str]
    teacher_id: Mapped[str]
    student_id: Mapped[str]
    overrules: Mapped[str]
    approver: Mapped[str]
    kind: Mapped[str]
    reason: Mapped[str]
    created_at: Mapped[datetime]
    ends_on: Mapped[date]
    closed_at: Mapped[datetime | None]
    closed_because: Mapped[str | None]
