"""Tables of `api`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

ONLY_HERE = "shared: only the desktop app has these rows, and it has one user"


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `api_`."""

    metadata = db.metadata_for("api")
    type_annotation_map = db.TYPES


class AccessRow(Base):
    """What the user has chosen. There is one row at most, and none means off."""

    __tablename__ = "api_access"
    __table_args__ = {"info": {"projects": ONLY_HERE}}  # noqa: RUF012 - SQLAlchemy reads it

    id: Mapped[str] = mapped_column(primary_key=True)
    is_on: Mapped[bool]
    port: Mapped[int]


class KeyRow(Base):
    """One key. Only its digest is kept."""

    __tablename__ = "api_keys"
    __table_args__ = {"info": {"projects": ONLY_HERE}}  # noqa: RUF012 - SQLAlchemy reads it

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    digest: Mapped[str] = mapped_column(unique=True)
    ending: Mapped[str]
    created_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    taken_back_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    kind: Mapped[str] = mapped_column(server_default="script")


class ErrandRow(Base):
    """One call that an agent wants to send, and the answer of a person."""

    __tablename__ = "api_errands"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    agent_id: Mapped[str] = mapped_column(index=True)
    """Of its key, or of its service account on the team server."""
    agent: Mapped[str]
    kind: Mapped[str]
    digest: Mapped[str]
    """Of the method, the address and the body, so that a yes counts for nothing else."""
    title: Mapped[str]
    facts: Mapped[list[str]] = mapped_column(JSON)
    asked_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    """Until then somebody can answer, and after a yes the agent can do it."""
    allowed: Mapped[bool | None]
    decided_at: Mapped[datetime | None]
    decided_by: Mapped[str | None]
    reason: Mapped[str | None]
    done_at: Mapped[datetime | None]


class TargetRow(Base):
    """The tool that gets a copy of the runs of one project."""

    __tablename__ = "api_run_targets"

    id: Mapped[str] = mapped_column(primary_key=True)
    """New when the tool or the place in it changes, so that no run of the old one is mixed up."""
    project_id: Mapped[str] = mapped_column(unique=True)
    kind: Mapped[str]
    address: Mapped[str]
    place: Mapped[str]
    """The name of the experiment, or `<entity>/<project>`."""
    user_name: Mapped[str | None]
    has_key: Mapped[bool]
    settings: Mapped[bool]
    metrics: Mapped[bool]
    results: Mapped[bool]
    links: Mapped[bool]
    is_on: Mapped[bool]
    runs_from: Mapped[datetime | None]
    """Runs that ended before are not sent. None means all."""
    outside_confirmed_at: Mapped[datetime | None]
    created_at: Mapped[datetime]
    tries: Mapped[int]
    """How often it did not work, one after the other."""
    next_try_at: Mapped[datetime | None]
    trouble: Mapped[str | None]
    trouble_detail: Mapped[str | None]
    trouble_next_step: Mapped[str | None]
    trouble_since: Mapped[datetime | None]


class RunCopyRow(Base):
    """The copy of one run in the tool, and how far it is."""

    __tablename__ = "api_run_copies"

    run_id: Mapped[str] = mapped_column(primary_key=True)
    target_id: Mapped[str] = mapped_column(ForeignKey("api_run_targets.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str]
    remote_id: Mapped[str]
    remote_place: Mapped[str]
    url: Mapped[str]
    progress: Mapped[dict[str, Any]] = mapped_column(JSON)
    is_gone: Mapped[bool]
    """Somebody deleted it in the tool. The app does not make it again."""
    changed_at: Mapped[datetime]


class TuningLineRow(Base):
    """What a script cannot say in a tuning job, chosen by a person for one model line."""

    __tablename__ = "api_tuning_lines"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    names: Mapped[dict[str, str]] = mapped_column(JSON)
    """Which model of this app stands for a name in a script."""
    written_by: Mapped[str | None]
    """Who wrote the answers in the files: `people` or `model`."""
    writer_model_id: Mapped[str | None]
    licence: Mapped[str]
    target_id: Mapped[str]
    changed_at: Mapped[datetime]


class TuningFileRow(Base):
    """A file that a script has sent."""

    __tablename__ = "api_tuning_files"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    digest: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    content: Mapped[str]
    """`chat` or `pairs`."""
    rows: Mapped[int]
    created_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    """The app deletes it then."""


class TuningJobRow(Base):
    """One tuning job, and how far it is on the way through the app."""

    __tablename__ = "api_tuning_jobs"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    asked: Mapped[dict[str, Any]] = mapped_column(JSON)
    """The order as the script sent it, without what it left out."""
    model_id: Mapped[str]
    choices: Mapped[dict[str, Any]] = mapped_column(JSON)
    """Of the settings of the model line, when the job was made. A later change is for later jobs."""
    actor: Mapped[dict[str, Any]] = mapped_column(JSON)
    step: Mapped[str]
    work: Mapped[dict[str, Any]] = mapped_column(JSON)
    """What the job has started so far. Nothing is started twice."""
    said: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    """What the script can read among the events, before the training has its own."""
    waits: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """What a person has to do."""
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    held_until: Mapped[datetime | None]
    """Somebody takes the job a step further now. It is a time, in case the engine stops meanwhile."""
