"""Which model gets a request, and why.

This file does no input or output, and it asks no clock. The gateway uses it for real
requests, and the engine for its test field, so both always give the same answer.

The order never changes: hard limits, then passed tests, then price. What is too expensive
for the rest of a budget falls out, and the next model gets the request. A request that no
rule fits, or whose task nobody recognises, stays with the model of its agent.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from nx_gateway.learned import Chances
from nx_gateway.settings import (
    LOCAL_REGION,
    Agent,
    Choose,
    HardCase,
    HardLimit,
    Key,
    Learned,
    Match,
    ModelKind,
    Move,
    Policy,
    Price,
    Proof,
    Rates,
    Rule,
    Settings,
    Shadow,
    Target,
)
from nx_gateway.signals import SignalKind

#: The answer length to compare prices with, when the request states no limit (proposed).
USUAL_OUTPUT_TOKENS = 500
#: For the price before the model has counted: an estimate, and it is only used to compare.
BYTES_PER_TOKEN = 4

PICOS_PER_MICRO = 1_000_000

#: What an agent can say about a request, and where the policy lists the known values.
_DETAILS = {"data_class": "data_classes", "region": "regions", "user_group": "user_groups"}


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    """What a decision depends on. It holds no text of the request."""

    agent_id: str
    at: datetime
    id: str | None = None
    """Says which model a request without a conversation gets while its task moves."""
    conversation: str | None = None
    """The name that the agent gives it. All its requests get the same model then."""
    named_task: str | None = None
    """What the agent says. The key decides if it may."""
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None
    has_tools: bool = False
    input_tokens: int | None = None
    max_output_tokens: int | None = None
    counted_tokens: int | None = None
    """How long the request is, when a model has counted it already."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Bond:
    """The model that a conversation is with, see ``conversations.py``."""

    target_id: str
    ended: str | None = None
    """Why it does not count any more."""
    version_id: str | None = None
    move_id: str | None = None
    """The move that chose this model."""
    raised_by: str | None = None
    """The rule for hard cases that chose this model."""
    tokens: int | None = None
    """How long the conversation is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Step:
    """What this request does to its conversation."""

    kept: bool
    from_target_id: str
    reason_code: str | None = None
    """Why it got another model."""
    reason: str = ""


class Verdict(StrEnum):
    CHOSEN = "chosen"
    NOT_NEEDED = "not_needed"
    REFUSED = "refused"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    target_id: str
    verdict: Verdict
    reason_code: str
    reason: str
    proof: Proof | None = None
    cost_picos: int | None = None
    """The estimate for this request, in millionths of a micro-unit."""
    currency: str | None = None
    price_id: str | None = None


@dataclass(frozen=True, slots=True)
class Moving:
    """The side that a request got while its task moves in steps."""

    id: str
    step: int
    to_new: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Stronger:
    """Where a hard case goes, for a request that would begin at another model."""

    rule_id: str
    candidate: Candidate
    """Refused when this request may not go to the stronger model."""
    signal: SignalKind | None = None
    """Why it goes there at once. None: it is no hard case so far."""
    stays: bool = False
    """The conversation was a hard case before, so it is there already."""

    @property
    def is_first(self) -> bool:
        return self.stays or self.signal is not None

    @property
    def may_answer(self) -> bool:
        return self.candidate.verdict is not Verdict.REFUSED


@dataclass(frozen=True, slots=True, kw_only=True)
class Advice:
    """What the router model says about a question."""

    learned_id: str
    target_id: str
    """The model with the lowest expected cost, with that of a wrong answer."""
    confidence: float
    """The share of its votes that find this model better than the one of the rule."""
    is_familiar: bool
    decided: bool
    """False: it was not sure enough, so the rule decided."""
    chances: Mapping[str, float]
    """How likely a good answer is, for each model that it knows, also a forbidden one."""

    def as_dict(self) -> dict[str, Any]:
        values = {**asdict(self), "confidence": round(self.confidence, 3)}
        values["chances"] = {name: round(value, 3) for name, value in self.chances.items()}
        return values


@dataclass(frozen=True, slots=True, kw_only=True)
class Decision:
    policy_version_id: str | None
    policy_number: int | None
    task: str | None
    unknown_task: bool
    """The agent named a task that the policy does not know."""
    rule_ids: tuple[str, ...]
    """Every rule that fits, in the written order. The first one decided."""
    limit_ids: tuple[str, ...]
    """The hard limits that counted for this request."""
    candidates: tuple[Candidate, ...]
    plan: tuple[str, ...]
    """The allowed models, in the order in which they are tried."""
    reason: str
    details: Mapping[str, str | None]
    """The data class, the region and the user group that counted. None: not said."""
    unknown_details: tuple[str, ...]
    """Where the agent said something that the policy does not know. The word itself is not
    kept, because it comes from outside and could be anything."""
    moving: Moving | None = None
    """None when no move counted for this request."""
    step: Step | None = None
    """None for the first request of a conversation."""
    stronger: Stronger | None = None
    """None when no rule for hard cases fits, or when its model is the first one anyway."""
    advice: Advice | None = None
    """None when no router model was asked."""

    def as_dict(self, book: Book) -> dict[str, Any]:
        """For the log. The names go along, because a model can get another one later."""
        values = asdict(self)
        for name in ("details", "moving", "step", "stronger", "advice"):
            del values[name]
        for candidate in values["candidates"]:
            target = book.targets[candidate["target_id"]]
            candidate["target_name"], candidate["kind"] = target.name, target.kind.value
            candidate["version_id"] = target.version_id
            if (proof := candidate["proof"]) is not None:
                at = proof.decided_at
                candidate["proof"] = {
                    "evaluation_id": proof.evaluation_id,
                    "decided_at": at.isoformat() if at is not None else None,
                }
        return values


class TaskNotAllowedError(Exception):
    """The key is not for the task that the agent names."""


@dataclass(frozen=True, slots=True)
class Book:
    """The settings, ready to look things up in."""

    settings: Settings
    targets: Mapping[str, Target] = field(init=False)
    agents: Mapping[str, Agent] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "targets", {t.id: t for t in self.settings.targets})
        object.__setattr__(self, "agents", {a.id: a for a in self.settings.agents})


def decide(
    book: Book,
    request: Request,
    key: Key | None = None,
    *,
    used: Mapping[str, int] | None = None,
    expensive_later: bool = False,
    bond_for: Callable[[str | None], Bond] | None = None,
    signal: SignalKind | None = None,
    chances_for: Callable[[Learned], Chances | None] | None = None,
) -> Decision:
    """Raises TaskNotAllowedError. When nothing is allowed, ``plan`` is empty.

    ``used`` says how much of each budget is used by now. Without it, the amounts in the
    settings count. ``expensive_later``: the key has used up its limit for the expensive
    models. ``bond_for`` is there from the second request of a conversation on, and
    says which model the conversation is with, for a task. ``signal`` says that this request
    is a hard case. It never lifts a limit, a test or a budget. ``chances_for`` lets a router
    model read the question. It is only called when there is something to choose.
    """
    agent = book.agents[request.agent_id]
    request = _as_set_for(agent, request)
    policy = book.settings.policy or Policy(version_id="", number=0)
    task, unknown = _recognise(policy, request, key)
    bond = bond_for(task) if bond_for is not None else None
    if bond is not None and bond.ended is None:
        bond = _still_counts(book, bond)
    said = {name: getattr(request, name) for name in _DETAILS}
    known = {name: _known(policy, agent, name, value) for name, value in said.items()}
    limits = _bounds(policy, agent, request, task)
    fitting = [rule for rule in policy.rules if _fits(rule.when, request, task)]
    rule = fitting[0] if fitting else None

    candidates = _by_rule(book, rule, request, task, limits) if rule is not None else []
    if agent.target_id is not None and agent.target_id not in {
        c.target_id for c in candidates if c.verdict is not Verdict.REFUSED
    }:
        # A model without proof is no candidate of the rule. As the usual model of the agent
        # it still answers, because that is where the traffic is today.
        candidates = [c for c in candidates if c.target_id != agent.target_id]
        candidates.append(_usual(book.targets[agent.target_id], request, task, limits))
    if rule is not None and rule.last is not None:
        # Behind every other model, also the usual one of the agent.
        candidates.sort(key=lambda c: c.target_id == rule.last)
    learned, advice = _learned_for(book, rule, task), None
    if learned is not None and rule is not None:
        costs = costs_to_choose(book, learned, rule, request, candidates)
        if any(b.rule_id == rule.id and costs.keys() == {*b.target_ids} for b in learned.better):
            candidates = _without_results_last(costs, rule, candidates)
            if chances_for is not None and (bond is None or bond.ended is not None):
                candidates, advice = _advised(learned, costs, candidates, chances_for)
    candidates, moving, moving_reason = _in_steps(book, request, task, limits, candidates, bond)
    first = next((c.target_id for c in candidates if c.verdict is not Verdict.REFUSED), None)
    limit = key.expensive_per_hour if key is not None and expensive_later else None
    means = _Means(used or {}, limit)
    stronger = _stronger(book, agent, request, task, limits, means, bond)
    if stronger is not None and stronger.stays:
        others = [c for c in candidates if c.target_id != stronger.candidate.target_id]
        candidates = [stronger.candidate, *others]
    if bond is not None:
        candidates = _with_its_model_first(book, request, bond, candidates)
    if stronger is not None and not stronger.stays:
        begins = next((c for c in candidates if c.verdict is not Verdict.REFUSED), None)
        if begins is None or begins.target_id == stronger.candidate.target_id:
            stronger = None
        elif signal is not None and stronger.may_answer:
            code, why = _HARD[signal]
            gets_it = replace(stronger.candidate, reason_code=code, reason=why)
            stronger = replace(stronger, signal=signal, candidate=gets_it)
            others = [c for c in candidates if c.target_id != gets_it.target_id]
            candidates = [gets_it, *others]

    wanted = [c.target_id for c in candidates if c.verdict is not Verdict.REFUSED]
    candidates = [_within_means(book, agent, request, candidate, means) for candidate in candidates]
    allowed = [c for c in candidates if c.verdict is not Verdict.REFUSED]
    reason = moving_reason
    if not moving_reason or not allowed or allowed[0].reason_code in _GETS_HARD_CASES:
        reason = _summary(book, rule, fitting, task, unknown, allowed, candidates)
    if allowed:
        too_expensive = wanted[: wanted.index(allowed[0].target_id)]
        if too_expensive:
            names = " and ".join(f"“{book.targets[t].name}”" for t in too_expensive)
            reason += f" A budget does not allow {names} now."
        if bond is not None and allowed[0].target_id == bond.target_id != first:
            name = book.targets[bond.target_id].name
            reason += f" This conversation is with “{name}” already, so it stays there."
        if advice is not None and not advice.decided:
            why = "was not sure" if advice.is_familiar else "does not know such questions"
            reason += f" The router model {why}, so the rule decided."
        chosen = replace(allowed[0], verdict=Verdict.CHOSEN)
        candidates[candidates.index(allowed[0])] = chosen
    return Decision(
        policy_version_id=policy.version_id or None,
        policy_number=policy.number or None,
        task=task,
        unknown_task=unknown,
        rule_ids=tuple(r.id for r in fitting),
        limit_ids=tuple(limit.id for limit in limits.limits),
        candidates=tuple(candidates),
        plan=tuple(c.target_id for c in allowed),
        reason=reason,
        details=known,
        unknown_details=tuple(n for n in said if said[n] is not None and known[n] is None),
        moving=moving,
        step=_step(book, bond, candidates, allowed[0].target_id, stronger)
        if bond and allowed
        else None,
        stronger=stronger,
        advice=advice,
    )


def after_failures(
    decision: Decision, book: Book, failed: Mapping[str, tuple[str, str]], answered_by: str | None
) -> Decision:
    """The decision with what came of it. ``failed`` has the code and the reason of each
    model that was tried, or skipped because it is paused, and gave no answer."""

    def outcome(candidate: Candidate) -> Candidate:
        if candidate.target_id in failed:
            code, reason = failed[candidate.target_id]
            return replace(candidate, verdict=Verdict.FAILED, reason_code=code, reason=reason)
        if candidate.target_id == answered_by:
            return replace(candidate, verdict=Verdict.CHOSEN)
        return candidate

    reason = decision.reason
    if answered_by is not None:
        names = [f"“{book.targets[t].name}”" for t in decision.plan if t in failed]
        reason += f" {' and '.join(names)} gave no answer, so"
        reason += f" “{book.targets[answered_by].name}” got the request."
    return replace(
        decision, candidates=tuple(outcome(c) for c in decision.candidates), reason=reason
    )


def for_shadow(
    book: Book,
    request: Request,
    task: str,
    shadow: Shadow,
    *,
    used: Mapping[str, int] | None = None,
) -> Candidate:
    """Whether the model in shadow may get this request. Everything counts that counts for a
    model whose answers people see. A shadow that costs money needs a budget of its own."""
    agent, target = book.agents[request.agent_id], book.targets[shadow.target_id]
    request = _as_set_for(agent, request)
    policy = book.settings.policy or Policy(version_id="", number=0)
    if (forbidden := _forbidden(target, _bounds(policy, agent, request, task))) is not None:
        return forbidden
    if (proof := _proof(target, task)) is None:
        return _not_passed(target.id, task)
    tokens = request.counted_tokens or request.input_tokens
    if is_too_long(target, tokens, request.max_output_tokens):
        return _refused(target.id, *too_long(target))
    candidate = _priced(target, request, proof)
    budgets = book.settings.budgets.each if book.settings.budgets is not None else ()
    is_free = target.adds_no_cost or candidate.cost_picos == 0
    if not is_free and all(budget.shadow_id != shadow.id for budget in budgets):
        return _refused(target.id, "router.budget_unknown", "This shadow has no budget.")
    return _within_budgets(book, agent, request, candidate, used or {}, shadow=shadow)


def is_drawn(seed: str, percent: int, request_id: str) -> bool:
    """``seed`` is the ID of the shadow or the move that wants a share of the requests."""
    return _number_from(f"{seed}\n{request_id}".encode()) < percent * 100


def stays_here(book: Book, request: Request, task: str | None) -> bool:
    """A hard limit says where this request may be processed. So its texts must not go to
    any other place either, for example to be scored."""
    agent = book.agents[request.agent_id]
    request = _as_set_for(agent, request)
    policy = book.settings.policy or Policy(version_id="", number=0)
    bounds = _bounds(policy, agent, request, task)
    return bounds.region is not None or any(
        limit.regions is not None or limit.kinds is not None for limit in bounds.limits
    )


def _as_set_for(agent: Agent, request: Request) -> Request:
    """What the user has set for an agent counts more than what the agent says."""
    return replace(
        request,
        data_class=agent.data_class or request.data_class,
        region=agent.region or request.region,
        user_group=agent.user_group or request.user_group,
    )


def _known(policy: Policy, agent: Agent, name: str, value: str | None) -> str | None:
    is_known = value in getattr(policy, _DETAILS[name]) or value == getattr(agent, name)
    return value if is_known else None


# The task


def _recognise(policy: Policy, request: Request, key: Key | None) -> tuple[str | None, bool]:
    allowed = key.tasks if key is not None else None
    if allowed is not None and len(allowed) == 1:
        # The key is for one task only, so that is the task, whatever the agent says.
        return allowed[0], False
    named = request.named_task
    if named is not None and named in policy.tasks:
        if allowed is not None and named not in allowed:
            raise TaskNotAllowedError(named)
        return named, False
    for rule in policy.task_rules:
        if (
            (not rule.agents or request.agent_id in rule.agents)
            and (not rule.names or named in rule.names)
            and (rule.has_tools is None or rule.has_tools is request.has_tools)
            and (allowed is None or rule.task in allowed)
        ):
            return rule.task, False
    if allowed is not None:
        raise TaskNotAllowedError(named or "")
    return None, named is not None


# Limits and rules


def _values(request: Request, task: str | None) -> tuple[tuple[str, str | None], ...]:
    return (
        ("agents", request.agent_id),
        ("tasks", task),
        ("data_classes", request.data_class),
        ("regions", request.region),
        ("user_groups", request.user_group),
    )


def _fits(when: Match, request: Request, task: str | None) -> bool:
    """A rule gives something, so a value that is missing does not fit."""
    return all(
        not (wanted := getattr(when, name)) or value in wanted
        for name, value in _values(request, task)
    )


def _counts(policy: Policy, limit: HardLimit, request: Request, task: str | None) -> bool:
    """A limit protects something, so a value that is missing counts as the strictest.
    So does a value that the policy does not know: it could be a misspelt one."""

    def counts(name: str, value: str | None) -> bool:
        wanted = getattr(limit.when, name)
        if not wanted or value is None or value in wanted:
            return True
        return name != "agents" and value not in getattr(policy, name)

    return all(counts(name, value) for name, value in _values(request, task))


@dataclass(frozen=True, slots=True)
class _Bounds:
    """The hard limits of one request."""

    limits: tuple[HardLimit, ...]
    region: str | None
    known_region: str | None


def _bounds(policy: Policy, agent: Agent, request: Request, task: str | None) -> _Bounds:
    return _Bounds(
        limits=tuple(li for li in policy.limits if _counts(policy, li, request, task)),
        region=request.region,
        known_region=_known(policy, agent, "region", request.region),
    )


def _broken_limit(target: Target, bounds: _Bounds) -> tuple[str, str] | None:
    """The first hard limit that forbids this model, as a code and a sentence."""
    where = f"“{target.region}”" if target.region else "an unknown region"
    if target.region != LOCAL_REGION:
        if bounds.region is not None and target.region != bounds.region:
            place = "a region that the policy does not know"
            if bounds.known_region is not None:
                place = f"“{bounds.known_region}”"
            return (
                "router.region_not_allowed",
                f"The request must stay in {place}, and this model runs in {where}.",
            )
        for limit in bounds.limits:
            if limit.regions is not None and target.region not in limit.regions:
                return (
                    "router.region_not_allowed",
                    f"The limit “{limit.name}” does not allow {where}.",
                )
    for limit in bounds.limits:
        if limit.kinds is not None and target.kind not in limit.kinds:
            return (
                "router.kind_not_allowed",
                f"The limit “{limit.name}” does not allow {target.kind} models.",
            )
    return None


# The candidates


def _refused(target_id: str, code: str, reason: str) -> Candidate:
    return Candidate(target_id=target_id, verdict=Verdict.REFUSED, reason_code=code, reason=reason)


def _forbidden(target: Target, limits: _Bounds) -> Candidate | None:
    if (broken := _broken_limit(target, limits)) is not None:
        return _refused(target.id, *broken)
    if target.refusal is not None:
        return _refused(target.id, target.refusal.code, target.refusal.reason)
    return None


def _proof(target: Target, task: str | None) -> Proof | None:
    return next((p for p in target.proofs if p.task == task), None)


def _not_passed(target_id: str, task: str) -> Candidate:
    reason = f"This model has not passed the tests for “{task}”."
    return _refused(target_id, "router.not_passed", reason)


def _by_rule(
    book: Book, rule: Rule, request: Request, task: str | None, limits: _Bounds
) -> list[Candidate]:
    """The models of a rule: the allowed ones in the order to try them, then the others."""
    allowed: list[Candidate] = []
    refused: list[Candidate] = []
    for target_id in rule.candidates:
        target = book.targets[target_id]
        if (forbidden := _forbidden(target, limits)) is not None:
            refused.append(forbidden)
            continue
        proof = _proof(target, task)
        if task is None:
            reason = "Nobody recognised the task, so no test speaks for this model."
            refused.append(_refused(target_id, "router.task_unknown", reason))
        elif proof is None:
            refused.append(_not_passed(target_id, task))
        else:
            allowed.append(_priced(target, request, proof))
    reason = "It passed the tests. The rule keeps it for the end, after every other model."
    pinned = [
        replace(c, reason_code="router.last_model", reason=reason)
        for c in allowed
        if c.target_id == rule.last
    ]
    allowed = [c for c in allowed if c.target_id != rule.last]
    if rule.choose is Choose.CHEAPEST:
        allowed = _cheapest_first(allowed)
    else:
        allowed = [
            replace(c, reason_code="router.in_order", reason=f"Number {n} in the written order.")
            for n, c in enumerate(allowed, 1)
        ]
    return allowed + pinned + refused


def _cheapest_first(allowed: list[Candidate]) -> list[Candidate]:
    """Known prices first, the lowest at the top. The written order decides between
    equals, and between prices in two currencies, which nobody can compare."""
    currencies = {c.currency for c in allowed if c.currency is not None}
    if len(currencies) > 1:  # A model that costs nothing has no currency, and always fits in.
        reason = "The prices are in different currencies, so the written order decides."
        return [replace(c, reason_code="router.currencies_differ", reason=reason) for c in allowed]
    priced = sorted(
        (c for c in allowed if c.cost_picos is not None), key=lambda c: c.cost_picos or 0
    )
    unpriced = [c for c in allowed if c.cost_picos is None]
    result = []
    for number, candidate in enumerate(priced, 1):
        reason = f"It passed the tests, and is number {number} by price."
        if number == 1:
            reason = "It passed the tests, and has the lowest known price."
        result.append(replace(candidate, reason_code="router.price", reason=reason))
    reason = "It passed the tests, but its price is not known, so it comes after the others."
    return result + [
        replace(c, reason_code="router.price_unknown", reason=reason) for c in unpriced
    ]


def _usual(target: Target, request: Request, task: str | None, limits: _Bounds) -> Candidate:
    if (forbidden := _forbidden(target, limits)) is not None:
        return forbidden
    proof = _proof(target, task)
    if target.kind is ModelKind.TUNED and task is not None and proof is None:
        # A tuned model knows one task. It never gets another one, not even as the usual model.
        return _not_passed(target.id, task)
    return replace(
        _priced(target, request, proof),
        reason_code="router.usual_model",
        reason="It is the usual model of this agent.",
    )


# A router model

LEARNED = "router.learned"


def _learned_for(book: Book, rule: Rule | None, task: str | None) -> Learned | None:
    """It rests while its task moves in steps, because the steps need their own shares."""
    if rule is None or any(move.task == task for move in book.settings.moves):
        return None
    return next(
        (one for one in book.settings.learned if one.task == task),
        None,
    )


def costs_to_choose(
    book: Book, learned: Learned, rule: Rule, request: Request, candidates: Sequence[Candidate]
) -> dict[str, float]:
    """The models that it can choose, with what an answer costs: those that the rule names and
    does not keep for the end. They are allowed, passed the tests, are still the same as in its
    training, and have a price that can be compared.

    How long the answers of each model are is known from the tests. So the longest answer that
    the agent allows does not count here."""
    factors = {(model.target_id, model.version_id): model.cost_factor for model in learned.models}
    usual, costs = replace(request, max_output_tokens=None), {}
    for candidate in candidates:
        name = candidate.target_id
        # The usual model of the agent may still answer without having passed. That is no choice.
        if candidate.verdict is Verdict.REFUSED or candidate.proof is None:
            continue
        if name not in rule.candidates or name == rule.last:
            continue
        target = book.targets[name]
        factor = factors.get((target.id, target.version_id))
        priced = _priced(target, usual, None)
        if factor is None or priced.cost_picos is None:
            continue
        if priced.currency in (None, learned.currency):
            costs[target.id] = factor * priced.cost_picos
    return costs


def _without_results_last(
    costs: Mapping[str, float], rule: Rule, candidates: list[Candidate]
) -> list[Candidate]:
    """A model that joins the rule gets no request before the router model has results of it.
    It only helps out when all others fail."""
    allowed = [c for c in candidates if c.verdict is not Verdict.REFUSED]
    is_new = {t for t in rule.candidates if t != rule.last} - costs.keys()
    reason = "The router model has no test results of it yet, so it comes after all others."
    return [
        *(c for c in allowed if c.target_id not in is_new),
        *(
            replace(c, reason_code="router.no_results_yet", reason=reason)
            for c in allowed
            if c.target_id in is_new
        ),
        *(c for c in candidates if c.verdict is Verdict.REFUSED),
    ]


def _advised(
    learned: Learned,
    costs: Mapping[str, float],
    candidates: list[Candidate],
    chances_for: Callable[[Learned], Chances | None],
) -> tuple[list[Candidate], Advice | None]:
    """The chosen model first, if the router model is sure of it. All others keep the order of
    the rule."""
    found = chances_for(learned)
    if found is None:
        return candidates, None

    def with_mistakes(target_id: str, chance: float) -> float:
        return costs[target_id] + (1 - chance) * learned.wrong_picos

    means = {name: sum(votes) / len(votes) for name, votes in found.of.items()}
    chosen = min(costs, key=lambda t: with_mistakes(t, means[t]))
    of_rule = next(c.target_id for c in candidates if c.target_id in costs)
    votes = zip(found.of[chosen], found.of[of_rule], strict=True)
    better = sum(with_mistakes(chosen, a) < with_mistakes(of_rule, b) for a, b in votes)
    confidence = better / learned.votes if chosen != of_rule else 1.0
    decided = found.is_familiar and confidence >= learned.least_confidence
    advice = Advice(
        learned_id=learned.id,
        target_id=chosen,
        confidence=confidence,
        is_familiar=found.is_familiar,
        decided=decided,
        chances=means,
    )
    if not decided:
        return candidates, advice
    reason = "The router model expects the best answer for its price from it."
    first = next(c for c in candidates if c.target_id == chosen)
    others = [c for c in candidates if c is not first]
    return [replace(first, reason_code=LEARNED, reason=reason), *others], advice


# Conversations

CONVERSATION_ENDED = "router.conversation_ended"
CONVERSATION_OTHER_TASK = "router.conversation_other_task"
_ENDED = {
    CONVERSATION_ENDED: "Its last request, or its start, was too long ago.",
    CONVERSATION_OTHER_TASK: "This request is for another task.",
    "router.move_ended": "The move that gave it this model has ended.",
    "router.version_switched": "Another version of the model is live now.",
    "router.model_gone": "This model is not there any more.",
}


def _still_counts(book: Book, bond: Bond) -> Bond:
    target = book.targets.get(bond.target_id)
    ended = None
    if target is None:
        ended = "router.model_gone"
    elif target.version_id != bond.version_id:
        # The name of a model line stands for the version that is live.
        ended = "router.version_switched"
    elif bond.move_id is not None and all(m.id != bond.move_id for m in book.settings.moves):
        ended = "router.move_ended"
    return replace(bond, ended=ended)


def is_too_long(target: Target, tokens: int | None, max_output_tokens: int | None) -> bool:
    """Whether a conversation of this length is longer than the model can read."""
    if target.context_tokens is None or tokens is None:
        return False
    return tokens + (max_output_tokens or 0) > target.context_tokens


def too_long(target: Target) -> tuple[str, str]:
    return (
        "router.conversation_too_long",
        f"The conversation is longer than this model can read ({target.context_tokens:,} tokens).",
    )


def _with_its_model_first(
    book: Book, request: Request, bond: Bond, candidates: list[Candidate]
) -> list[Candidate]:
    """Its own model first, if that still counts. Any other one has to be able to read the
    whole conversation. Better to find that out now than from an error."""
    result = []
    for candidate in candidates:
        target = book.targets[candidate.target_id]
        if (
            candidate.verdict is not Verdict.REFUSED
            and candidate.target_id != bond.target_id
            and is_too_long(target, bond.tokens, request.max_output_tokens)
        ):
            candidate = _refused(target.id, *too_long(target))
        result.append(candidate)
    if bond.ended is None:
        # Sorting keeps the order of all others.
        result.sort(key=lambda c: c.target_id != bond.target_id)
    return result


def _step(
    book: Book,
    bond: Bond,
    candidates: Sequence[Candidate],
    chosen: str,
    stronger: Stronger | None,
) -> Step:
    if chosen == bond.target_id and bond.ended != "router.version_switched":
        return Step(kept=True, from_target_id=bond.target_id)
    its_own = next((c for c in candidates if c.target_id == bond.target_id), None)
    code, reason = "router.not_in_policy", "The policy does not name this model any more."
    if bond.ended is not None:
        code, reason = bond.ended, _ENDED[bond.ended]
    elif stronger is not None and stronger.signal is not None:
        code, reason = stronger.candidate.reason_code, stronger.candidate.reason
    elif its_own is not None:
        code, reason = its_own.reason_code, its_own.reason
    return Step(kept=False, from_target_id=bond.target_id, reason_code=code, reason=reason)


# Hard cases

_HARD = {
    SignalKind.LOW_CONFIDENCE: (
        "router.low_confidence",
        "Another model was too unsure of its answer.",
    ),
    SignalKind.FAILED_CHECK: (
        "router.failed_check",
        "The answer of another model did not pass a check.",
    ),
    SignalKind.UNFAMILIAR: (
        "router.unfamiliar",
        "The question is unlike the training data of the tuned model.",
    ),
}
GETS_HARD_CASES = "router.hard_cases"
KEY_LIMIT = "router.key_expensive_limit"
_GETS_HARD_CASES = {GETS_HARD_CASES, *(code for code, _ in _HARD.values())}


def hard_case_for(policy: Policy, task: str | None) -> HardCase | None:
    return next((h for h in policy.hard_cases if not h.tasks or task in h.tasks), None)


def _stronger(
    book: Book,
    agent: Agent,
    request: Request,
    task: str | None,
    limits: _Bounds,
    means: _Means,
    bond: Bond | None,
) -> Stronger | None:
    """The model for hard cases, with everything that also counts for any other model."""
    policy = book.settings.policy
    rule = hard_case_for(policy, task) if policy is not None else None
    if rule is None:
        return None
    target = book.targets[rule.to]
    if target.id == agent.target_id:
        candidate = _usual(target, request, task, limits)
    elif (forbidden := _forbidden(target, limits)) is not None:
        candidate = forbidden
    elif task is None:
        reason = "Nobody recognised the task, so no test speaks for this model."
        candidate = _refused(target.id, "router.task_unknown", reason)
    elif (proof := _proof(target, task)) is None:
        candidate = _not_passed(target.id, task)
    else:
        candidate = _priced(target, request, proof)
    if candidate.verdict is not Verdict.REFUSED:
        candidate = replace(
            candidate, reason_code=GETS_HARD_CASES, reason="It gets the hard cases of this task."
        )
    tokens = request.counted_tokens or (bond.tokens if bond is not None else None)
    if candidate.verdict is not Verdict.REFUSED and is_too_long(
        target, tokens, request.max_output_tokens
    ):
        candidate = _refused(target.id, *too_long(target))
    return Stronger(
        rule_id=rule.id,
        candidate=_within_means(book, agent, request, candidate, means),
        stays=bond is not None
        and bond.ended is None
        and (bond.raised_by, bond.target_id) == (rule.id, rule.to),
    )


# Moving a task in steps


def goes_to_new(move: Move, request: Request) -> bool:
    """The same answer each time, also after a restart. A larger share keeps every
    conversation that already goes to the new model."""
    who = request.conversation or request.id
    if who is None:
        return False
    seed = f"{move.id}\n{request.agent_id}\n{who}".encode()
    return _number_from(seed) < move.percent * 100


def _number_from(seed: bytes) -> int:
    """From 0 to 9,999, and always the same for the same seed."""
    return int.from_bytes(hashlib.sha256(seed).digest()[:8]) % 10_000


def _in_steps(
    book: Book,
    request: Request,
    task: str | None,
    limits: _Bounds,
    candidates: list[Candidate],
    bond: Bond | None,
) -> tuple[list[Candidate], Moving | None, str]:
    """The candidates in their new order, the side of this request, and the reason. A move
    counts only where the policy would choose between the same two models without it, and
    where every hard limit allows the new one."""
    move = next((m for m in book.settings.moves if m.task == task), None)
    first = next((c for c in candidates if c.verdict is not Verdict.REFUSED), None)
    if move is None or first is None:
        return candidates, None, ""
    by_id = {c.target_id: c for c in candidates}
    old, target = by_id.get(move.from_target_id), book.targets[move.to_target_id]
    if (
        first.target_id not in (move.from_target_id, move.to_target_id)
        or old is None
        or old.verdict is Verdict.REFUSED
        or _broken_limit(target, limits) is not None
    ):
        return candidates, None, ""

    names = {t: f"“{book.targets[t].name}”" for t in (move.from_target_id, move.to_target_id)}
    old_name, new_name = names[move.from_target_id], names[move.to_target_id]
    share = (
        f"The task “{task}” moves from {old_name} to {new_name}, which gets {move.percent}% now."
    )
    what = "conversation" if request.conversation is not None else "request"
    others = [c for c in candidates if c is not old and c.target_id != move.to_target_id]
    drawn = to_new = goes_to_new(move, request)
    if bond is not None and bond.ended is None and bond.target_id in names:
        # A larger share is for new conversations. Those that are under way stay.
        to_new = bond.target_id == move.to_target_id
    stays_there = "" if to_new is drawn else ", because it is there already"
    if not to_new:
        stays = replace(
            old,
            reason_code="router.move_old",
            reason=f"It keeps {100 - move.percent}% of this task while the task moves.",
        )
        # The new model stays a fallback where the policy names it.
        new = by_id.get(move.to_target_id)
        order = [stays, *([new] if new is not None else []), *others]
        moving = Moving(move.id, move.step, to_new=False)
        return order, moving, f"{share} This {what} stays with {old_name}{stays_there}."

    assert task is not None
    moving = Moving(move.id, move.step, to_new=True)
    if target.refusal is not None:
        gone = _refused(target.id, target.refusal.code, target.refusal.reason)
    elif (proof := _proof(target, task)) is None:
        gone = _not_passed(target.id, task)
    else:
        gets = replace(
            _priced(target, request, proof),
            reason_code="router.move_new",
            reason=f"It gets {move.percent}% of this task in this step of the move.",
        )
        part = f"This {what} is part of that share{stays_there}."
        return [gets, old, *others], moving, f"{share} {part}"
    reason = f"{share} This {what} is part of that share, but {new_name} cannot answer now."
    return [old, *others, gone], moving, f"{reason} So it stays with {old_name}."


# Prices


def price_at(target: Target, at: datetime) -> Price | None:
    """The price that counts at this time. Two that start on the same day are no price:
    a person has to choose."""
    day = at.astimezone(UTC).date()
    started = [p for p in target.prices if p.starts_on <= day]
    if not started:
        return None
    newest = max(p.starts_on for p in started)
    latest = [p for p in started if p.starts_on == newest]
    return latest[0] if len(latest) == 1 else None


def rates_for(price: Price, input_tokens: int | None) -> Rates:
    chosen = price.rates[0]
    for rates in price.rates[1:]:
        if input_tokens is not None and input_tokens > rates.over_input_tokens:
            chosen = rates
    return chosen


def cost_picos(
    price: Price, input_tokens: int, output_tokens: int, cached_input_tokens: int = 0
) -> int:
    """Exact: tokens × micro-units for 1M tokens is a whole number of picos."""
    rates = rates_for(price, input_tokens)
    cached = min(cached_input_tokens, input_tokens)
    cached_rate = rates.cached_input_micros
    if cached_rate is None:
        cached_rate = rates.input_micros
    return (
        (input_tokens - cached) * rates.input_micros
        + cached * cached_rate
        + output_tokens * rates.output_micros
    )


def _priced(target: Target, request: Request, proof: Proof | None) -> Candidate:
    price = None if target.is_free else price_at(target, request.at)
    candidate = Candidate(
        target_id=target.id,
        verdict=Verdict.NOT_NEEDED,
        reason_code="router.allowed",
        reason="It is allowed.",
        proof=proof,
        cost_picos=0 if target.is_free else None,
    )
    if price is None:
        return candidate
    output_tokens = request.max_output_tokens
    if output_tokens is None:
        output_tokens = USUAL_OUTPUT_TOKENS
    return replace(
        candidate,
        cost_picos=cost_picos(price, request.input_tokens or 0, output_tokens),
        currency=price.currency,
        price_id=price.id,
    )


# Budgets

#: The budget is used, or nearly. Any other refusal for a budget needs a person to repair it.
BUDGET_REACHED = "router.budget_reached"
BUDGET_SWITCH = "router.budget_switch"


def month_of(at: datetime) -> str:
    return f"{at.astimezone(UTC):%Y-%m}"


@dataclass(frozen=True, slots=True)
class _Means:
    used: Mapping[str, int]
    """How much of each budget is used."""
    reached_limit: int | None
    """The limit of the key for the expensive models, when it is used up."""


def _within_means(
    book: Book, agent: Agent, request: Request, candidate: Candidate, means: _Means
) -> Candidate:
    limit = means.reached_limit
    if (
        limit is not None
        and candidate.target_id in book.settings.expensive
        and candidate.verdict is not Verdict.REFUSED
    ):
        return replace(
            candidate,
            verdict=Verdict.REFUSED,
            reason_code=KEY_LIMIT,
            reason=f"This key may ask expensive models {limit:,} times an hour, and it has.",
        )
    return _within_budgets(book, agent, request, candidate, means.used)


def _within_budgets(
    book: Book,
    agent: Agent,
    request: Request,
    candidate: Candidate,
    used: Mapping[str, int],
    *,
    shadow: Shadow | None = None,
) -> Candidate:
    """The rules are those of the ledger, see ``rules.decide`` in the module `cost`. An answer
    in shadow is no work of the agent, so it uses nothing of the agent's budget."""
    target, cost = book.targets[candidate.target_id], candidate.cost_picos
    if candidate.verdict is Verdict.REFUSED or target.adds_no_cost or cost == 0:
        return candidate

    def no(code: str, reason: str) -> Candidate:
        return replace(
            candidate, verdict=Verdict.REFUSED, reason_code=f"router.{code}", reason=reason
        )

    budgets = book.settings.budgets
    if budgets is None:
        return no(
            "budget_unknown",
            "The cost ledger cannot be read, so nobody can say what is left of the budget.",
        )
    month = month_of(request.at)
    for budget in budgets.each:
        if not budget.covers(
            agent_id=agent.id if shadow is None else None,
            project_id=agent.project_id,
            line_id=target.line_id,
            shadow_id=shadow.id if shadow is not None else None,
        ):
            continue
        name = f"The budget “{budget.name}”"
        if cost is None:
            return no("budget_needs_price", f"{name} needs a price, and this model has none.")
        if candidate.currency != budget.currency:
            return no(
                "budget_other_currency",
                f"{name} is in {budget.currency}, and this model costs {candidate.currency}.",
            )
        after = used.get(budget.id, budget.used_in(month)) + cost
        cheaper, switch_at = budget.cheaper_model, budget.switch_at_picos
        if switch_at is not None and target.model_id != cheaper and after > switch_at:
            return no("budget_switch", f"{name} only allows the cheaper model {cheaper} now.")
        if after > budget.limit_picos:
            return no("budget_reached", f"{name} is used up, or too little is left of it.")
    return candidate


# In words


def _summary(
    book: Book,
    rule: Rule | None,
    fitting: Sequence[Rule],
    task: str | None,
    unknown: bool,
    allowed: Sequence[Candidate],
    candidates: Sequence[Candidate],
) -> str:
    if not candidates:
        return "This agent has no model behind its address."
    if not allowed:
        return "No model is allowed for this request."
    first = allowed[0]
    name = book.targets[first.target_id].name
    if first.reason_code in _GETS_HARD_CASES:
        return f"This is a hard case, so “{name}” gets it. {first.reason}"
    if first.reason_code == "router.usual_model":
        if unknown:
            why = "the agent named a task that the policy does not know"
        elif task is None:
            why = "no task was named or recognised"
        elif rule is None:
            why = f"no rule fits the task “{task}”"
        else:
            why = f"no model of the rule “{rule.name}” may answer"
        return f"“{name}” is the usual model of this agent, and {why}."
    also = f" {len(fitting) - 1} more fit." if len(fitting) > 1 else ""
    assert rule is not None
    if first.reason_code == LEARNED:
        return f"The router model chose “{name}” from the rule “{rule.name}”.{also} {first.reason}"
    return f"The rule “{rule.name}” decided for “{name}”.{also} {first.reason}"
