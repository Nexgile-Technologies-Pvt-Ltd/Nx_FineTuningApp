"""Tables of `distill`. No other module may import this file."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import JSON, BigInteger, ForeignKey, Index, Integer, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.contracts.distill import ON_POLICY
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
    taken_out: Mapped[int] = mapped_column(default=0, server_default="0")
    """So many prompts lost their text, because a document or a person was removed."""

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
    taken_out: Mapped[bool] = mapped_column(default=False, server_default=sa.false())


class RunRow(Base):
    """One distillation, from the test to the report."""

    __tablename__ = "distill_runs"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    method: Mapped[str] = mapped_column(default="written_answers", server_default="written_answers")
    """The one of the run file, for lists."""
    run_file: Mapped[str]
    digest: Mapped[str] = mapped_column(index=True)
    teacher_id: Mapped[str]
    teacher_name: Mapped[str]
    student_id: Mapped[str]
    student_name: Mapped[str]
    prompt_set_id: Mapped[str] = mapped_column(
        ForeignKey("distill_prompt_sets.id", ondelete="RESTRICT"), index=True
    )
    teachers: Mapped[list[dict[str, Any]] | None]
    """A `several.TeacherOfRun` for each one, when there are several. `teacher_id` is then the one
    for everything that no line of the table names, and `teacher_name` has all of the names."""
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
    job_id: Mapped[str | None] = mapped_column(index=True)
    """The job that works for the present step. None when it has none, or has none yet."""
    gate_id: Mapped[str | None]
    """The question to a person that the run waits for."""
    accept_rejected: Mapped[bool] = mapped_column(default=False, server_default=sa.false())
    """Somebody has seen that more than half of the answers were rejected, and went on."""
    rows_added: Mapped[dict[str, Any] | None]
    """A `dataset.RowsAdded`. None until the draft has all of its rows."""
    contradictions: Mapped[list[dict[str, Any]] | None]
    """Places of prompts that are nearly the same, and whose teachers say different things: a
    `contradictions.Contradiction` for each. None until the draft has all of its rows."""
    dataset_version_id: Mapped[str | None]
    training_run_id: Mapped[str | None]
    version_id: Mapped[str | None]
    """What the student became in the registry."""
    final_test_id: Mapped[str | None]
    """The run of `evaluation` with the distilled student."""
    final_attempt: Mapped[int] = mapped_column(default=1, server_default="1")
    ordinary_run_id: Mapped[str | None]
    """The training of the ordinary fine-tune."""
    ordinary_version_id: Mapped[str | None]
    ordinary_test_id: Mapped[str | None]
    ordinary_end: Mapped[dict[str, Any] | None]
    """Why there is no result of it: a `teacher.Stopped`."""
    general_test_id: Mapped[str | None]
    """The run of `evaluation` about general skills, of the distilled student and of the model
    before any tuning."""
    general_end: Mapped[dict[str, Any] | None]
    """Why there is no result of it: a `teacher.Stopped`."""
    repairs_run_id: Mapped[str | None] = mapped_column(index=True)
    """The earlier distillation whose student wins back general skills here. The tests of teacher
    and student are then the ones of before the first and before this training."""
    general_before_id: Mapped[str | None]
    """The run of `evaluation` about general skills of the version that is repaired."""
    report: Mapped[dict[str, Any] | None]
    """A `DistilReport`, or a `DistilRepairReport` when `repairs_run_id` is set. None until
    everything has been tested."""
    sample: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]

    @property
    def is_on_policy(self) -> bool:
        return self.method == ON_POLICY


class AnswerRow(Base):
    """One answer that the teacher was asked for, and what became of it."""

    __tablename__ = "distill_answers"
    __table_args__ = (
        UniqueConstraint("run_id", "place", "sample"),
        Index("ix_distill_answers_run_id_why", "run_id", "why"),
    )

    key: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    run_id: Mapped[str] = mapped_column(ForeignKey("distill_runs.id", ondelete="CASCADE"))
    place: Mapped[int]
    """The position of its prompt in the set."""
    sample: Mapped[int]
    """Counted from 0."""
    why: Mapped[str | None]
    """A `WhyRejected`. None while the answer is kept."""
    detail: Mapped[str | None]
    text: Mapped[str]
    reasoning: Mapped[str | None]
    characters: Mapped[int]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_micros: Mapped[int | None]
    currency: Mapped[str | None]
    from_cache: Mapped[bool]
    written_with: Mapped[dict[str, Any] | None]
    """A `TeacherRecord`: the model, its terms and the version of our own instructions."""
    position: Mapped[int | None]
    """Of its row in the dataset version."""
    answered_at: Mapped[datetime]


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
