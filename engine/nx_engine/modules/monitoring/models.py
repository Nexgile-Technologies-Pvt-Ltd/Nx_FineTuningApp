"""Tables of `monitoring`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

type Json = list[dict[str, Any]]


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `monitoring_`."""

    metadata = db.metadata_for("monitoring")
    type_annotation_map = db.TYPES


class ScheduleRow(Base):
    """One for each model line that ever had a live version."""

    __tablename__ = "monitoring_schedules"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)
    next_at: Mapped[datetime | None]
    """None while the checks are off, or while no version is live."""


class CheckRow(Base):
    __tablename__ = "monitoring_checks"
    __table_args__ = (
        Index("ix_monitoring_checks_line_id_id", "line_id", "id"),
        # Only one check for a version waits or runs.
        Index(
            "uq_monitoring_checks_open",
            "version_id",
            unique=True,
            sqlite_where=text("state IN ('waiting', 'running')"),
            postgresql_where=text("state IN ('waiting', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]
    version_id: Mapped[str]
    version_name: Mapped[str]
    state: Mapped[str] = mapped_column(index=True)
    by_hand: Mapped[bool]
    due_at: Mapped[datetime]
    is_late: Mapped[bool]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    run_id: Mapped[str | None]
    test_set_id: Mapped[str | None]
    test_set_version: Mapped[int | None]
    parts: Mapped[Json] = mapped_column(JSON, default=list)
    findings: Mapped[Json] = mapped_column(JSON, default=list)
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    start_kind: Mapped[str | None]
    is_start: Mapped[bool] = mapped_column(default=False)
    worked_seconds: Mapped[int] = mapped_column(default=0)
    """Without the time in which the computer slept."""
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)


class StartRow(Base):
    """The result that the checks of a version on one version of a test set are compared with."""

    __tablename__ = "monitoring_starts"
    __table_args__ = (UniqueConstraint("version_id", "test_set_id", "test_set_version"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    version_id: Mapped[str]
    test_set_id: Mapped[str]
    test_set_version: Mapped[int]
    kind: Mapped[str]
    run_id: Mapped[str]
    parts: Mapped[Json] = mapped_column(JSON)
    made_at: Mapped[datetime]


class AlertRow(Base):
    __tablename__ = "monitoring_alerts"
    __table_args__ = (
        # The same problem has one open alert, with a count.
        Index(
            "uq_monitoring_alerts_open",
            "subject",
            "kind",
            unique=True,
            sqlite_where=text("closed_at IS NULL"),
            postgresql_where=text("closed_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    subject: Mapped[str]
    """The ID of the version, or a fixed name for the whole workspace."""
    kind: Mapped[str]
    line_id: Mapped[str | None] = mapped_column(index=True)
    version_id: Mapped[str | None]
    check_id: Mapped[str | None]
    title: Mapped[str]
    detail: Mapped[str]
    next_step: Mapped[str]
    findings: Mapped[Json] = mapped_column(JSON, default=list)
    count: Mapped[int]
    first_at: Mapped[datetime]
    last_at: Mapped[datetime]
    shown_at: Mapped[datetime | None]
    """When the operating system showed it. None again when something new was found."""
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[str | None]
    close_reason: Mapped[str | None]


class RoundRow(Base):
    """The checks of the whole workspace, such as the one of all links."""

    __tablename__ = "monitoring_rounds"

    name: Mapped[str] = mapped_column(primary_key=True)
    next_at: Mapped[datetime]
    last_at: Mapped[datetime | None]


# Live traffic (MON-3). No table here holds a text of a user or of a model.


class TrafficRow(Base):
    """One for each model line whose traffic was read."""

    __tablename__ = "monitoring_traffic"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)
    read_until: Mapped[datetime | None]
    """The first day whose requests were not counted yet."""
    drawn_until: Mapped[datetime | None]
    """The first day of which no answers were drawn yet."""


class TrafficDayRow(Base):
    """What the requests of one day looked like, as counts."""

    __tablename__ = "monitoring_traffic_days"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[datetime] = mapped_column(primary_key=True)
    requests: Mapped[int]
    questions: Mapped[int]
    counts: Mapped[dict[str, Any]] = mapped_column(JSON)


class LiveSampleRow(Base):
    """One live answer that was drawn. It names the stored trace, and never quotes it."""

    __tablename__ = "monitoring_live_samples"
    __table_args__ = (
        UniqueConstraint("line_id", "trace_id"),
        Index("ix_monitoring_live_samples_line_id_day", "line_id", "day"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]
    version_id: Mapped[str]
    trace_id: Mapped[str]
    task: Mapped[str | None]
    day: Mapped[datetime]
    result: Mapped[str]
    """`waiting`, `good`, `bad`, `not_scored`, or `gone` when the trace may not be read any more."""
    reference_key: Mapped[str | None]
    reference_name: Mapped[str | None]
    judge_key: Mapped[str | None]
    judge_name: Mapped[str | None]
    scored_at: Mapped[datetime | None]


class TrafficStartRow(Base):
    """What later days are compared with. The newest one that has not ended counts."""

    __tablename__ = "monitoring_traffic_starts"
    __table_args__ = (
        Index(
            "uq_monitoring_traffic_starts_open",
            "line_id",
            "kind",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]
    kind: Mapped[str]
    since: Mapped[datetime]
    """While it is being measured: no day before this one counts."""
    until: Mapped[datetime | None]
    """None while it is being measured."""
    size: Mapped[int]
    good: Mapped[int]
    counts: Mapped[dict[str, Any]] = mapped_column(JSON)
    questions: Mapped[int]
    version_id: Mapped[str | None]
    version_name: Mapped[str | None]
    reference_key: Mapped[str | None]
    reference_name: Mapped[str | None]
    judge_key: Mapped[str | None]
    judge_name: Mapped[str | None]
    reason: Mapped[str]
    ended_at: Mapped[datetime | None]


class TrafficPointRow(Base):
    __tablename__ = "monitoring_traffic_points"
    __table_args__ = (UniqueConstraint("line_id", "kind", "version_id", "until"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]
    kind: Mapped[str]
    version_id: Mapped[str]
    """Empty for the inputs, which belong to the whole model line."""
    until: Mapped[datetime]
    point: Mapped[dict[str, Any]] = mapped_column(JSON)


class ExpectedRow(Base):
    """A change of the inputs that somebody expects, such as a campaign."""

    __tablename__ = "monitoring_expected_changes"

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    kinds: Mapped[list[str]] = mapped_column(JSON)
    reason: Mapped[str]
    set_at: Mapped[datetime]
    set_by: Mapped[str]
    until: Mapped[datetime]


# The way back (MON-6)


class StepBackRulesRow(Base):
    """Only for a model line whose rules somebody changed."""

    __tablename__ = "monitoring_step_back_rules"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)


class StepBackRow(Base):
    """From the first failure to the moment at which a person looked at it."""

    __tablename__ = "monitoring_step_backs"
    __table_args__ = (
        # While one is open, the app only steps further back.
        Index(
            "uq_monitoring_step_backs_open",
            "line_id",
            unique=True,
            sqlite_where=text("closed_at IS NULL"),
            postgresql_where=text("closed_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    state: Mapped[str]
    live_version_id: Mapped[str | None]
    """The one that is live as far as the app did it. Another one was released by a person."""
    opened_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[str | None]
    close_reason: Mapped[str | None]


class BackStepRow(Base):
    """Stored before the step is taken, so that a crash in between loses nothing."""

    __tablename__ = "monitoring_back_steps"

    id: Mapped[str] = mapped_column(primary_key=True)
    step_back_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    version_id: Mapped[str]
    version_name: Mapped[str]
    rule: Mapped[str]
    reason: Mapped[str]
    cause: Mapped[str]
    cause_detail: Mapped[str]
    way: Mapped[str]
    to_name: Mapped[str]
    to_version_id: Mapped[str | None]
    to_model_ids: Mapped[list[str]] = mapped_column(JSON)
    """The models that answer while the version is held back."""
    passed_over: Mapped[str | None]
    state: Mapped[str]
    problem: Mapped[str | None]
    switch_id: Mapped[str | None]
    """The switch in ``serving``."""
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


# Refreshes (MON-4, MON-5, MON-8)


class RefreshLineRow(Base):
    """What the app remembers about the documents behind the live version of a model line."""

    __tablename__ = "monitoring_refresh_lines"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    settings: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """None until somebody changes a rule."""
    allowed_by: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """Who let its candidates go live without a question."""
    handled: Mapped[dict[str, str]] = mapped_column(JSON)
    """The changes that a refresh has dealt with already, by document."""
    handled_check: Mapped[str | None]
    changed_since: Mapped[datetime | None]
    changed_count: Mapped[int]
    looked_at: Mapped[datetime | None]


class RefreshRow(Base):
    """Each thing that a refresh has started is stored here before the next look at it."""

    __tablename__ = "monitoring_refreshes"
    __table_args__ = (
        Index(
            "uq_monitoring_refreshes_open",
            "line_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    project_id: Mapped[str]
    trigger: Mapped[str]
    trigger_detail: Mapped[str]
    started_by: Mapped[dict[str, Any]] = mapped_column(JSON)
    from_version_id: Mapped[str]
    from_version_name: Mapped[str]
    from_the_start: Mapped[bool]
    """Somebody asked for a training from the base model."""
    without: Mapped[list[str]] = mapped_column(JSON)
    """Documents whose rows are left out."""
    without_rows: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    """The digests of more rows that a removal takes out, such as those with the name of a person."""
    keep_percent: Mapped[int]
    state: Mapped[str]
    step: Mapped[str]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    screen_path: Mapped[str | None]
    can_go_on: Mapped[bool]
    may_go_on: Mapped[bool]
    """A person has said so for this step."""
    tries: Mapped[int]
    next_at: Mapped[datetime | None]
    gate_id: Mapped[str | None]
    work_id: Mapped[str | None]
    """A job of ``curation`` or ``datasets``."""
    dataset_version_id: Mapped[str | None]
    has_rows: Mapped[bool]
    was_checked: Mapped[bool]
    goes_on: Mapped[bool | None]
    run_id: Mapped[str | None]
    tried_runs: Mapped[list[str]] = mapped_column(JSON)
    version_id: Mapped[str | None]
    exams: Mapped[dict[str, str]] = mapped_column(JSON)
    """The test runs of the candidate."""
    evaluation_run_id: Mapped[str | None]
    switch_id: Mapped[str | None]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class RefreshNoteRow(Base):
    """One line of the log of a refresh."""

    __tablename__ = "monitoring_refresh_notes"

    id: Mapped[str] = mapped_column(primary_key=True)
    refresh_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    at: Mapped[datetime]
    step: Mapped[str]
    text: Mapped[str]


# Test cases that rest on documents (MON-7)


class CaseLookRow(Base):
    """The last look at the test cases of a model line."""

    __tablename__ = "monitoring_case_looks"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    mark: Mapped[str]
    """Of the documents and the test sets. The same mark gives the same result."""
    looked_at: Mapped[datetime | None]
    problem: Mapped[str | None]
    blind_cases: Mapped[int]
    not_compared: Mapped[list[str]] = mapped_column(JSON)


class CaseSuggestionRow(Base):
    """One case of a test set, or one new rule, that a person has to look at."""

    __tablename__ = "monitoring_case_suggestions"
    __table_args__ = (Index("ix_monitoring_case_suggestions_line_id_state", "line_id", "state"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str]
    project_id: Mapped[str]
    test_set_id: Mapped[str]
    case_key: Mapped[str | None]
    fingerprint: Mapped[str]
    """Of the case and of what changed. The same change is suggested once."""
    kind: Mapped[str]
    rank: Mapped[str]
    found: Mapped[dict[str, Any]] = mapped_column(JSON)
    draft: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    ask_model: Mapped[str | None]
    """The ID of the model that has to write a draft."""
    ask_model_name: Mapped[str | None]
    draft_problem: Mapped[str | None]
    state: Mapped[str]
    found_at: Mapped[datetime]
    decision: Mapped[str | None]
    decided_by: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    decided_at: Mapped[datetime | None]
    reason: Mapped[str | None]
    new_question: Mapped[str | None]
    new_reference: Mapped[str | None]
    test_set_version: Mapped[int | None]


# Removals of a document or a person (MON-9)


class RemovalRow(Base):
    """One request to remove something. The names of a person are here only until it has ended."""

    __tablename__ = "monitoring_removals"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    title: Mapped[str]
    """What the user calls it, such as the number of the request. It stays in the report."""
    request: Mapped[str]
    asked_by: Mapped[dict[str, Any]] = mapped_column(JSON)
    asked_at: Mapped[datetime]
    state: Mapped[str]
    names: Mapped[list[str]] = mapped_column(JSON)
    suggested: Mapped[Json] = mapped_column(JSON)
    """The spellings that were found, for a person to confirm."""
    spellings: Mapped[list[str]] = mapped_column(JSON)
    document_ids: Mapped[list[str]] = mapped_column(JSON)
    kept_documents: Mapped[Json] = mapped_column(JSON)
    """Documents with the name in it that somebody decided to keep."""
    notes: Mapped[Json] = mapped_column(JSON)
    """Where the app could not look, or cannot delete."""
    searched_at: Mapped[datetime | None]
    lines: Mapped[dict[str, Any]] = mapped_column(JSON)
    """For each model line what happens to its versions."""
    decided_by: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    decided_at: Mapped[datetime | None]
    decision_reason: Mapped[str | None]
    risk_until: Mapped[datetime | None]
    waits_for: Mapped[str | None]
    next_step: Mapped[str | None]
    screen_path: Mapped[str | None]
    next_at: Mapped[datetime | None]
    began_at: Mapped[datetime | None]
    """From here on something is deleted, so nobody can cancel it any more."""
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None]
    report: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class RemovalItemRow(Base):
    """One thing that was touched, and what became of it."""

    __tablename__ = "monitoring_removal_items"

    removal_id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    object_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str | None]
    place: Mapped[int]
    found: Mapped[dict[str, Any]] = mapped_column(JSON)
    outcome: Mapped[str]
    detail: Mapped[str | None]
    left: Mapped[list[str]] = mapped_column(JSON)
    certificate_id: Mapped[str | None]
    at: Mapped[datetime | None]
