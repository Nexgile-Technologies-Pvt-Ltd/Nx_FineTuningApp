"""The settings that the engine sends, as a whole, each time something changes.

A field that this gateway does not know makes the whole file invalid. Leaving it
out quietly could mean that a rule from a newer engine is not followed.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import date, datetime
from enum import StrEnum
from functools import cached_property
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from nx_gateway import __version__

SCHEMA = "nx.gateway/v1"

#: Not registered for any service in the IANA list, read on 2026-12-25, and below the
#: range from which the three operating systems give ports to other programs.
DEFAULT_PORT = 17860

Id = Annotated[str, Field(min_length=1, max_length=200)]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=100)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelKind(StrEnum):
    TUNED = "tuned"
    OPEN = "open"
    FRONTIER = "frontier"


class Listen(_Frozen):
    port: Annotated[int, Field(ge=1, le=65535)] = DEFAULT_PORT
    network_access: bool = False
    """False: only programs on this computer can reach the gateway."""


class Limits(_Frozen):
    """All starting values are proposed."""

    max_request_bytes: Annotated[int, Field(ge=1)] = 32 * 1024 * 1024
    max_answer_bytes: Annotated[int, Field(ge=1)] = 64 * 1024 * 1024
    receive_seconds: Annotated[float, Field(gt=0)] = 60
    """How long a caller may take to send its request."""


class Timeouts(_Frozen):
    """A slow model is not a broken one, so waiting has limits of its own. All starting
    values are proposed."""

    connect_seconds: Annotated[float, Field(gt=0)] = 5
    first_byte_seconds: Annotated[float, Field(gt=0)] = 300
    """From sending the request to the start of the answer. Long, because a model
    on a normal computer may read a long prompt for minutes. After it, the next model
    gets the request."""
    idle_seconds: Annotated[float, Field(gt=0)] = 60
    """Between two pieces of an answer."""
    total_seconds: Annotated[float, Field(gt=0)] = 1800
    """For the whole request, with each repeat and each model that is tried."""


class Fallback(_Frozen):
    """How the gateway goes on when a model fails. All starting values are proposed."""

    repeats: Annotated[int, Field(ge=0, le=5)] = 1
    """How often the same model is asked again before the next one gets the request."""
    first_wait_seconds: Annotated[float, Field(ge=0)] = 0.5
    longest_wait_seconds: Annotated[float, Field(ge=0)] = 4
    errors_before_pause: Annotated[int, Field(ge=1)] = 5
    """This many errors in a row pause a model."""
    pause_seconds: Annotated[float, Field(gt=0)] = 30
    """The first pause. Each further one in a row is longer by the same time."""
    longest_pause_seconds: Annotated[float, Field(gt=0)] = 300


class Refusal(_Frozen):
    """Why the engine does not let this model answer now, whatever the rules say."""

    code: str
    reason: str
    """One plain sentence. The screen and the log show it."""


class Proof(_Frozen):
    """The model passed the tests of this task."""

    task: str
    evaluation_id: str | None = None
    decided_at: datetime | None = None


class Rates(_Frozen):
    """Whole micro-units for 1M tokens, for prompts longer than ``over_input_tokens``."""

    over_input_tokens: Annotated[int, Field(ge=0)] = 0
    input_micros: Annotated[int, Field(ge=0)]
    output_micros: Annotated[int, Field(ge=0)]
    cached_input_micros: Annotated[int, Field(ge=0)] | None = None


class Price(_Frozen):
    """The gateway gets the coming prices too, so a price can change without the engine."""

    id: str
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    starts_on: date
    """From 00:00 UTC on this day."""
    rates: Annotated[tuple[Rates, ...], Field(min_length=1)]
    """The ordinary rate first, then the rates for longer prompts."""


#: Where the data does not leave this computer. It satisfies every region limit.
LOCAL_REGION = "local"


class Familiar(_Frozen):
    """What the training data of a tuned model looked like, see ``familiar.py``."""

    words: Annotated[str, Field(min_length=4, pattern=r"^[A-Za-z0-9+/]+=*$")]
    """The known words as bits, in base64. Not the words themselves."""
    most_unknown: Annotated[float, Field(ge=0, le=1)]
    """A larger share of unknown words is not familiar."""
    most_words: Annotated[int, Field(ge=1)]


class Target(_Frozen):
    """One way to reach one model."""

    id: Id
    name: str
    kind: ModelKind
    base_url: str | None
    """None only for a model that cannot answer now. Then ``refusal`` says why."""
    upstream_model: str = ""
    model_id: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    endpoint_id: str | None = None
    """The model server, for a model that the app runs itself."""
    region: str | None = None
    """Where the data is processed. None means that nobody knows."""
    refusal: Refusal | None = None
    proofs: tuple[Proof, ...] = ()
    prices: tuple[Price, ...] = ()
    is_free: bool = False
    """A model on this computer: each request costs nothing extra."""
    paid_by_the_hour: bool = False
    """Its GPUs cost the same whether they work or wait. ``prices`` is only for comparing,
    and a request adds nothing to a budget."""
    secret: str | None = None
    """The name of the key in ``Bundle.secrets``. Never the key itself."""
    context_tokens: Annotated[int, Field(ge=1)] | None = None
    """How long a conversation this model can read, with its answer. None: not known."""
    familiar: Familiar | None = None
    """None: nobody knows what this model was trained with."""
    stream_usage: bool = True
    """Ask for the token count at the end of a stream. Turn it off for a service that
    refuses ``stream_options``. Then the cost of streams is unknown."""

    @model_validator(mode="after")
    def _address(self) -> Self:
        if self.base_url is None:
            if self.refusal is None:
                raise ValueError("a model without an address needs a refusal")
            return self
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("base_url must start with http:// or https:// and name a computer")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not hold a user, a password or a query")
        return self

    @property
    def adds_no_cost(self) -> bool:
        return self.is_free or self.paid_by_the_hour

    @property
    def is_local(self) -> bool:
        return urlsplit(self.base_url or "").hostname in ("127.0.0.1", "::1", "localhost")


class SpeaksFor(StrEnum):
    """For whom a gateway of the customer passes on requests, see ``behind.py``."""

    ITS_PROJECT = "project"
    EVERY_AGENT = "all"


class Agent(_Frozen):
    id: Id
    slug: Slug
    """Part of the agent's address. It never changes, also not with a new name."""
    name: str
    project_id: str
    target_id: Id | None
    """The model for everything that no rule sends elsewhere: where the traffic was
    before. None when that model is not there now."""
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None
    """When one of these is set, it counts, whatever the request says."""
    speaks_for: SpeaksFor | None = None
    """This one is a gateway that names the agent of each request. None: a plain agent."""
    capture: Literal["with_yes", "all"] | None = None
    """Copies of its requests go to `traces`: only those that say yes themselves, or all that
    do not say no. None: no copy is made."""


