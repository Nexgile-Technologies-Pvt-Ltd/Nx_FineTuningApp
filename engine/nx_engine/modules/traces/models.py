"""Tables of `traces`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index, LargeBinary, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db
from nx_engine.core.ids import new_id


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `traces_`."""

    metadata = db.metadata_for("traces")
    type_annotation_map = {  # noqa: RUF012
        **db.TYPES,
        dict[str, Any]: JSON,
        list[dict[str, Any]]: JSON,
    }


class CaptureRow(Base):
    """How the requests of one agent are captured. Without a row, nothing is."""

    __tablename__ = "traces_capture"

    agent_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    is_on: Mapped[bool]
    needs_yes: Mapped[bool]
    """Each request has to say yes. Else a person has said that everybody agreed."""
    reason: Mapped[str]
    """Why everybody who uses this agent agreed, in the words of the person who said so."""
    keep_days: Mapped[int]
    local_only: Mapped[bool]
    changed_by: Mapped[str]
    changed_at: Mapped[datetime]


class ConversationRow(Base):
    """One conversation, over all its requests. It is the case that is used once (TRC-6).

    Without a side it goes with the last of its traces.
    """

    __tablename__ = "traces_conversation"
    __table_args__ = (
        UniqueConstraint("project_id", "agent_id", "key"),
        Index(None, "project_id", "last_at"),
    )

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    agent_id: Mapped[str]
    key: Mapped[str]
    """What ties its requests together: the digest of the gateway, or the ID in the file."""
    first_at: Mapped[datetime]
    last_at: Mapped[datetime]
    group_id: Mapped[str] = mapped_column(index=True, default=new_id, server_default="")
    """The conversations that ask nearly the same have the same one, and the same side."""
    side: Mapped[str] = mapped_column(default="free", server_default="free")
    """See ``CaseSide``. A row with a side stays when its traces are deleted."""
    side_at: Mapped[datetime | None]
    side_by: Mapped[str | None]
    """The person who gave it this side. None when it follows a near copy."""
    used_for: Mapped[str | None]
    """The side that it was used for. From then on this is final. When the talk goes on and gets
    like a case of the other side, ``side`` says ``kept_out``, and this one stays."""
    used_at: Mapped[datetime | None]
    used_by: Mapped[str | None]
    """What it went into."""
    requests: Mapped[int] = mapped_column(default=0, server_default="0")
    """How many were ever stored."""
    compared: Mapped[int] = mapped_column(default=0, server_default="0")
    """How many of them there were when it was compared with the others."""


class TextRow(Base):
    """What two conversations are compared by. The text itself is not here, see ``alike.py``."""

    __tablename__ = "traces_text"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    numbers: Mapped[bytes] = mapped_column(LargeBinary)
    sketch: Mapped[bytes] = mapped_column(LargeBinary)
    words: Mapped[bytes] = mapped_column(LargeBinary)


class TextBandRow(Base):
    """Finds the texts that can be near copies of another one."""

    __tablename__ = "traces_text_band"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    band: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    key: Mapped[str] = mapped_column(primary_key=True)


class SaidRow(Base):
    """Which texts a conversation begins with."""

    __tablename__ = "traces_said"
    __table_args__ = (Index(None, "project_id", "key"),)

    conversation_id: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]


