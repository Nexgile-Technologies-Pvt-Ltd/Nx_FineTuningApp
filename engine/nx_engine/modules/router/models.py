"""Tables of `router`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

_ONLY_FOR_ALL = "shared: only routes that need a role for every project show it"


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `router_`."""

    metadata = db.metadata_for("router")
    type_annotation_map = db.TYPES


def _index(name: str, only: str) -> Index:
    """For a column that most entries leave empty."""
    return Index(None, name, sqlite_where=text(only))


#: The ID of the only row in ``GatewayRow``.
GATEWAY_ROW = 1

#: Two more values of ``DecisionRow.hard_case``.
FIRST_ANSWER = "first_answer"
NO_CONFIDENCE = "no_confidence"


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
    log_days: Mapped[int | None]
    """Older entries are summarised. None keeps every entry for good."""
    ledger_position: Mapped[int] = mapped_column(server_default="0")
    """The last entry of the log that the ledger of `cost` knows."""
    summed_position: Mapped[int] = mapped_column(server_default="0")
    """The last entry of the log that is in the running sums, see ``log_sums``."""
    ledger_cursor: Mapped[str | None]
    """The page of the ledger that was read last, to find corrections."""
    ledger_sequence: Mapped[int] = mapped_column(server_default="0")
    """The last entry of the ledger that was read."""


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
    speaks_for: Mapped[str | None]
    """``project`` or ``all``: it is a gateway of the customer, and names the agent of each
    request, see ``nx_gateway/behind.py``. None: a plain agent."""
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
    requests_per_minute: Mapped[int | None]
    tokens_per_minute: Mapped[int | None]
    expensive_per_hour: Mapped[int | None]
    """Requests for the expensive models, see ``nx_gateway.settings.Settings.expensive``."""
    replaces: Mapped[str | None]
    """The first key in a row of keys that replaced each other. They share their limits."""
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    """The last request that came with this key, also a refused one."""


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
    """One request in the decision log. It never holds text of a request or an answer.

    An answer that nobody got, because a stronger model answered the hard case, has a row of
    its own with ``part_of``. So each model has its tokens and its costs in every sum. Such a
    row is no request, see ``log_queries.IS_REQUEST``."""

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
    policy_version_id: Mapped[str] = mapped_column(index=True)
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
    usage_estimated: Mapped[bool] = mapped_column(server_default="0")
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
    details: Mapped[str] = mapped_column(server_default="{}")
    """What the decision looked at, as JSON: known values and sizes. Never text."""
    user_digest: Mapped[str | None]
    conversation_digest: Mapped[str | None]
    part_of: Mapped[str | None]
    """The ID of the request for which this answer was made."""
    hard_case: Mapped[str | None]
    """``contracts.router.HardCaseOutcome``, FIRST_ANSWER for a row with ``part_of``, or
    NO_CONFIDENCE when the policy wanted a confidence value and the model gave none."""
    signal: Mapped[str | None]

    __table_args__ = (
        _index("part_of", "part_of IS NOT NULL"),
        # Without them, a search for something rare reads the whole table. In a workspace that
        # was just opened, that takes more than three seconds for a million entries.
        _index("user_digest", "user_digest IS NOT NULL"),
        _index("conversation_digest", "conversation_digest IS NOT NULL"),
        _index("unknown_task", "unknown_task IS 1"),
    )


class _HourSum:
    """Requests that were alike in one hour."""

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(index=True)
    """The start of the hour, in UTC."""
    project_id: Mapped[str]
    agent_id: Mapped[str]
    key_id: Mapped[str | None]
    """None also for hours that were summed up before the app counted keys."""
    task: Mapped[str | None]
    unknown_task: Mapped[bool]
    policy_version_id: Mapped[str]
    target_id: Mapped[str | None]
    line_id: Mapped[str | None]
    version_id: Mapped[str | None]
    kind: Mapped[str | None]
    result: Mapped[str]
    currency: Mapped[str | None]
    is_test: Mapped[bool]
    rollout_id: Mapped[str | None]
    hard_case: Mapped[str | None]
    signal: Mapped[str | None]
    requests: Mapped[int]
    requests_without_tokens: Mapped[int]
    input_tokens: Mapped[int]
    cached_input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_micros: Mapped[int]
    cost_picos: Mapped[int]