class Key(_Frozen):
    id: Id
    agent_id: Id
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    """The SHA-256 of the key. The key itself is nowhere."""
    expires_at: datetime | None = None
    is_test: bool = False
    tasks: tuple[str, ...] | None = None
    """The only tasks this key is for. None means every task."""
    requests_per_minute: Annotated[int, Field(ge=1)] | None = None
    tokens_per_minute: Annotated[int, Field(ge=1)] | None = None
    """In and out together."""
    expensive_per_hour: Annotated[int, Field(ge=1)] | None = None
    """Requests for the expensive models, see ``Settings.expensive``. Above it, the other
    models get them."""
    replaces: Id | None = None
    """The first key in a row of keys that replaced each other. While the old one and the
    new one both work, their requests count as those of one key."""

    @property
    def counts_with(self) -> str:
        return self.replaces or self.id


class Match(_Frozen):
    """Which requests something is for. An empty list means every value."""

    agents: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    data_classes: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    user_groups: tuple[str, ...] = ()


class HardLimit(_Frozen):
    """A limit that no price and no rule can lift. When the request leaves out a value
    that ``when`` asks about, or says one that the policy does not know, the limit
    counts: the strictest reading."""

    id: Id
    name: str
    when: Match = Match()
    regions: tuple[str, ...] | None = None
    """Where the data may be processed. A model on this computer is always allowed."""
    kinds: tuple[ModelKind, ...] | None = None

    @model_validator(mode="after")
    def _limits_something(self) -> Self:
        if self.regions is None and self.kinds is None:
            raise ValueError("a hard limit needs regions or kinds")
        return self


