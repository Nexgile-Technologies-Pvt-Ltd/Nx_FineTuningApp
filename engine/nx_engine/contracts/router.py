"""What the ``router`` module offers the other modules.

Agents call one address on this computer. The gateway, a process of its own,
answers there and decides which model gets each request. This contract is the
engine's side of it: the address, the list of models that can answer, the
decision log and the steps in which traffic moves.

Import this file, never ``nx_engine.modules.router``. Everything here is plain
data plus one interface, with no dependency outside the standard library.

Who does what:

* ``serving`` says where each model line runs. The router reads
  ``serving.route(line_id)`` and ``serving.endpoints(line_id=...)``, and reads them
  again on ``serving.route_changed`` and ``serving.endpoint_changed``. So a switch
  or a rollback in ``serving`` moves the traffic, and nobody has to tell the router.
* ``serving`` asks ``target_use(version_id)`` before it stops a version. Wait until
  it gets no new requests and has none open.
* ``register_target`` is for models that ``serving`` does not run, such as a
  frontier model or an outside address.
* The home screen, ``cost`` and ``monitoring`` read ``usage``, ``latency`` and
  ``list_decisions``.

Rules a caller can rely on:

* A decision never holds the text of a request or an answer. An ID of a person or a
  conversation is only there as a digest.
* The log is in the order in which the requests ended, whatever the clock did.
* Old entries are summarised after a set time. ``usage`` still counts them, by the full
  hour. ``latency`` and ``list_decisions`` only see the entries that are still there.
* Hard limits come first, then passed tests, then price. A model that has not
  passed the tests for a task never gets this task.
* A missing price, token count or time is ``None``, never zero.
* Times are UTC. Costs are the exact ``Money`` of ``pricing``, never rounded.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.contracts.pricing import Money

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

#: Topics published on ``core.events``. The data holds IDs and counts only.
TOPIC_GATEWAY_CHANGED = "router.gateway.changed"
TOPIC_DECISIONS_LOGGED = "router.decisions.logged"
TOPIC_POLICY_ACTIVATED = "router.policy.activated"
TOPIC_ROLLOUT_CHANGED = "router.rollout.changed"
TOPIC_SHARE_ALERT = "router.share.alert"
"""More requests than usual go to expensive models, or a passage repeats in them (RTR-17)."""


# --- The gateway -------------------------------------------------------------


class GatewayState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PORT_TAKEN = "port_taken"
    """Another program uses the port. The gateway never moves to another port by
    itself, because the agents have the address stored."""
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class PausedModel:
    """It failed several times in a row, so the next models get its requests. It is only
    asked when no other model is left, and by one request after each pause."""

    target_id: str
    error_code: str
    """Of the latest error, for example ``router.model_unreachable``."""
    errors_in_a_row: int
    next_trial_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class GatewayStatus:
    state: GatewayState
    address: str
    """Where the gateway listens, for example ``http://127.0.0.1:17860``. Known
    also while it is stopped. Agents use ``agent_address`` instead."""
    reason: str
    """Why it is in this state, in one sentence."""
    next_step: str | None = None
    network_access: bool = False
    """False: only programs on this computer can reach it."""
    added_ms_p50: float | None = None
    added_ms_p95: float | None = None
    """The time the gateway itself adds, without the time of the model."""
    measured_requests: int = 0
    """How many requests the two times above were measured on."""
    waiting_entries: int = 0
    """Log entries that the engine has not stored yet."""
    lost_entries: int = 0
    """Log entries that could not be kept. More than zero needs the user's attention."""
    log_problem: str | None = None
    """Why the log cannot be stored now, in one sentence. Requests go on."""
    paused_models: Sequence[PausedModel] = ()


# --- Models that can answer --------------------------------------------------


