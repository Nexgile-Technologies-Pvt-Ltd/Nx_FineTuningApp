"""Tables of `traces`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index, UniqueConstraint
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
    """One conversation, over all its requests. It is the case that is used once (TRC-6)."""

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
    language_known: Mapped[bool]
    """False for a few words without a clear language. Less may have been found in them."""
    stored_at: Mapped[datetime]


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