class TaskRule(_Frozen):
    """How to recognise a task that the agent does not name."""

    id: Id
    task: str
    agents: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    """What the agent sends as ``model``."""
    has_tools: bool | None = None


class Choose(StrEnum):
    CHEAPEST = "cheapest"
    IN_ORDER = "in_order"


class Rule(_Frozen):
    id: Id
    name: str
    when: Match = Match()
    candidates: Annotated[tuple[Id, ...], Field(min_length=1)]
    choose: Choose = Choose.CHEAPEST
    last: Id | None = None
    """One of the candidates that is only tried after every other model, whatever it costs.
    None: the usual model of the agent is the last one, if it is no candidate."""

    @model_validator(mode="after")
    def _last_is_a_candidate(self) -> Self:
        if self.last is not None and self.last not in self.candidates:
            raise ValueError("the last model of a rule must be one of its candidates")
        return self


class Check(StrEnum):
    """What anybody can see in an answer without knowing the right one."""

    EMPTY = "empty"
    CUT_OFF = "cut_off"
    NOT_JSON = "not_json"
    """The request asked for JSON, and this is none, or its fields are wrong."""
    TOOL_CALL = "tool_call"
    """The answer calls a tool that is not there, or with wrong arguments."""


class HardCase(_Frozen):
    """Signs that a request is too hard for its model, and the stronger model that gets it
    then. The hard limits, the tests and the budgets count for that model, too."""

    id: Id
    name: str
    tasks: tuple[str, ...] = ()
    """Empty: every task."""
    to: Id
    least_confidence: Annotated[float, Field(gt=0, lt=1)] | None = None
    """None: the confidence of the model does not count."""
    checks: tuple[Check, ...] = ()
    unfamiliar: bool = False
    """Also a question that is unlike the training data of a tuned model."""


class Policy(_Frozen):
    version_id: str
    number: int
    tasks: tuple[str, ...] = ()
    """Every task that an agent can name."""
    data_classes: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    user_groups: tuple[str, ...] = ()
    """The values that this policy knows. Any other value, such as "Personal" instead of
    "personal", counts as missing."""
    limits: tuple[HardLimit, ...] = ()
    task_rules: tuple[TaskRule, ...] = ()
    rules: tuple[Rule, ...] = ()
    """In the written order. The first one that fits decides."""
    conversation_minutes: Annotated[int, Field(ge=0, le=1440)] = 60
    """How long after its last request a conversation stays with its model. 0: not at all."""
    hard_cases: tuple[HardCase, ...] = ()
    """In the written order. The first one for the task decides."""


class Move(_Frozen):
    """One task on its way from one model to another, in steps. It counts for each request
    that would go to one of the two, and it never lifts a hard limit."""

    id: Id
    """Also the seed of the assignment, so a conversation keeps its side."""
    step: Annotated[int, Field(ge=1)]
    """Counts the steps, so that each request is counted for the step that chose its model."""
    task: str
    from_target_id: Id
    to_target_id: Id
    percent: Annotated[int, Field(ge=1, le=100)]
    """The share of the conversations that goes to the new model."""
    sample_percent: Annotated[int, Field(ge=0, le=100)] = 0
    """The engine scores this share of the answers of the new model. Until it fetches them,
    they wait in memory with their question. They never get to the disk."""

    @model_validator(mode="after")
    def _two_models(self) -> Self:
        if self.from_target_id == self.to_target_id:
            raise ValueError("a move needs two different targets")
        return self


class Shadow(_Frozen):
    """A second model answers a share of the requests of a task, too. No caller ever gets
    such an answer. Hard limits, tests and budgets count for it as for any other model."""

    id: Id
    """Also the seed of the draw."""
    task: str
    target_id: Id
    percent: Annotated[int, Field(ge=1, le=100)]
    keeps_texts: bool = False
    """The engine scores both answers. Until it fetches them, they wait in memory with their
    question. They never get to the disk."""


#: So many numbers stand for all words in a router model. Several words share one (proposed).
WORD_NUMBERS = 4096