class ModelKind(StrEnum):
    TUNED = "tuned"
    """A version of one of our own model lines."""
    OPEN = "open"
    """A general model with open weights."""
    FRONTIER = "frontier"
    """A large model behind a provider's service."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetSpec:
    """One way to reach one model that ``serving`` does not run: an address, a
    region and a way to pay."""

    name: str
    """What the user sees, for example "Frontier model, direct contract"."""
    kind: ModelKind
    """OPEN or FRONTIER. Tuned versions come from ``serving`` by themselves."""
    model_id: str
    """The model's ID in ``catalogue``. The licence check uses it."""
    base_url: str
    """The OpenAI-compatible address of the service, up to and with ``/v1``."""
    upstream_model: str
    """The model name that this service expects in the request."""
    region: str | None = None
    """Where the data is processed. None means unknown, and then a request with a
    region limit never goes there."""
    price_path: str | None = None
    """The way to pay, as ``pricing`` writes it, for example ``direct:example``.
    None means that the price is unknown."""
    secret_name: str | None = None
    """The name of the key in ``security.secrets``. Never the key itself."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """A model that can get requests. For a tuned version, ``id`` is the version's
    ID, so it stays the same when its server starts again on another port."""

    id: str
    name: str
    kind: ModelKind
    model_id: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    region: str | None = None
    """``local`` for a model on this computer. It satisfies every region limit,
    because the data does not leave the computer."""
    price_path: str | None = None
    ready: bool = True
    """False when it cannot answer now, so requests go to the next model."""
    not_ready_reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetUse:
    target_id: str
    gets_new_requests: bool
    """True while the active policy or a move in steps can send a request there."""
    in_flight: int
    """Requests that it is answering now, open streams included."""

    @property
    def can_stop(self) -> bool:
        return not self.gets_new_requests and self.in_flight == 0


LOCAL_REGION = "local"


# --- One decision ------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class RouteRequest:
    """What a decision depends on. It never holds the text of the request."""

    agent_id: str
    task: str | None = None
    """The task that the agent names. The rule for its key decides if it may."""
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None
    conversation_id: str | None = None
    """Keeps a conversation on one version while traffic moves in steps."""
    input_tokens: int | None = None
    max_output_tokens: int | None = None


class Verdict(StrEnum):
    CHOSEN = "chosen"
    NOT_NEEDED = "not_needed"
    """It was allowed, but another model came first."""
    REFUSED = "refused"
    FAILED = "failed"
    """It was asked and gave no answer, or it is paused after several errors."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Evidence:
    """The proof that a version may get a task: a passed gate."""

    task: str
    passed: bool
    evaluation_id: str | None = None
    decided_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    target_id: str
    target_name: str
    kind: ModelKind
    verdict: Verdict
    reason_code: str
    """Stable, for example ``router.region_not_allowed``."""
    reason: str
    """The same in one plain sentence."""
    version_id: str | None = None
    evidence: Evidence | None = None
    estimated_cost: Money | None = None
    """None when no price is known. Then price never speaks for this model."""
    price_id: str | None = None


class Result(StrEnum):
    ANSWERED = "answered"
    ANSWERED_BY_FALLBACK = "answered_by_fallback"
    REFUSED = "refused"
    """No model was allowed, or the key or a limit did not permit the request."""
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    """The model stopped in the middle of its answer."""
    CANCELLED = "cancelled"
    """The caller hung up. This is not an error of the model."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Decision:
    """Why one request went to one model. It answers the question weeks later."""

    policy_version_id: str
    policy_number: int
    agent_id: str
    task: str | None
    """None when the task was not recognised and the default route was used."""
    rule_ids: Sequence[str]
    """Every rule that fitted, in the written order. The first one decided."""
    candidates: Sequence[Candidate]
    reason: str
    target_id: str | None
    """The chosen model, or None when the request was refused."""
    limit_ids: Sequence[str] = ()
    """The hard limits that counted for this request."""
    unknown_task: bool = False
    """The agent named a task that the policy does not know."""
    unknown_details: Sequence[str] = ()
    """Where the agent said a value that the policy does not know, such as ``region``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationStep:
    """How a request belongs to a conversation, and if its model is still the same."""

    known_by: str
    """``name`` when the agent named the conversation, ``text`` when the gateway knew it by
    its messages."""
    state: str
    """``new``, ``kept`` or ``changed``. Empty when no model answered."""
    from_target_id: str | None = None
    """The model that it had before a change."""
    reason_code: str = ""
    reason: str = ""


