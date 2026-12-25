"""Tables of `compute`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `compute_`."""

    metadata = db.metadata_for("compute")
    type_annotation_map = db.TYPES


class SettingRow(Base):
    """One small value that is kept between two starts, as JSON."""

    __tablename__ = "compute_settings"

    name: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]
    changed_at: Mapped[datetime]


class RunRow(Base):
    """One run that was sent to a computer. What it trains is in its folder."""

    __tablename__ = "compute_runs"
    __table_args__ = {  # noqa: RUF012 - SQLAlchemy reads it from here
        "info": {
            "projects": "shared: numbers of a run by its ID. Only the queue of the cluster lists "
            "them, and it names a run only to people who may see its project"
        }
    }

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    target_id: Mapped[str]
    state: Mapped[str] = mapped_column(index=True)
    pack_kind: Mapped[str]
    pack_version: Mapped[str]
    """Fixed at the start, so that a run goes on with the same software."""
    run_dir: Mapped[str]
    model_dir: Mapped[str]
    teacher_dirs: Mapped[str] = mapped_column(default="[]")
    """The folder of each teacher of on-policy distillation, as JSON."""
    process: Mapped[str | None]
    """Finds the worker again after a restart of the app."""
    is_there: Mapped[bool] = mapped_column(default=False)
    """The app still has to look after files of this run on its server."""
    is_busy: Mapped[bool] = mapped_column(default=False)
    """It waits because somebody else uses the GPU."""
    even_if_busy: Mapped[bool] = mapped_column(default=False)
    """The user has seen that, and started it in any case."""
    events_before: Mapped[int] = mapped_column(default=0)
    """The number of the last event before this worker started. Older ones say nothing
    about how it ended."""
    override_reason: Mapped[str | None]
    override_actor: Mapped[str | None]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    gpu_seconds: Mapped[int] = mapped_column(default=0)
    unit: Mapped[str | None]
    """The business unit of the project, for the queue of the cluster (E15.9)."""
    priority: Mapped[str] = mapped_column(default="normal")
    waits: Mapped[bool] = mapped_column(default=False)
    """It is RUNNING for the app, because somebody looks after it, and waits in the cluster."""
    interruptions: Mapped[int] = mapped_column(default=0)
    expected_start: Mapped[datetime | None]
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class ServerRow(Base):
    """A GPU server that the user added (E15.3). Its key file and password are not here."""

    __tablename__ = "compute_servers"
    __table_args__ = {  # noqa: RUF012 - SQLAlchemy reads it from here
        "info": {"projects": "shared: only the app on one computer has these servers"}
    }

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    host: Mapped[str]
    port: Mapped[int]
    user: Mapped[str]
    key_path: Mapped[str | None]
    """Where the private key is on this computer. None means the SSH agent."""
    has_password: Mapped[bool]
    """The password of the key is in the secret store."""
    known_key: Mapped[str | None]
    """The key of the server that the user has confirmed."""
    jump_host: Mapped[str | None]
    jump_port: Mapped[int | None]
    jump_user: Mapped[str | None]
    known_jump_key: Mapped[str | None]
    folder: Mapped[str]
    """The folder of the app on the server."""
    removes_runs: Mapped[bool]
    """Nothing of a run stays there when it has ended."""
    gpu_id: Mapped[str | None]
    """The GPU that the user chose. None means one that is free."""
    state: Mapped[str]
    """`ServerState`, from the last check."""
    shown_key: Mapped[str | None]
    """A key that the server or the jump host has shown and that nobody has confirmed."""
    shown_by_jump: Mapped[bool] = mapped_column(default=False)
    machine: Mapped[str | None]
    """What the last check found, as JSON."""
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    created_at: Mapped[datetime]
    checked_at: Mapped[datetime | None]


class ShareRow(Base):
    """How many GPUs of the cluster belong to a business unit (E15.9)."""

    __tablename__ = "compute_cluster_shares"
    __table_args__ = {  # noqa: RUF012 - SQLAlchemy reads it from here
        "info": {"projects": "shared: the shares of all business units, without anything of a run"}
    }

    key: Mapped[str] = mapped_column(primary_key=True)
    """The name of the unit in small letters."""
    unit: Mapped[str]
    gpus: Mapped[int]
    changed_at: Mapped[datetime]


class EstimateRow(Base):
    """What was estimated for a run, and what was measured in it (E15.4)."""

    __tablename__ = "compute_estimates"

    run_id: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime]
    target_id: Mapped[str]
    device: Mapped[str] = mapped_column(index=True)
    """The name of the GPU, or "processor"."""
    model_id: Mapped[str]
    parameters: Mapped[int]
    method: Mapped[str]
    weight_bits: Mapped[int]
    gradient_checkpointing: Mapped[bool]
    parts: Mapped[str]
    """The parts of the estimate as JSON, with their formulas."""
    estimated_bytes: Mapped[int]
    used_before_bytes: Mapped[int | None]
    """What other programs had on the GPU before the run started."""
    low_seconds: Mapped[int | None]
    high_seconds: Mapped[int | None]
    measured_parts: Mapped[str | None]
    """Bytes by the name of the part, as JSON. None when only the sum was measured."""
    measured_bytes: Mapped[int | None]
    tokens: Mapped[int | None]
    seconds: Mapped[float | None]
    """From the first step to the last one, with checks and checkpoints."""
    tokens_per_second: Mapped[float | None]
    measured_at: Mapped[datetime | None]