class LearnedModel(_Frozen):
    target_id: Id
    version_id: str | None = None
    """Another version of a tuned model has no results yet, also under the same name."""
    cost_factor: Annotated[float, Field(gt=0)] = 1
    """What its answers cost in the tests, for each unit of an estimate with
    ``decide.USUAL_OUTPUT_TOKENS``."""


class BetterThanRule(_Frozen):
    """Hard limits leave some requests fewer models. So each rule was compared with the router
    model once for every set of models that a request can choose from."""

    rule_id: Id
    target_ids: Annotated[tuple[Id, ...], Field(min_length=2)]


class Learned(_Frozen):
    """A small model that was trained with test results, see ``learned.py``. It chooses only
    between models that the policy, the hard limits and the tests allow for this request."""

    id: Id
    task: str
    better: Annotated[tuple[BetterThanRule, ...], Field(min_length=1)]
    """Where it did better than the rule, on cases that it had not seen. It rests otherwise."""
    models: Annotated[tuple[LearnedModel, ...], Field(min_length=2)]
    """Those with results. While it chooses, any other model comes after all of these."""
    votes: Annotated[int, Field(ge=1, le=100)]
    least_confidence: Annotated[float, Field(gt=0, le=1)]
    """When a smaller share of the votes finds a model better than that of the rule, the rule
    decides."""
    wrong_picos: Annotated[int, Field(gt=0)]
    """What one wrong answer costs the customer."""
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    familiar: Familiar
    """What the cases of the tests looked like."""
    words: Annotated[str, Field(pattern=r"^[A-Za-z0-9+/]+=*$")]
    """One signed byte for each number of a word, model and vote, in base64."""
    scales: tuple[float, ...]
    """One for each model and vote. A byte times its scale is a weight."""
    starts: tuple[float, ...]
    facts: tuple[tuple[float, ...], ...]
    """The weights of the length and the other facts, for each model and vote."""

    @model_validator(mode="after")
    def _sizes(self) -> Self:
        columns = len(self.models) * self.votes
        if {len(self.scales), len(self.starts), len(self.facts)} != {columns}:
            raise ValueError("a router model needs its weights for each model and vote")
        if any(len(weights) != 3 for weights in self.facts):
            raise ValueError("a router model knows three facts about a question")
        try:
            size = len(base64.b64decode(self.words, validate=True))
        except binascii.Error:
            size = 0
        if size != WORD_NUMBERS * columns:
            raise ValueError("the weights of a router model are not complete")
        _unique("model", [model.target_id for model in self.models])
        return self


class Budget(_Frozen):
    """A hard limit on money. It belongs to an agent, a project, a model line or a shadow."""

    id: Id
    name: str
    agent_id: str | None = None
    project_id: str | None = None
    line_id: str | None = None
    shadow_id: str | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    limit_picos: Annotated[int, Field(ge=0)]
    """In millionths of a micro-unit, like every exact amount here."""
    used_picos: int
    """What the ledger has counted, and what it holds for work of other parts of the app."""
    month: Annotated[str, Field(pattern=r"^\d{4}-\d{2}$")] | None = None
    """The month in UTC that ``used_picos`` is for. The next one starts with nothing used.
    None: this budget never starts again."""
    cheaper_model: str | None = None
    """The catalogue ID of the only model that is allowed above ``switch_at_picos``."""
    switch_at_picos: int | None = None

    @model_validator(mode="after")
    def _has_one_owner(self) -> Self:
        if [self.agent_id, self.project_id, self.line_id, self.shadow_id].count(None) != 3:
            raise ValueError("a budget belongs to one agent, project, model line or shadow")
        return self

    def used_in(self, month: str) -> int:
        """What the ledger knows about this month."""
        return 0 if self.month is not None and self.month < month else self.used_picos

    def covers(
        self,
        *,
        agent_id: str | None,
        project_id: str | None,
        line_id: str | None,
        shadow_id: str | None = None,
    ) -> bool:
        return (
            (self.agent_id is not None and self.agent_id == agent_id)
            or (self.project_id is not None and self.project_id == project_id)
            or (self.line_id is not None and self.line_id == line_id)
            or (self.shadow_id is not None and self.shadow_id == shadow_id)
        )