class HardCaseOutcome(StrEnum):
    PASSED_UP = "passed_up"
    """The stronger model has answered."""
    NOT_ALLOWED = "not_allowed"
    """A hard limit, a missing proof or a budget was against it."""
    FAILED = "failed"
    """The stronger model gave no answer, so the first answer counted."""
    NEXT_QUESTION = "next_question"
    """This answer was already on its way. The next question goes to the stronger model."""
    STAYS = "stays"
    """The conversation was a hard case before, and stays where it is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FirstAnswer:
    """What a model answered before a stronger one did. Nobody got this answer, but it had
    its price. ``DecisionEntry.cost`` does not contain it."""

    target_id: str
    version_id: str | None
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None
    total_ms: float | None
    cost: Money | None = None
    price_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HardCase:
    """A sign that a request was too hard for its model, and what came of it."""

    rule_id: str
    to_target_id: str
    outcome: HardCaseOutcome
    signal: str | None = None
    """``low_confidence``, ``failed_check`` or ``unfamiliar``."""
    what: str | None = None
    """Which check failed, or what was measured."""
    value: float | None = None
    limit: float | None = None
    reason_code: str = ""
    """Why the stronger model did not answer."""
    reason: str = ""
    first: FirstAnswer | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionEntry:
    """One line of the decision log: the decision, and what came of it."""

    id: str
    at: datetime
    """When the request arrived."""
    decision: Decision
    result: Result
    project_id: str
    line_id: str | None = None
    version_id: str | None = None
    kind: ModelKind | None = None
    error_code: str | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    """Part of ``input_tokens``, if the service reports it."""
    output_tokens: int | None = None
    usage_estimated: bool = False
    """The model did not count its tokens, for example because the caller hung up."""
    cost: Money | None = None
    """The amount in the ledger of `cost`, by the price at the time of arrival. None when no
    price is known, and for a moment after each request."""
    price_id: str | None = None
    first_token_ms: float | None = None
    total_ms: float | None = None
    added_ms: float | None = None
    """The part of ``total_ms`` that the gateway itself added."""
    streamed: bool = False
    is_test: bool = False
    """Sent from a test field or a load test. Left out unless asked for."""
    rollout_id: str | None = None
    details: Mapping[str, str | int | bool | None] = field(default_factory=dict)
    """What the decision looked at, such as ``data_class`` or ``has_tools``. Only values
    that the policy knows, never a word from outside."""
    user_digest: str | None = None
    """Stands for the person who used the agent, if the agent said so."""
    conversation_digest: str | None = None
    conversation: ConversationStep | None = None
    hard_case: HardCase | None = None
    confidence: float | None = None
    """The mean probability of the tokens of the answer. None when nobody asked for it, or
    when the model does not say it."""


# --- Reading the log ---------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionFilter:
    since: datetime | None = None
    """Included."""
    until: datetime | None = None
    """Not included, so that two periods side by side never count a request twice."""
    project_id: str | None = None
    agent_id: str | None = None
    task: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    target_id: str | None = None
    results: frozenset[Result] = frozenset()
    """Empty means every result."""
    include_tests: bool = False
    policy_version_id: str | None = None
    unknown_task: bool = False
    """Only the requests with a task that the policy does not know."""
    user_digest: str | None = None
    conversation_digest: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionPage:
    items: Sequence[DecisionEntry]
    """The newest first."""
    next_cursor: str | None = None


class UsageGroup(StrEnum):
    PROJECT = "project"
    AGENT = "agent"
    TASK = "task"
    LINE = "line"
    VERSION = "version"
    TARGET = "target"
    KIND = "kind"


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRow:
    """Sums over the log. Two currencies give two rows, and are never added up."""

    keys: Mapping[UsageGroup, str | None]
    cost: Money | None
    """None for the row of the requests without a known price."""
    requests: int
    failed: int
    cancelled: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    requests_without_tokens: int
    """Requests whose token count is unknown. They are not in the sums above."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LatencySummary:
    """Calculated from the raw values of the period. None means no requests."""

    requests: int
    first_token_ms_p50: float | None = None
    first_token_ms_p95: float | None = None
    total_ms_p50: float | None = None
    total_ms_p95: float | None = None
    added_ms_p50: float | None = None
    added_ms_p95: float | None = None


# --- Moving traffic ----------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class RolloutStep:
    percent: int
    min_minutes: int = 0
    min_requests: int = 0


#: Proposed starting plan: 10%, 50% and 100%.
DEFAULT_STEPS = (
    RolloutStep(percent=10, min_minutes=60, min_requests=100),
    RolloutStep(percent=50, min_minutes=60, min_requests=500),
    RolloutStep(percent=100),
)


class RolloutState(StrEnum):
    RUNNING = "running"
    HELD = "held"
    FINISHED = "finished"
    TAKEN_BACK = "taken_back"


@dataclass(frozen=True, slots=True, kw_only=True)
class Rollout:
    """One task on its way from one model to another. After the last step of a move
    inside one model line, the router asks ``serving`` to switch the line."""

    id: str
    task: str
    from_target_id: str
    to_target_id: str
    steps: Sequence[RolloutStep]
    step_index: int
    percent: int
    """The share that the new version gets now."""
    state: RolloutState
    state_reason: str
    requests: int
    """Requests in this step, for the new version."""
    errors: int
    missing_requests: int
    """How many are still needed before the next step is suggested."""
    started_at: datetime
    step_started_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Agent:
    id: str
    name: str
    project_id: str
    address: str
    """The base address for an OpenAI client. It never changes, also not when the
    agent gets another name or another model."""
    created_at: datetime
    archived_at: datetime | None = None
    details: Mapping[str, str] = field(default_factory=dict)


