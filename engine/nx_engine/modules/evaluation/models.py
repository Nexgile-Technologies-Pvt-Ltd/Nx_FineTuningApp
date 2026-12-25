"""The tables of the `evaluation` module. Other modules never read them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, UniqueConstraint, false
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
    kind: Mapped[str] = mapped_column(server_default="quality")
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
    """The same JSON of a blind case, encrypted. When both are NULL, the case is deleted: see
    deleting.py."""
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


class LineSettingsRow(Base):
    """What the user chose for a model line."""

    __tablename__ = "evaluation_line_settings"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    frontier_model_id: Mapped[str | None]
    frontier_prompt: Mapped[str | None]
    changed_at: Mapped[datetime]


class RunRow(Base):
    __tablename__ = "evaluation_runs"

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE"), index=True
    )
    test_set_version: Mapped[int]
    version_id: Mapped[str | None] = mapped_column(index=True)
    """The registered version that was tested, when it was one."""
    subject: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(index=True)
    included_blind: Mapped[bool]
    trigger: Mapped[str]
    idempotency_key: Mapped[str | None] = mapped_column(unique=True)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    cases_done: Mapped[int]
    cases_total: Mapped[int]
    failure_reason: Mapped[str | None]
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """The references, fixed at the start. A paused run goes on with the same ones."""
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """The finished `EvaluationRun`. It holds counts and never a text."""
    to_count_again: Mapped[bool] = mapped_column(server_default=false())
    """True while a new label of a person is not yet in the result."""


class AnswerRow(Base):
    """One answer of one model. It is used again while model, version and settings are the same."""

    __tablename__ = "evaluation_answers"

    id: Mapped[str] = mapped_column(primary_key=True)
    asked_key: Mapped[str]
    """A digest of everything that shapes an answer: model, prompt and settings."""
    case_id: Mapped[str] = mapped_column(ForeignKey("evaluation_cases.id", ondelete="CASCADE"))
    sample: Mapped[int]
    run_id: Mapped[str]
    """The run that asked. An error counts only in that run."""
    status: Mapped[str]
    body: Mapped[str | None]
    """JSON with the text, and the passages that the model got. NULL for a blind case, and for a
    deleted one."""
    sealed: Mapped[bytes | None]
    """The same for a blind case, encrypted: an answer often repeats the question."""
    problem: Mapped[str | None]
    """Why there is no answer, in words. Never any text of the case."""
    model_version: Mapped[str | None]
    asked_at: Mapped[datetime]
    duration_ms: Mapped[int | None]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cost_micros: Mapped[int | None]
    currency: Mapped[str | None]
    sample_data: Mapped[bool]

    __table_args__ = (Index("ix_evaluation_answers_asked", "asked_key", "case_id", "sample"),)


class GradeRow(Base):
    __tablename__ = "evaluation_grades"

    id: Mapped[str] = mapped_column(primary_key=True)
    answer_id: Mapped[str] = mapped_column(ForeignKey("evaluation_answers.id", ondelete="CASCADE"))
    grader_key: Mapped[str]
    """A digest of the grader's kind and settings, and of the judge behind it."""
    run_id: Mapped[str]
    status: Mapped[str]
    score: Mapped[float | None]
    body: Mapped[str | None]
    """JSON with the reason, the suggestion and the details. NULL for a blind case."""
    sealed: Mapped[bytes | None]
    judge_key: Mapped[str | None]
    judge_version: Mapped[str | None]
    """The version that the judge's provider reported."""
    graded_at: Mapped[datetime]

    __table_args__ = (
        Index("ix_evaluation_grades_answer", "answer_id", "grader_key"),
        Index("ix_evaluation_grades_judge", "judge_key", "id"),
    )


class RunCaseRow(Base):
    """What one side of a run did on one case. Enough for every total and every filter."""

    __tablename__ = "evaluation_run_cases"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_runs.id", ondelete="CASCADE"), primary_key=True
    )
    side: Mapped[str] = mapped_column(primary_key=True)
    """"subject", "frontier" or "live"."""
    case_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_cases.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int]
    status: Mapped[str]
    slice: Mapped[str]
    critical: Mapped[bool]
    blind: Mapped[bool]
    group: Mapped[str | None] = mapped_column("group_key")
    answers: Mapped[list[str]] = mapped_column(JSON)
    """The IDs of the answers, one for each repeat."""
    passed_answers: Mapped[int]
    disagree: Mapped[bool]
    """True when the graders did not agree on at least one answer."""
    reused: Mapped[bool]
    """True when every answer was stored before this run."""
    score: Mapped[float | None]
    not_passed_by: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    """The IDs of the graders that did not pass at least one answer."""

    __table_args__ = (Index("ix_evaluation_run_cases_order", "run_id", "side", "position"),)