class Budgets(_Frozen):
    each: tuple[Budget, ...] = ()
    counted_instance: str | None = None
    """The start of the gateway, and the number of its last entry, that the amounts
    include. The gateway adds everything after that by itself."""
    counted_number: Annotated[int, Field(ge=0)] = 0


class Settings(_Frozen):
    schema_name: Annotated[Literal["nx.gateway/v1"], Field(alias="schema")] = "nx.gateway/v1"
    revision: Annotated[int, Field(ge=0)] = 0
    listen: Listen = Listen()
    limits: Limits = Limits()
    timeouts: Timeouts = Timeouts()
    fallback: Fallback = Fallback()
    targets: tuple[Target, ...] = ()
    agents: tuple[Agent, ...] = ()
    keys: tuple[Key, ...] = ()
    policy: Policy | None = None
    """None: every request goes to the model of its agent."""
    moves: tuple[Move, ...] = ()
    """One for each task at most."""
    shadows: tuple[Shadow, ...] = ()
    """One for each task at most."""
    learned: tuple[Learned, ...] = ()
    """One for each task at most."""
    budgets: Budgets | None = Budgets()
    """None: the ledger cannot be read now. The gateway goes on with the amounts that it
    has. When it has none, no model gets a request that costs money."""
    expected_passages: frozenset[str] = frozenset()
    """Digests of passages that repeat, and a person said that this is right."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        targets = _unique("target", [t.id for t in self.targets])
        agents = _unique("agent", [a.id for a in self.agents])
        _unique("agent address", [a.slug for a in self.agents])
        _unique("key", [k.id for k in self.keys])
        _unique("key digest", [k.digest for k in self.keys])
        for agent in self.agents:
            if agent.target_id is not None and agent.target_id not in targets:
                raise ValueError(f"agent {agent.id} names the unknown target {agent.target_id}")
        for key in self.keys:
            if key.agent_id not in agents:
                raise ValueError(f"key {key.id} names the unknown agent {key.agent_id}")
        for rule in self.policy.rules if self.policy else ():
            if unknown := set(rule.candidates) - targets:
                raise ValueError(f"rule {rule.id} names unknown targets {sorted(unknown)}")
        for hard in self.policy.hard_cases if self.policy else ():
            if hard.to not in targets:
                raise ValueError(f"hard case {hard.id} names the unknown target {hard.to}")
        _unique("budget", [budget.id for budget in self.budgets.each] if self.budgets else [])
        _unique("moving task", [move.task for move in self.moves])
        for move in self.moves:
            if unknown := {move.from_target_id, move.to_target_id} - targets:
                raise ValueError(f"move {move.id} names unknown targets {sorted(unknown)}")
        _unique("task with a router model", [learned.task for learned in self.learned])
        _unique("task in shadow", [shadow.task for shadow in self.shadows])
        for shadow in self.shadows:
            if shadow.target_id not in targets:
                raise ValueError(f"shadow {shadow.id} names the unknown target {shadow.target_id}")
        return self

    @cached_property
    def expensive(self) -> frozenset[str]:
        """The models whose use is watched: all frontier models, and those to which a rule
        sends the hard cases."""
        frontier = {t.id for t in self.targets if t.kind is ModelKind.FRONTIER}
        return frozenset(frontier | {h.to for h in (self.policy.hard_cases if self.policy else ())})


class Bundle(_Frozen):
    """What the engine sends: the settings, and beside them the keys of the services.

    The keys stay in memory. Only ``settings`` is ever written to disk.
    """

    settings: Settings
    secrets: dict[str, SecretStr] = {}


def version() -> str:
    """Of the gateway and of the form of its settings. An engine that finds a gateway of
    another version starts a new one, which understands its settings."""
    form = json.dumps(Bundle.model_json_schema(), sort_keys=True)
    return f"{__version__}+{hashlib.sha256(form.encode()).hexdigest()[:12]}"


def _unique(what: str, values: list[str]) -> set[str]:
    found = set(values)
    if len(found) != len(values):
        raise ValueError(f"the same {what} appears twice")
    return found