# --- Errors ------------------------------------------------------------------


class RouterError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "router.error"
    next_step = "Try again. If it happens again, open the router screen."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class RouterNotFoundError(RouterError):
    code = "router.not_found"
    next_step = "Open the router screen and choose one that is there."


class TargetNotAllowedError(RouterError):
    """The version has not passed its tests, or its details do not fit together."""

    code = "router.target_not_allowed"
    next_step = "Run the tests for this version first, then try again."


class TargetInUseError(RouterError):
    """The active policy or an open request still uses this model."""

    code = "router.target_in_use"
    next_step = "Move the traffic to another model first, then try again."


class RolloutConflictError(RouterError):
    """This task already moves, or the state does not permit the action."""

    code = "router.rollout_conflict"
    next_step = "Finish the running move or take it back, then start the new one."


class GatewayNotRunningError(RouterError):
    code = "router.gateway_not_running"
    next_step = "Open the router screen to see why, and start the gateway."


# --- The interface -----------------------------------------------------------


@runtime_checkable
class Router(Protocol):
    def status(self) -> GatewayStatus: ...

    # Agents

    def get_agent(self, agent_id: str) -> Agent:
        """Raises RouterNotFoundError."""
        ...

    def list_agents(self, project_id: str | None = None) -> Sequence[Agent]:
        """The agents of one project, or all of them. Archived ones are left out."""
        ...

    # Models that can answer

    def register_target(self, spec: TargetSpec, *, target_id: str | None = None) -> Target:
        """Add a model that ``serving`` does not run. With ``target_id``, change an
        existing one and keep its ID. A new target gets no traffic by itself. Raises
        TargetNotAllowedError and RouterNotFoundError."""
        ...

    def get_target(self, target_id: str) -> Target:
        """Raises RouterNotFoundError."""
        ...

    def list_targets(self, *, line_id: str | None = None) -> Sequence[Target]: ...

    def remove_target(self, target_id: str) -> None:
        """Raises TargetInUseError while the active policy or a request uses it."""
        ...

    def target_use(self, target_id: str) -> TargetUse:
        """Ask before you stop a model server. Raises RouterNotFoundError."""
        ...

    # Decisions

    def decide(self, request: RouteRequest) -> Decision:
        """What would happen to this request now. Nothing is sent and nothing is
        logged. The same request and policy always give the same decision."""
        ...

    def list_decisions(
        self,
        where: DecisionFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DecisionPage: ...

    def get_decision(self, entry_id: str) -> DecisionEntry:
        """Raises RouterNotFoundError."""
        ...

    def usage(
        self, where: DecisionFilter | None = None, *, by: Sequence[UsageGroup] = ()
    ) -> Sequence[UsageRow]:
        """Sums for one period. No rows means that there was no traffic, which is not
        the same as zero. Each sum equals the entries that the same filter lists."""
        ...

    def latency(self, where: DecisionFilter | None = None) -> LatencySummary: ...

    # Moving traffic

    def start_rollout(
        self,
        task: str,
        to_target_id: str,
        *,
        reason: str,
        steps: Sequence[RolloutStep] = DEFAULT_STEPS,
        from_target_id: str | None = None,
    ) -> Rollout:
        """``from_target_id`` is only needed when several models get this task now. A new
        version of a model line that is not running yet is started first.

        Raises RolloutConflictError when this task already moves, and
        TargetNotAllowedError when the new model has not passed its tests."""
        ...

    def get_rollout(self, rollout_id: str) -> Rollout:
        """Raises RouterNotFoundError."""
        ...

    def list_rollouts(self, *, active_only: bool = True) -> Sequence[Rollout]: ...

    def next_step(
        self, rollout_id: str, *, reason: str | None = None, percent: int | None = None
    ) -> Rollout:
        """Go one step on. A jump with ``percent``, a step before its minimum time and
        requests, or a step after a hold needs a reason. Raises RolloutConflictError."""
        ...

    def hold(self, rollout_id: str, *, reason: str) -> Rollout:
        """Stay at this step. The share does not change. The router does the same by itself
        when the new model fails."""
        ...

    def take_back(self, rollout_id: str, *, reason: str) -> Rollout:
        """All traffic of this task returns to the old version at once."""
        ...