class TraceRow(Base):
    """One request and its answer, after the personal data was removed."""

    __tablename__ = "traces_trace"
    __table_args__ = (
        # The same trace can arrive twice, and is stored once.
        UniqueConstraint("project_id", "origin", "external_id"),
        Index(None, "project_id", "at", "id"),
        Index(None, "agent_id", "user_digest"),
        Index(None, "agent_id", "after_digest"),
        Index(None, "line_id", "at"),
        Index(None, "external_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    agent_id: Mapped[str]
    conversation_id: Mapped[str] = mapped_column(index=True)
    origin: Mapped[str]
    external_id: Mapped[str]
    """The ID at the gateway, or a digest of the ID in the file."""
    import_id: Mapped[str | None] = mapped_column(index=True)
    at: Mapped[datetime]
    messages: Mapped[list[dict[str, Any]]]
    answer: Mapped[dict[str, Any] | None]
    tools: Mapped[list[dict[str, Any]]]
    """What the model could call: the tools as the agent described them."""
    state: Mapped[str]
    is_text_only: Mapped[bool]
    consent: Mapped[str]
    local_only: Mapped[bool]
    keep_until: Mapped[datetime] = mapped_column(index=True)
    withdrawn_at: Mapped[datetime | None]
    """The person took the yes back, but a legal hold forbids to delete it now. From then on
    nobody gets it, and it is deleted when the hold ends."""
    user_digest: Mapped[str | None]
    after_digest: Mapped[str]
    """Of all messages with the answer. The next request of a conversation begins with them."""
    task: Mapped[str | None]
    line_id: Mapped[str | None]
    version_id: Mapped[str | None]
    policy_version_id: Mapped[str | None]
    model: Mapped[str | None]
    error_code: Mapped[str | None]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    total_ms: Mapped[float | None]
    redactions: Mapped[dict[str, Any]]
    redaction_version: Mapped[str]
    opinion: Mapped[str | None]
    """See ``Opinion``. It is worked out from the feedback, until a person decides."""
    opinion_by: Mapped[str | None]
    """The person who decided whether the answer was good. New feedback does not change it."""
    opinion_at: Mapped[datetime | None]
    language_known: Mapped[bool]
    """False for a few words without a clear language. Less may have been found in them."""
    stored_at: Mapped[datetime]


class FeedbackRow(Base):
    """What one person thinks of one answer (TRC-5). It goes with its trace.

    The trace says which version of the model and of the routing answered.
    """

    __tablename__ = "traces_feedback"
    __table_args__ = (
        UniqueConstraint("trace_id", "giver"),
        Index(None, "project_id", "giver", "at"),
        Index(None, "project_id", "key", "at"),
    )

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    trace_id: Mapped[str]
    giver: Mapped[str]
    """A digest of who gave it."""
    key: Mapped[str]
    """A digest of the key that the program used which sent it."""
    score: Mapped[float | None]
    """From 0, the worst, to 1, the best."""
    at: Mapped[datetime]


class SenderRow(Base):
    """Somebody who gives feedback, or a key that sends it."""

    __tablename__ = "traces_feedback_sender"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    digest: Mapped[str] = mapped_column(primary_key=True)
    is_key: Mapped[bool]
    name: Mapped[str]
    """What the program calls the person, after the clean-up."""
    first_at: Mapped[datetime]
    unusual: Mapped[str | None]
    """Why the app does not count this feedback. See ``UnusualFeedback``."""
    unusual_at: Mapped[datetime | None]
    counts: Mapped[bool | None]
    """What a person decided about it."""
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]


class BetterRow(Base):
    """A new answer to a stored request. The one that the agent got never changes (TRC-4)."""

    __tablename__ = "traces_better"
    __table_args__ = (Index(None, "project_id", "state", "made_at"),)

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    trace_id: Mapped[str] = mapped_column(index=True)
    writer: Mapped[str]
    """See ``BetterWriter``."""
    written_by: Mapped[str]
    """The name of the person, or of the model."""
    rewrite_id: Mapped[str | None] = mapped_column(index=True)
    """See ``RewriteRow``."""
    giver: Mapped[str | None]
    """For an answer that came with feedback, see ``FeedbackRow.giver``."""
    text: Mapped[str]
    teacher: Mapped[dict[str, Any] | None]
    """The model and the terms under which it wrote this (DAT-11)."""
    judge: Mapped[dict[str, Any] | None]
    """See ``Verdict``."""
    is_worse: Mapped[bool]
    """A judge gave the answer of the agent a higher score."""
    state: Mapped[str]
    """See ``BetterState``."""
    made_at: Mapped[datetime]
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]
    reason: Mapped[str | None]
    dataset_version_id: Mapped[str | None] = mapped_column(index=True)
    dataset_name: Mapped[str | None]


class RewriteRow(Base):
    """One time that a teacher wrote better answers to some requests (TRC-4)."""

    __tablename__ = "traces_rewrite"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    teacher_id: Mapped[str]
    judge_id: Mapped[str | None]
    """None: nobody compares the new answers with the first ones."""
    wishes: Mapped[str]
    """What the person who started it wants from the new answers."""
    trace_ids: Mapped[list[str]] = mapped_column(JSON)
    done: Mapped[int]
    """So many of them, from the first one on. After a restart it goes on there."""
    state: Mapped[str]
    """See ``RewriteState``."""
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    counts: Mapped[dict[str, Any]]
    """See ``RewriteOutcome``."""
    cost_micros: Mapped[int | None]
    """Millionths of ``currency``. None when a price is not known."""
    currency: Mapped[str]
    job_id: Mapped[str | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]
    done_at: Mapped[datetime | None]


class GradeRow(Base):
    """What a grader says about one answer (MON-3). It goes with its trace."""

    __tablename__ = "traces_grade"
    __table_args__ = (Index(None, "project_id", "doubt"),)

    trace_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    grader: Mapped[str]
    """What tells this grader from others, such as its version."""
    grader_name: Mapped[str]
    is_good: Mapped[bool]
    at: Mapped[datetime]
    doubt: Mapped[str | None]
    """See ``GraderDoubt``. None: nobody doubts it."""
    doubt_note: Mapped[str | None]
    doubted_by: Mapped[str | None]
    doubted_at: Mapped[datetime | None]
    answered_by: Mapped[str | None]
    answered_at: Mapped[datetime | None]


class VectorRow(Base):
    """What the question of a trace means, as numbers. It goes with its trace."""

    __tablename__ = "traces_vector"

    trace_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    model: Mapped[str]
    """The model and its version. Vectors of two models cannot be compared."""
    numbers: Mapped[bytes] = mapped_column(LargeBinary)


