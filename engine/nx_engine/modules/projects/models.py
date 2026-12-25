"""Tables of `projects`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `projects_`."""

    metadata = db.metadata_for("projects")
    type_annotation_map = db.TYPES


class ProjectRow(Base):
    __tablename__ = "projects_projects"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    name_key: Mapped[str] = mapped_column(unique=True)
    """The name as `names.key_of` writes it, so that “Claims” and “claims ” are one name."""
    business_unit: Mapped[str]
    owner_name: Mapped[str]
    cost_centre: Mapped[str | None]
    budget_micros: Mapped[int | None]
    budget_currency: Mapped[str | None]
    data_folder: Mapped[str | None]
    is_sample: Mapped[bool] = mapped_column(server_default=sa.false(), default=False)
    """The practice project. Set when it is made, and never changed."""
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    archived_at: Mapped[datetime | None]


class LineRow(Base):
    __tablename__ = "projects_lines"
    __table_args__ = (sa.UniqueConstraint("project_id", "name_key"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(sa.ForeignKey(ProjectRow.id))
    name: Mapped[str]
    name_key: Mapped[str]
    task_description: Mapped[str]
    owner_name: Mapped[str]
    stage: Mapped[str]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    archived_at: Mapped[datetime | None]


class GuideRow(Base):
    """What the guide cannot see by itself for one model line."""

    __tablename__ = "projects_guides"

    line_id: Mapped[str] = mapped_column(
        sa.ForeignKey(LineRow.id, ondelete="CASCADE"), primary_key=True
    )
    starts_from: Mapped[str | None]
    """What the user has: documents or examples. Empty until they say it."""
    is_open: Mapped[bool]
    said: Mapped[dict[str, str]] = mapped_column(sa.JSON)
    """The steps that the user called done, with the time. Only those that the app cannot see."""
    started_at: Mapped[datetime]
    opened_at: Mapped[datetime]


class LogRow(Base):
    """One entry of the run log. The ID keeps the order in which entries came in."""

    __tablename__ = "projects_log"
    __table_args__ = (sa.Index(None, "line_id", "id"), sa.Index(None, "line_id", "run_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(sa.ForeignKey(LineRow.id, ondelete="CASCADE"))
    project_id: Mapped[str]
    stage: Mapped[str]
    summary: Mapped[str]
    trigger_kind: Mapped[str]
    trigger_name: Mapped[str]
    outcome: Mapped[str]
    run_id: Mapped[str | None]
    job_id: Mapped[str | None]
    result_path: Mapped[str | None]
    reason: Mapped[str | None]
    details: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    at: Mapped[datetime]


class RunRow(Base):
    """One line of the run log as a person reads it: a run from its start to its end, or one note.

    The entries in `projects_log` are never changed. This row sums up those with the same `run_id`,
    so that a log with 100,000 of them still opens and filters at once.
    """

    __tablename__ = "projects_runs"
    __table_args__ = (
        sa.UniqueConstraint("line_id", "run_id"),
        sa.Index(None, "line_id", "id"),
        sa.Index(None, "line_id", "stage", "id"),
        sa.Index(None, "line_id", "outcome", "id"),
        sa.Index(None, "outcome"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(sa.ForeignKey(LineRow.id, ondelete="CASCADE"))
    run_id: Mapped[str | None]
    stage: Mapped[str]
    summary: Mapped[str]
    trigger_kind: Mapped[str]
    trigger_name: Mapped[str]
    outcome: Mapped[str]
    job_id: Mapped[str | None]
    result_path: Mapped[str | None]
    reason: Mapped[str | None]
    started_at: Mapped[datetime]
    changed_at: Mapped[datetime]
    """When the entry happened that says how the run stands. Notes do not count."""
    ended_at: Mapped[datetime | None]


class SessionRow(Base):
    """One time that the workspace was open. The log uses it to say when the app was closed."""

    __tablename__ = "projects_sessions"

    id: Mapped[str] = mapped_column(primary_key=True)
    opened_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    """Empty after a crash."""


class TokenCountRow(Base):
    """How long the rows of a dataset version are for one base model. No text is kept."""

    __tablename__ = "projects_token_counts"
    __table_args__ = (sa.UniqueConstraint("version_id", "model_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str]
    model_id: Mapped[str]
    version_digest: Mapped[str | None]
    """Empty for a draft."""
    tokenizer_digest: Mapped[str]
    rows_total: Mapped[int]
    step: Mapped[int]
    """1 when every row was counted, 10 for each tenth row."""
    is_exact: Mapped[bool]
    refused: Mapped[Any] = mapped_column(sa.JSON)
    """The rows that the chat template does not accept, by reason."""
    lengths: Mapped[bytes]
    """See `lengths.Lengths`."""
    counted_at: Mapped[datetime]


class HomeRow(Base):
    """How this workspace measures what its models are worth. There is one row, and none at first."""

    __tablename__ = "projects_home"

    id: Mapped[str] = mapped_column(primary_key=True)
    baseline_model: Mapped[str | None]
    baseline_path: Mapped[str | None]
    currency: Mapped[str | None]
    rates: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """By currency: the rate as text, and the day on which a person read it."""
    changed_at: Mapped[datetime]


# --- Messages by email, Slack, Teams and webhook (WS-7) ---------------------------------------------

_FOR_ADMINS = {
    "info": {"projects": "shared: only routes that need a role for every project show it"}
}


class ChannelRow(Base):
    """A service that takes messages. Its password or secret address is in the secret store."""

    __tablename__ = "projects_message_channels"
    __table_args__ = _FOR_ADMINS

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """What everybody may see: the name of the server, and for email also the user and the sender."""
    is_on: Mapped[bool]
    failures: Mapped[int]
    """How often in a row it did not work. Zero again after one that did."""
    failing_since: Mapped[datetime | None]
    is_stopped: Mapped[bool]
    """It cannot work before somebody changes the settings, so nothing is tried any more."""
    next_try_at: Mapped[datetime | None]
    error: Mapped[str | None]
    next_step: Mapped[str | None]
    last_sent_at: Mapped[datetime | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class RuleRow(Base):
    """Who hears about what. Without a project it covers all of them."""

    __tablename__ = "projects_message_rules"

    id: Mapped[str] = mapped_column(primary_key=True)
    channel_id: Mapped[str] = mapped_column(sa.ForeignKey(ChannelRow.id, ondelete="CASCADE"))
    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey(ProjectRow.id, ondelete="CASCADE"), index=True
    )
    person_id: Mapped[str | None]
    """On the team server. Before each message, the app asks whether they are still in the project."""
    person_name: Mapped[str]
    address: Mapped[str]
    """The email address. Empty for Slack, Teams and webhooks, which are one place each."""
    about: Mapped[list[str]] = mapped_column(sa.JSON)
    time_zone: Mapped[str]
    quiet_from: Mapped[str | None]
    quiet_until: Mapped[str | None]
    summary_at: Mapped[str | None]
    is_on: Mapped[bool]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class HappeningRow(Base):
    """Something that needs a person. The key makes sure that it is here only once."""

    __tablename__ = "projects_happenings"

    id: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(unique=True)
    about: Mapped[str]
    title: Mapped[str]
    reason: Mapped[str]
    path: Mapped[str]
    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey(ProjectRow.id, ondelete="CASCADE"), index=True
    )
    line_id: Mapped[str | None] = mapped_column(sa.ForeignKey(LineRow.id, ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(index=True)


class MessageRow(Base):
    """One message to one address, about one or more things."""

    __tablename__ = "projects_messages"
    __table_args__ = (sa.Index(None, "channel_id", "address", "state"), _FOR_ADMINS)

    id: Mapped[str] = mapped_column(primary_key=True)
    channel_id: Mapped[str] = mapped_column(sa.ForeignKey(ChannelRow.id, ondelete="CASCADE"))
    address: Mapped[str]
    person_name: Mapped[str]
    content: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """Kept, so that a second try sends the same."""
    count: Mapped[int]
    state: Mapped[str]
    error: Mapped[str | None]
    next_step: Mapped[str | None]
    created_at: Mapped[datetime]
    first_tried_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class DeliveryRow(Base):
    """One thing for one address. The three columns together make sure that nobody hears it twice."""

    __tablename__ = "projects_deliveries"
    __table_args__ = (
        sa.UniqueConstraint("happening_id", "channel_id", "address"),
        sa.Index(None, "channel_id", "message_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    happening_id: Mapped[str] = mapped_column(sa.ForeignKey(HappeningRow.id, ondelete="CASCADE"))
    channel_id: Mapped[str] = mapped_column(sa.ForeignKey(ChannelRow.id, ondelete="CASCADE"))
    rule_id: Mapped[str] = mapped_column(sa.ForeignKey(RuleRow.id, ondelete="CASCADE"))
    """Without its rule, nothing goes out any more."""
    address: Mapped[str]
    due_at: Mapped[datetime]
    message_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey(MessageRow.id, ondelete="SET NULL")
    )
    left_out_because: Mapped[str | None]
    """It is not needed any more, or the person is not in the project any more."""


class HeardRow(Base):
    """Up to which event of the engine everything was looked at. There is one row."""

    __tablename__ = "projects_message_heard"
    __table_args__ = {"info": {"projects": "shared: the number of the last event"}}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(sa.BigInteger)
    at: Mapped[datetime]