class CaseNoteRow(Base):
    """What a person wrote about a case while looking at a run. Never about a hidden case."""

    __tablename__ = "evaluation_case_notes"

    id: Mapped[str] = mapped_column(primary_key=True)
    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(ForeignKey("evaluation_cases.id", ondelete="CASCADE"))
    case_key: Mapped[str] = mapped_column(index=True)
    """Stays the same when the case is corrected, so the note stays with it."""
    run_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"))
    kind: Mapped[str]
    text: Mapped[str]
    created_at: Mapped[datetime]


class LabelRow(Base):
    """An answer that a person should look at, and then what this person says about it."""

    __tablename__ = "evaluation_labels"

    id: Mapped[str] = mapped_column(primary_key=True)
    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE")
    )
    rule: Mapped[str]
    """A digest of the rule that the person applies. Graders with the same rule share labels."""
    answer_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_answers.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(ForeignKey("evaluation_cases.id", ondelete="CASCADE"))
    slice: Mapped[str]
    model_id: Mapped[str]
    """Who gave the answer. The person does not see it, so that no name can sway them."""
    run_id: Mapped[str]
    """The run that the answer was drawn from."""
    place: Mapped[int]
    passed: Mapped[bool | None]
    """NULL while nobody has looked."""
    reason: Mapped[str | None]
    by: Mapped[str | None] = mapped_column("labelled_by")
    labelled_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_evaluation_labels_order", "test_set_id", "rule", "place"),
        UniqueConstraint("rule", "answer_id"),
    )


class VerdictRow(Base):
    """What a judge says about a labelled answer, in one of the forms of `judges.Form`."""

    __tablename__ = "evaluation_judge_verdicts"

    label_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_labels.id", ondelete="CASCADE"), primary_key=True
    )
    judge_key: Mapped[str] = mapped_column(primary_key=True)
    """The model, the prompt and the settings of the judge."""
    judge_version: Mapped[str] = mapped_column(primary_key=True)
    """What the provider reported, or the digest of a local model."""
    form: Mapped[str] = mapped_column(primary_key=True)
    passed: Mapped[bool]
    reason: Mapped[str]
    at: Mapped[datetime]

    __table_args__ = (Index("ix_evaluation_judge_verdicts_judge", "judge_key", "at"),)


class JudgeCheckRow(Base):
    """One comparison of a judge with the labels. The numbers are counted when they are shown."""

    __tablename__ = "evaluation_judge_checks"

    id: Mapped[str] = mapped_column(primary_key=True)
    test_set_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_test_sets.id", ondelete="CASCADE"), index=True
    )
    judge_key: Mapped[str]
    grader: Mapped[dict[str, Any]] = mapped_column(JSON)
    project_id: Mapped[str | None]
    line_id: Mapped[str | None]
    state: Mapped[str] = mapped_column(index=True)
    problem: Mapped[str | None]
    done: Mapped[int]
    total: Mapped[int]
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class LeakTestRow(Base):
    """What a run about leaked training data tried and found (EVL-11). It has texts from the
    training data, so nothing here goes into a report by itself."""

    __tablename__ = "evaluation_leak_tests"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_runs.id", ondelete="CASCADE"), primary_key=True
    )
    line_id: Mapped[str] = mapped_column(index=True)
    version_id: Mapped[str] = mapped_column(index=True)
    tried: Mapped[dict[str, Any]] = mapped_column(JSON)
    found: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """NULL until the run has finished."""


class LeakExceptionRow(Base):
    """A text that the versions of a line may repeat, such as a law."""

    __tablename__ = "evaluation_leak_exceptions"

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    text: Mapped[str]
    reason: Mapped[str]
    created_at: Mapped[datetime]


class GraderPackageRow(Base):
    """One version of an own grader (EVL-14). It is never changed."""

    __tablename__ = "evaluation_grader_packages"
    __table_args__ = (UniqueConstraint("project_id", "name", "version"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    version: Mapped[str]
    title: Mapped[str]
    description: Mapped[str]
    digest: Mapped[str]
    code: Mapped[str]
    settings: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    examples: Mapped[int]
    content: Mapped[bytes | None] = mapped_column(deferred=True)
    """The ZIP file, which goes along with an exported test set. None for a package from before
    this column."""
    created_at: Mapped[datetime]


class PolicyRow(Base):
    """One version of the rules for a release. Version 1 has no row, because nobody made it."""

    __tablename__ = "evaluation_policies"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime]
    reason: Mapped[str]
    policy: Mapped[dict[str, Any]] = mapped_column(JSON)


class GateRow(Base):
    """One decision about a version. Decisions are never changed. The newest one counts."""

    __tablename__ = "evaluation_gates"

    id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    decided_at: Mapped[datetime]
    inputs: Mapped[str]
    """A digest of everything that the decision rests on. While it is the same, so is the
    decision."""
    status: Mapped[str]
    summary: Mapped[str]
    next_step: Mapped[str]
    rules: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    run_id: Mapped[str | None]
    safety_run_id: Mapped[str | None]
    general_run_id: Mapped[str | None]
    test_set_id: Mapped[str | None]
    test_set_version: Mapped[int | None]
    policy_version: Mapped[int]