class LogHourRow(_HourSum, Base):
    """The sum of old entries that were alike in one hour. The entries are gone then."""

    __tablename__ = "router_log_hours"


class LogSumRow(_HourSum, Base):
    """A running sum, see ``log_sums``. Its entries are still there. Several rows can be about the
    same hour, and a row with negative numbers takes entries out again."""

    __tablename__ = "router_log_sums"

    position: Mapped[int]
    """How far the sums went after this one."""


class GpuPlanRow(Base):
    """What a person pays for GPUs by the hour, to work out a price for tokens."""

    __tablename__ = "router_gpu_plans"

    id: Mapped[str] = mapped_column(primary_key=True)
    """The ID of a model that the app does not run itself, or ``local`` for this computer."""
    gpu: Mapped[str]
    gpu_count: Mapped[int]
    hours_per_day: Mapped[int]
    tokens_per_day: Mapped[int]


class RolloutRow(Base):
    """One task on its way from one model to another, in steps."""

    __tablename__ = "router_rollouts"

    id: Mapped[str] = mapped_column(primary_key=True)
    """Also the seed that decides which conversations go first, so it never changes."""
    task: Mapped[str]
    from_model: Mapped[str]
    """Written like the models in a policy: for a model line, whatever is live there."""
    from_target_id: Mapped[str]
    """What was behind it at the start."""
    from_name: Mapped[str]
    to_model: Mapped[str]
    to_target_id: Mapped[str]
    to_name: Mapped[str]
    plan: Mapped[str]
    """The steps, as JSON."""
    percent: Mapped[int]
    state: Mapped[str]
    state_reason: Mapped[str]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    ready_at: Mapped[datetime | None]
    """Since when the new model answers. Its share begins then."""
    switch_id: Mapped[str | None]
    """The switch of the model line in `serving`, after the last step."""
    stops_model: Mapped[bool]
    """The move started the model server of the new version. When the task goes back, nobody
    needs that server any more."""
    goes_on_alone: Mapped[bool] = mapped_column(server_default="0")
    """The app takes the next step by itself when every limit was measured and kept."""
    alert: Mapped[str | None]
    """What the app did by itself, and nobody has said yet that they saw it."""
    alert_at: Mapped[datetime | None]

    __table_args__ = (
        Index(
            "uq_router_rollouts_task",
            "task",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
    )


class RolloutStepRow(Base):
    """One step that a move took, and what was measured in it."""

    __tablename__ = "router_rollout_steps"

    rollout_id: Mapped[str] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    """Counts from 1. The gateway sends it back with each request."""
    position: Mapped[int]
    """The place of this step in the plan. A jump leaves some out."""
    percent: Mapped[int]
    started_at: Mapped[datetime]
    reason: Mapped[str]
    author: Mapped[str]
    requests: Mapped[int] = mapped_column(server_default="0")
    """Those that belong to the share of the new model."""
    errors: Mapped[int] = mapped_column(server_default="0")
    """Those of them that the new model did not answer."""
    errors_in_a_row: Mapped[int] = mapped_column(server_default="0")
    old_requests: Mapped[int] = mapped_column(server_default="0")
    without_conversation: Mapped[int] = mapped_column(server_default="0")


class RolloutLimitRow(Base):
    """One limit of a move, and what the app measured last (RTR-13)."""

    __tablename__ = "router_rollout_limits"

    rollout_id: Mapped[str] = mapped_column(ForeignKey("router_rollouts.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    """``rollout_limits.LimitKind``."""
    settings: Mapped[str]
    """What a person has chosen, as JSON. It never changes while the move runs."""
    state: Mapped[str]
    """``rollout_limits.LimitState``. It is about the present step."""
    value: Mapped[float | None]
    measured: Mapped[int] = mapped_column(server_default="0")
    over_since: Mapped[datetime | None]
    """Kept here, so that a restart of the app does not start this time again."""

    __table_args__ = ({"info": {"projects": _ONLY_FOR_ALL}},)


class RolloutRequestRow(Base):
    """A request of the present step that belongs to the share of the new model. The limits
    look at the newest ones. They go when the step is over."""

    __tablename__ = "router_rollout_requests"

    id: Mapped[str] = mapped_column(primary_key=True)
    """That of the request in the decision log."""
    rollout_id: Mapped[str] = mapped_column(ForeignKey("router_rollouts.id"))
    step: Mapped[int]
    at: Mapped[datetime]
    is_answered: Mapped[bool | None]
    """By the new model. None: nobody can tell, for example because the caller left."""
    total_ms: Mapped[float | None]
    score: Mapped[str | None]
    """``waiting``, ``good``, ``bad`` or ``not_scored``. None: it is not in the sample."""

    __table_args__ = (
        Index("ix_router_rollout_requests_newest", "rollout_id", "step", "at"),
        {"info": {"projects": _ONLY_FOR_ALL}},
    )


class TrainingProfileRow(Base):
    """What the training data of a version looked like: a filter that knows its words, and no
    text."""

    __tablename__ = "router_training_profiles"
    __table_args__ = ({"info": {"projects": "version_id in registry_versions.id"}},)

    version_id: Mapped[str] = mapped_column(primary_key=True)
    made_at: Mapped[datetime]
    questions: Mapped[int]
    content: Mapped[str | None]
    """The JSON of ``nx_gateway.settings.Familiar``."""
    problem: Mapped[str | None]


class ConfidenceCheckRow(Base):
    """A test of the confidence value of one model with the questions of one test set."""

    __tablename__ = "router_confidence_checks"

    id: Mapped[str] = mapped_column(primary_key=True)
    task: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str]
    """The one that tests this task."""
    target_id: Mapped[str]
    target_name: Mapped[str]
    test_set_id: Mapped[str]
    test_set_version: Mapped[int]
    job_id: Mapped[str | None]
    state: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    questions: Mapped[int]
    without_answer: Mapped[int]
    says_confidence: Mapped[bool | None]
    answers: Mapped[str | None]
    """JSON: the confidence of each answer, and whether it was right. No text."""
    problem: Mapped[str | None]
    next_step: Mapped[str | None]


class LearnedRow(Base):
    """A router model: small weights that were trained with the test results of one task, and
    what it did on the cases that it had not seen (RTR-15)."""

    __tablename__ = "router_learned"

    id: Mapped[str] = mapped_column(primary_key=True)
    task: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str]
    """The one that tests this task."""
    test_set_id: Mapped[str]
    test_set_version: Mapped[int]
    wrong_micros: Mapped[int]
    """What a wrong answer costs the customer. The person who started the training said it."""
    currency: Mapped[str]
    job_id: Mapped[str | None]
    state: Mapped[str]
    started_at: Mapped[datetime]
    started_by: Mapped[str]
    finished_at: Mapped[datetime | None]
    models: Mapped[str]
    """JSON: each model with its test run."""
    cases: Mapped[int]
    exam_cases: Mapped[int]
    """Those of the cases that were kept back from the training."""
    weights: Mapped[str | None]
    """JSON for ``nx_gateway.settings.Learned``. No text, and no words of the cases."""
    exam: Mapped[str | None]
    """JSON: for each case of the exam its length, which models were right, and what the router
    model says. No text."""
    turned_on_at: Mapped[datetime | None]
    turned_on_by: Mapped[str | None]
    turned_off_at: Mapped[datetime | None]
    """None as long as it is on, or when it never was."""
    turned_off_by: Mapped[str | None]
    problem: Mapped[str | None]
    next_step: Mapped[str | None]

    __table_args__ = (
        Index(
            "uq_router_learned_task",
            "task",
            unique=True,
            sqlite_where=text("turned_on_at IS NOT NULL AND turned_off_at IS NULL"),
            postgresql_where=text("turned_on_at IS NOT NULL AND turned_off_at IS NULL"),
        ),
    )


class ShareCountRow(Base):
    """How many requests of ten minutes went to an expensive model, for one key and task.
    Kept for two weeks, to know what is usual."""

    __tablename__ = "router_share_counts"
    __table_args__ = ({"info": {"projects": "key_id in router_keys.id"}},)

    slot: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    """The ten minutes, counted from 1970."""
    key_id: Mapped[str] = mapped_column(primary_key=True)
    """The first in a row of keys that replaced each other."""
    task: Mapped[str] = mapped_column(primary_key=True)
    """Empty for requests without a known task."""
    requests: Mapped[int]
    expensive: Mapped[int]
    alert_id: Mapped[str | None] = mapped_column(index=True)
    """They belong to this alert, so they do not say what is usual."""


class ShareAlertRow(Base):
    """More requests than usual went to expensive models, or a passage repeats in them."""

    __tablename__ = "router_share_alerts"
    __table_args__ = ({"info": {"projects": _ONLY_FOR_ALL}},)

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    scope: Mapped[str]
    """``key``, ``task`` or ``all``."""
    scope_id: Mapped[str]
    """The key or the task. Empty for all, and for requests without a known task."""
    state: Mapped[str] = mapped_column(index=True)
    began_at: Mapped[datetime]
    found_at: Mapped[datetime] = mapped_column(index=True)
    last_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    """The share is back at what is usual. None while it goes on."""
    usual_share: Mapped[float]
    is_new: Mapped[bool]
    """The key or the task has too few earlier requests of its own. Then ``usual_share`` is
    that of all requests."""
    highest_share: Mapped[float]
    requests: Mapped[int]
    expensive: Mapped[int]
    usual_per_hour: Mapped[int]
    """The most expensive requests in one hour before the alert."""
    allowed_share: Mapped[float | None]
    """Set when a person called it expected: up to this share it is no news any more."""
    digests: Mapped[str | None]
    """JSON, for a passage that repeats. No text."""
    decided_at: Mapped[datetime | None]
    decided_by: Mapped[str | None]


class ShadowRow(Base):
    """A second model that answers a share of the requests of a task, too. Nobody gets these
    answers."""

    __tablename__ = "router_shadows"

    id: Mapped[str] = mapped_column(primary_key=True)
    """Also the seed that decides which requests get a shadow, so it never changes."""
    task: Mapped[str]
    model: Mapped[str]
    """Written like the models in a policy."""
    target_id: Mapped[str]
    target_name: Mapped[str]
    percent: Mapped[int]
    line_id: Mapped[str | None]
    """The model line whose reference and judge score the answers. None: nobody scores them."""
    limit_micros: Mapped[int | None]
    """What the shadow and its scoring may cost together. None: nothing of it costs money."""
    currency: Mapped[str | None]
    reason: Mapped[str]
    started_at: Mapped[datetime]
    started_by: Mapped[str]
    ends_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None]
    end_reason: Mapped[str | None]
    stops_model: Mapped[bool]
    """The shadow started the model server of its version, and nobody else needs it."""
    skipped: Mapped[str]
    """JSON: how many requests got no shadow, for each reason."""
    scoring_problem: Mapped[str | None]
    """Why the last pair of answers got no score. None after one that did."""

    __table_args__ = (
        Index(
            "uq_router_shadows_task",
            "task",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
        {"info": {"projects": _ONLY_FOR_ALL}},
    )


class ShadowAnswerRow(Base):
    """What an answer in shadow used, beside the real one to the same request. No text."""

    __tablename__ = "router_shadow_answers"

    id: Mapped[str] = mapped_column(primary_key=True)
    shadow_id: Mapped[str] = mapped_column(ForeignKey("router_shadows.id"), index=True)
    request_id: Mapped[str]
    """The real request in the decision log."""
    at: Mapped[datetime]
    project_id: Mapped[str]
    target_id: Mapped[str]
    version_id: Mapped[str | None]
    line_id: Mapped[str | None]
    is_answered: Mapped[bool]
    error_code: Mapped[str | None]
    calls_tools: Mapped[bool]
    """The model wanted to use a tool of the agent. None ran."""
    input_tokens: Mapped[int | None]
    cached_input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    usage_estimated: Mapped[bool]
    total_ms: Mapped[float | None]
    real_target_id: Mapped[str | None]
    real_total_ms: Mapped[float | None]
    is_booked: Mapped[bool] = mapped_column(index=True)
    """The ledger knows it, and the costs below are those of the ledger at that time."""
    cost_micros: Mapped[int | None]
    cost_picos: Mapped[int | None]
    currency: Mapped[str | None]
    real_cost_micros: Mapped[int | None]
    real_cost_picos: Mapped[int | None]
    real_currency: Mapped[str | None]
    score: Mapped[str | None]
    """``waiting``, ``scored`` or ``not_scored``. None: there is nothing to score."""
    is_good: Mapped[bool | None]
    real_is_good: Mapped[bool | None]


class LogGapRow(Base):
    """A place in the log where entries are missing, or can be missing."""

    __tablename__ = "router_log_gaps"

    id: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int]
    """The last entry before the gap."""
    since: Mapped[datetime | None]
    until: Mapped[datetime]
    lost: Mapped[int | None]
    """None when nobody knows how many, and if any."""
    reason: Mapped[str]