class GroupingRow(Base):
    """One time that the failures were grouped into themes (TRC-7)."""

    __tablename__ = "traces_grouping"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    wanted: Mapped[dict[str, Any]]
    """See ``filters.py``."""
    state: Mapped[str]
    """See ``TraceWorkState``."""
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    done: Mapped[int]
    total: Mapped[int]
    failures: Mapped[int]
    """All that fitted. One go takes only the newest ones, see ``failures.py``."""
    model: Mapped[str | None]
    """What made the vectors."""
    shape: Mapped[bytes | None] = mapped_column(LargeBinary)
    """Where the themes are, see ``grouping.py``."""
    job_id: Mapped[str | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]
    done_at: Mapped[datetime | None]


class ThemeRow(Base):
    """Failures that ask nearly the same, or have the same error. It is a suggestion."""

    __tablename__ = "traces_theme"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    grouping_id: Mapped[str] = mapped_column(index=True)
    project_id: Mapped[str] = mapped_column(index=True)
    parent_id: Mapped[str | None]
    """The theme that this one is a part of."""
    kind: Mapped[str]
    """See ``ThemeKind``."""
    place: Mapped[int]
    """Its row in the shape of the grouping, or of its parent."""
    words: Mapped[list[str]] = mapped_column(JSON)
    """The name that the app gives it."""
    error_code: Mapped[str | None]
    size: Mapped[int]
    """How many cases it had. Some of their traces can be gone by now."""
    shape: Mapped[bytes | None] = mapped_column(LargeBinary)
    """Where its parts are, when somebody has split it."""
    name: Mapped[str | None]
    """The name that a person gave it."""
    plan: Mapped[str | None]
    """See ``ThemePlan``."""
    note: Mapped[str | None]
    planned_by: Mapped[str | None]
    planned_at: Mapped[datetime | None]


class ThemeCaseRow(Base):
    """One failure in a theme. It goes with its trace."""

    __tablename__ = "traces_theme_case"

    theme_id: Mapped[str] = mapped_column(primary_key=True)
    trace_id: Mapped[str] = mapped_column(primary_key=True, index=True)
    project_id: Mapped[str] = mapped_column(index=True)
    place: Mapped[int]
    """The case that stands best for the theme comes first."""


class FollowUpRow(Base):
    """Whether the themes got smaller since they were made. The last count replaces the one
    before."""

    __tablename__ = "traces_follow_up"

    grouping_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    state: Mapped[str]
    """See ``TraceWorkState``."""
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    done: Mapped[int]
    total: Mapped[int]
    counts: Mapped[list[dict[str, Any]]]
    """See ``Period`` in ``following.py``. The first one is the time before."""
    counted_at: Mapped[datetime | None]
    """When these counts were made. Requests that came later are not in them."""
    job_id: Mapped[str | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class DeletedInDatasetRow(Base):
    """A trace that was deleted after its better answer went into a dataset. Only its ID stays,
    because `datasets` finds the rows by it."""

    __tablename__ = "traces_deleted_in_dataset"

    trace_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    at: Mapped[datetime]


class DatasetCheckedRow(Base):
    """Somebody has decided what happens to the rows of deleted traces in this version, for all
    traces that were deleted until then."""

    __tablename__ = "traces_dataset_checked"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    dataset_version_id: Mapped[str] = mapped_column(primary_key=True)
    at: Mapped[datetime]


class ViewRow(Base):
    """A filter with a name, for everybody in the project."""

    __tablename__ = "traces_view"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    wanted: Mapped[dict[str, Any]]
    """See ``filters.py``."""
    last_days: Mapped[int | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class SampleRow(Base):
    """Cases that were chosen by chance, with everything to choose them again."""

    __tablename__ = "traces_sample"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    wanted: Mapped[dict[str, Any]]
    size: Mapped[int]
    balance_by: Mapped[str | None]
    seed: Mapped[int]
    available: Mapped[int]
    """Free cases that fitted, without their near copies."""
    copies: Mapped[int]
    parts: Mapped[list[dict[str, Any]]]
    """See ``SamplePart``."""
    picked: Mapped[list[list[str]]] = mapped_column(JSON)
    """For each case its ID, and the ID of the trace that fitted the filter."""
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class LeftOutRow(Base):
    """How many requests were not stored on a day, and why. Nothing else is known of them."""

    __tablename__ = "traces_left_out"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    agent_id: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(primary_key=True)
    """Such as ``2026-12-01``, in UTC."""
    reason: Mapped[str] = mapped_column(primary_key=True)
    count: Mapped[int]


class ImportRow(Base):
    """One file that was read. The file itself is never stored, because it holds personal data."""

    __tablename__ = "traces_import"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    agent_id: Mapped[str]
    file_name: Mapped[str]
    origin: Mapped[str]
    layout: Mapped[str]
    settings: Mapped[dict[str, Any]]
    """How the fields of the file were read, and what was said about the consent."""
    state: Mapped[str]
    problem: Mapped[str | None]
    counts: Mapped[dict[str, Any]]
    job_id: Mapped[str | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]
    done_at: Mapped[datetime | None]
