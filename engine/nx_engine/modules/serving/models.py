"""Tables of `serving`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

OF_VERSION = {"projects": "version_id in registry_versions.id"}
"""To which project a row belongs (NFR-4)."""


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `serving_`."""

    metadata = db.metadata_for("serving")
    type_annotation_map = db.TYPES


class ModelFileRow(Base):
    """A GGUF file that this app made from safetensors it had checked. Only files with a
    row here are ever loaded, so a GGUF file from outside has no way in."""

    __tablename__ = "serving_model_files"

    id: Mapped[str] = mapped_column(primary_key=True)
    """The digest over all that the file was made from."""
    kind: Mapped[str]
    source_digest: Mapped[str]
    """`registry.weights_digest` of a model, or the SHA-256 of an adapter."""
    base_digest: Mapped[str | None]
    trained: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    """The SHA-256 of each file with weights of the user that is in it. Empty for a base model."""
    reads: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """A short chat and its tokens as in training, see `tools/convert.py`."""
    precision: Mapped[str]
    converter: Mapped[str]
    sha256: Mapped[str]
    size_bytes: Mapped[int]
    created_at: Mapped[datetime]


class ProcessRow(Base):
    """A model server that runs. A row that is still here at the next start of the app names
    one that was left behind, for example after a power cut. It is ended then."""

    __tablename__ = "serving_processes"

    key: Mapped[str] = mapped_column(primary_key=True)
    """For `compute.find_program`."""
    started_at: Mapped[datetime]


class LineRow(Base):
    """Which version of a model line answers real users. It is started again with the app."""

    __tablename__ = "serving_lines"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str | None]
    """None after somebody took the line down."""
    previous_version_id: Mapped[str | None]
    revision: Mapped[int]
    changed_at: Mapped[datetime]


class SwitchRow(Base):
    """One change of the version of a line, also one that did not work."""

    __tablename__ = "serving_switches"

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    from_version_id: Mapped[str | None]
    to_version_id: Mapped[str]
    is_rollback: Mapped[bool]
    allow_break: Mapped[bool]
    had_break: Mapped[bool]
    state: Mapped[str]
    asked_by: Mapped[str]
    asked_because: Mapped[str | None]
    reason: Mapped[str | None]
    """Why it did not work, or what it needs."""
    next_step: Mapped[str | None]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class ServedRow(Base):
    """Which version was behind a model server. A server gets a new ID at each start."""

    __tablename__ = "serving_served"

    endpoint_id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str]
    line_id: Mapped[str | None] = mapped_column(index=True)
    started_at: Mapped[datetime]


class RequestRow(Base):
    """One request of an agent, as the gateway measured it. Never its text."""

    __tablename__ = "serving_requests"
    # The rows lie on the disk in the order of the key, so that a period is read in one go.
    __table_args__ = ({"sqlite_with_rowid": False, "info": OF_VERSION},)

    version_id: Mapped[str] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(primary_key=True)
    """When it arrived."""
    id: Mapped[str] = mapped_column(primary_key=True)
    agent: Mapped[str | None]
    first_token_ms: Mapped[float | None]
    total_ms: Mapped[float]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    outcome: Mapped[str]


class ScalingRow(Base):
    """Between how many servers the app may choose for a model line, and why it would."""

    __tablename__ = "serving_scaling"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    least: Mapped[int]
    most: Mapped[int]
    limit_ms: Mapped[int | None]
    changed_at: Mapped[datetime]
    changed_by: Mapped[str]


class FormRow(Base):
    """In which form a version answers: how many bits its weights have, and which server reads
    them. It keeps the one of its first answer, so that its tests measure what users get (SRV-8)."""

    __tablename__ = "serving_forms"

    version_id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    original_version_id: Mapped[str] = mapped_column(index=True)
    """The version that this one is a build of. An original names itself."""
    engine: Mapped[str]
    precision: Mapped[str]
    memory_bytes: Mapped[int | None]
    """Calculated, not measured."""
    tested_on: Mapped[str | None]
    """The device that gave the answers of its tests, in words."""
    tested_with: Mapped[str | None]
    """The SHA-256 of the files that the app had made for it then."""
    tokens_per_second: Mapped[float | None]
    speed_device: Mapped[str | None]
    speed_at: Mapped[datetime | None]
    created_at: Mapped[datetime]


class GuardrailsRow(Base):
    """What a user has set for one model line."""

    __tablename__ = "serving_guardrails"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    settings: Mapped[str]
    """JSON, see `guard/rules.py`."""
    revision: Mapped[int]
    changed_at: Mapped[datetime]
    changed_by: Mapped[str]


class GuardHitRow(Base):
    """What one rule did in one request. It never holds the text."""

    __tablename__ = "serving_guard_hits"
    __table_args__ = ({"sqlite_with_rowid": False},)

    line_id: Mapped[str] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str]
    request_id: Mapped[str | None]
    """The ID of the request in the log of the router."""
    rule_id: Mapped[str]
    rule_name: Mapped[str]
    """Its name at that time."""
    direction: Mapped[str]
    action: Mapped[str]
    count: Mapped[int]
    is_test: Mapped[bool]
    """Nothing was done. It only shows what would have happened."""
    failed: Mapped[bool]
    """The check itself did not work."""


class GuardTimeRow(Base):
    """The time that the guardrails added to one complete answer."""

    __tablename__ = "serving_guard_times"
    __table_args__ = ({"sqlite_with_rowid": False, "info": OF_VERSION},)

    version_id: Mapped[str] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    first_ms: Mapped[float | None]
    total_ms: Mapped[float]


class GpuUseRow(Base):
    """How busy the GPU of a live version was in one minute, as sums, so that the average of
    any period is right."""

    __tablename__ = "serving_gpu_use"
    __table_args__ = ({"info": OF_VERSION},)

    version_id: Mapped[str] = mapped_column(primary_key=True)
    minute: Mapped[datetime] = mapped_column(primary_key=True)
    looks: Mapped[int]
    percent_sum: Mapped[float]
