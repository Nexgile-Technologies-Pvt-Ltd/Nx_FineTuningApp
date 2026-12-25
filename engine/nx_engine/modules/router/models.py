"""Tables of `router`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `router_`."""

    metadata = db.metadata_for("router")
    type_annotation_map = db.TYPES


class GatewayRow(Base):
    """How the gateway listens, and how far its log is stored. There is one row."""

    __tablename__ = "router_gateway"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    port: Mapped[int]
    network_access: Mapped[bool]
    log_instance: Mapped[str | None]
    """The start of the gateway that the last stored entry came from."""
    log_number: Mapped[int]
    lost_entries: Mapped[int]


class AgentRow(Base):
    """A program that calls the gateway."""

    __tablename__ = "router_agents"

    id: Mapped[str] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(unique=True)
    """Part of the agent's address. It never changes, and is never used again."""
    name: Mapped[str]
    project_id: Mapped[str] = mapped_column(index=True)
    model: Mapped[str | None]
    """The usual model, for everything that no rule sends elsewhere. Written like the
    models in a policy, see ``policy.ModelRef``."""
    data_class: Mapped[str | None]
    region: Mapped[str | None]
    user_group: Mapped[str | None]
    created_at: Mapped[datetime]
    archived_at: Mapped[datetime | None]


class KeyRow(Base):
    """A key of an agent. Only its digest is stored."""

    __tablename__ = "router_keys"

    id: Mapped[str] = mapped_column(primary_key=True)
    agent_id: Mapped[str] = mapped_column(index=True)
    digest: Mapped[str] = mapped_column(unique=True)
    ending: Mapped[str]
    """The last four characters, so that a person can tell two keys apart."""
    is_test: Mapped[bool]
    tasks: Mapped[str | None]
    """The only tasks this key is for, as a JSON list. None means every task."""
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class TargetRow(Base):
    """A model that `serving` does not run."""

    __tablename__ = "router_targets"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    model_id: Mapped[str]
    base_url: Mapped[str]
    upstream_model: Mapped[str]
    region: Mapped[str | None]
    price_path: Mapped[str | None]
    secret_name: Mapped[str | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    removed_at: Mapped[datetime | None]
    """Kept, so that an old policy can still name it."""


class PolicyRow(Base):
    """A version of the policy. It never changes after it was stored."""

    __tablename__ = "router_policies"

    id: Mapped[str] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(unique=True)
    document: Mapped[str]
    digest: Mapped[str]
    author: Mapped[str]
    reason: Mapped[str]
    based_on: Mapped[str | None]
    created_at: Mapped[datetime]


class PolicyActivationRow(Base):
    """Which version was active from when on. The last row counts."""

    __tablename__ = "router_policy_activations"

    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    policy_id: Mapped[str] = mapped_column(index=True)
    at: Mapped[datetime]
    author: Mapped[str]
    reason: Mapped[str]


class PolicyDraftRow(Base):
    """The policy that a person is changing. There is one at most."""

    __tablename__ = "router_policy_draft"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    document: Mapped[str]
    based_on: Mapped[str]
    revision: Mapped[int]
    """Counts each time it is saved, so that two windows never overwrite each other."""
    author: Mapped[str]
    updated_at: Mapped[datetime]


class ExplanationRow(Base):
    """Why a model was chosen. Many entries of the log share one explanation."""

    __tablename__ = "router_explanations"

    digest: Mapped[str] = mapped_column(primary_key=True)
    content: Mapped[str]


class DecisionRow(Base):
    """One request in the decision log. It never holds text of a request or an answer."""

    __tablename__ = "router_decisions"

    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    """Counts up in the order of the gateway. Never the clock, because a clock can change.
    As a plain INTEGER it is the row number of SQLite, so every index below also has it."""
    id: Mapped[str] = mapped_column(unique=True)
    at: Mapped[datetime] = mapped_column(index=True)
    operation: Mapped[str]
    project_id: Mapped[str] = mapped_column(index=True)
    agent_id: Mapped[str] = mapped_column(index=True)
    key_id: Mapped[str | None]
    task: Mapped[str | None] = mapped_column(index=True)
    unknown_task: Mapped[bool]
    policy_version_id: Mapped[str]
    policy_number: Mapped[int]
    explanation: Mapped[str]
    costs: Mapped[str]
    """The estimates for the candidates, in millionths of a micro-unit, as JSON."""
    target_id: Mapped[str | None] = mapped_column(index=True)
    line_id: Mapped[str | None] = mapped_column(index=True)
    version_id: Mapped[str | None] = mapped_column(index=True)
    kind: Mapped[str | None]
    result: Mapped[str] = mapped_column(index=True)
    status: Mapped[int | None]
    error_code: Mapped[str | None]
    input_tokens: Mapped[int | None]
    cached_input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cost_micros: Mapped[int | None]
    cost_picos: Mapped[int | None]
    """The rest below one micro-unit, from 0 to 999,999. Two columns, so that a sum over
    millions of entries still fits."""
    currency: Mapped[str | None]
    price_id: Mapped[str | None]
    first_token_ms: Mapped[float | None]
    total_ms: Mapped[float | None]
    added_ms: Mapped[float | None]
    streamed: Mapped[bool]
    is_test: Mapped[bool]
    rollout_id: Mapped[str | None]
