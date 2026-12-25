"""What a draft policy would have done with the requests of the past (RTR-11).

The log holds no text, so no model is asked again. Everything comes from what the log knows
about a request: its task, its details, its tokens, its time and its cost. So each number
says where it comes from:

- known: the draft sends the request to the same model, so its cost and its time are those
  that the log has;
- estimated: another model gets it. Its cost comes from the tokens of then and the price of
  that model, its time from other requests that this model has answered;
- not known: there is no price, or the model has answered too few requests.

The quality comes from the tests of the models, never from these requests.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import Any, cast

from nx_gateway import settings as gateway
from nx_gateway.decide import (
    Bond,
    Book,
    Decision,
    Request,
    TaskNotAllowedError,
    cost_picos,
    decide,
    price_at,
)
from nx_gateway.learned import Chances
from nx_gateway.settings import Learned
from nx_gateway.signals import SignalKind
from nx_gateway.timing import percentile
from sqlalchemy import Row, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import PICOS_PER_MICRO, Money
from nx_engine.contracts.router import DecisionFilter, HardCaseOutcome, Result
from nx_engine.modules.router.decision_log import ROUTER_MODEL
from nx_engine.modules.router.log_queries import IS_REQUEST, narrow
from nx_engine.modules.router.model_results import ModelResult, ModelResults
from nx_engine.modules.router.models import DecisionRow, ExplanationRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy import RoutingHardCase, RoutingPolicy
from nx_engine.modules.router.routing import Routing

#: With more requests, evenly spread ones of the period are replayed, so that nobody waits
#: longer than some seconds (proposed).
MOST_REQUESTS = 20_000
#: Fewer answers of a model say too little about its time (proposed).
LEAST_ANSWERS = 20
#: The screen shows this many ways from one model to another for each task.
MOST_WAYS = 5

NO_TEXTS = (
    "The texts of these requests were not stored, so no model can answer them again. Only the "
    "cost is worked out from these requests. Quality and time are what tests and other requests "
    "say about the models."
)

#: A word that no policy knows. The log keeps only that there was one.
_UNKNOWN = "\0"

_ROW = (
    DecisionRow.position,
    DecisionRow.id,
    DecisionRow.at,
    DecisionRow.agent_id,
    DecisionRow.key_id,
    DecisionRow.task,
    DecisionRow.unknown_task,
    DecisionRow.explanation,
    DecisionRow.target_id,
    DecisionRow.version_id,
    DecisionRow.result,
    DecisionRow.input_tokens,
    DecisionRow.cached_input_tokens,
    DecisionRow.output_tokens,
    DecisionRow.cost_micros,
    DecisionRow.cost_picos,
    DecisionRow.currency,
    DecisionRow.total_ms,
    DecisionRow.conversation_digest,
    DecisionRow.details,
    DecisionRow.hard_case,
    DecisionRow.signal,
    DecisionRow.part_of,
)


class ReplayPrices(StrEnum):
    THEN = "then"
    """What each request cost, and the price of that day for another model."""
    TODAY = "today"
    """The price of today for both sides, so that a new price does not look like a change
    of the policy."""


@dataclass(frozen=True, slots=True, order=True)
class Its:
    """A model as it was then: a model line can have another version now."""

    target_id: str
    version_id: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplayCost:
    known: tuple[Money, ...]
    """One amount for each currency."""
    estimated: tuple[Money, ...]
    unknown_requests: int
    """They are in neither of the two amounts, because a price is missing."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplayTime:
    p50_ms: float | None
    p95_ms: float | None
    estimated_requests: int
    """Their times are those of other requests that the same model has answered."""
    unknown_requests: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplayQuality:
    """The share of test cases that the models passed, weighted by their requests."""

    rate: float | None
    unknown_requests: int
    """Their models have no test result for this task."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplaySide:
    cost: ReplayCost
    time: ReplayTime
    quality: ReplayQuality


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplayWay:
    """Requests that the draft sends from one model to another one."""

    from_name: str
    to_name: str | None
    """None: the draft gives them no model."""
    requests: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplayedTask:
    task: str | None
    requests: int
    moved: int
    refused: int
    """The draft has no model for them. They are not in the cost and the times of the draft."""
    moved_anyway: int
    """The active policy itself would send them to another model today, because the policy, the
    tests or the models have changed since then."""
    hard_cases_unknown: bool
    """The rule for hard cases differs, and nobody can say how many requests it would find."""
    then: ReplaySide
    draft: ReplaySide
    ways: tuple[ReplayWay, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Replay:
    since: datetime
    until: datetime
    prices: ReplayPrices
    requests: int
    """All of the period that a model has answered."""
    replayed: int
    every: int
    """1: all of them. 3: each third one."""
    without_answer: int
    """Refused or failed then, or without a count of the tokens. They are left out."""
    without_agent: int
    """Their agent was removed. They are left out."""
    unknown_names: int
    """Their agent named a task that the policy did not know. The log does not keep the word,
    so the draft cannot know it either."""
    prices_changed: bool
    """Some model had another price during the period."""
    can_measure: bool
    why_not: str
    tasks: tuple[ReplayedTask, ...]
    total: ReplayedTask


class Replays:
    def __init__(self, parts: Parts, routing: Routing, tests: ModelResults) -> None:
        self._parts = parts
        self._routing = routing
        self._tests = tests

    def replay(
        self, policy: RoutingPolicy, *, days: int, prices: ReplayPrices = ReplayPrices.THEN
    ) -> Replay:
        """Nothing is sent, changed or paid."""
        now = self._parts.clock()
        since = now - timedelta(days=days)
        with self._parts.read_session() as session:
            past = _read(session, since)
        active = self._routing.policies.active().intact()
        books = (self._routing.book_of(policy), self._routing.without_moves().book)
        # A router model that is on goes on after a change of the policy, if it beats its rules.
        draft_book, book = (self._routing.with_router_models(book) for book in books)
        drafted = _Player(draft_book, policy, now, prices)
        today = _Player(book, active, now, prices)
        lines = {task.name: task.line_id for task in (*active.tasks, *policy.tasks)}
        tests = _Tests(self._tests, lines)
        times = _Times(past)
        sums: dict[str | None, _Sum] = defaultdict(lambda: _Sum(times, tests))
        total = _Sum(times, tests)
        without_agent = unknown_names = 0
        for request in past.requests:
            if request.agent_id not in drafted.book.agents:
                without_agent += 1
                continue
            unknown_names += bool(request.unknown_task)
            asked = _as_request(request, past.explanations, now, prices)
            then = drafted.what_happened(past.chain(request), request)
            draft = drafted.play(asked, request, then)
            anyway = today.play(asked, request, then)
            for part in (sums[request.task], total):
                part.add(request, then, draft, moved_anyway=_models(anyway) != _models(then))
        names = _Names(past, drafted.book)
        tasks = sorted(sums.items(), key=lambda item: (-item[1].requests, item[0] or ""))
        unclear = {t for t in sums if _other_hard_cases(active.hard_case_of(t), policy, t)}
        return Replay(
            since=since,
            until=now,
            prices=prices,
            requests=past.found,
            replayed=len(past.requests) - without_agent,
            every=past.every,
            without_answer=past.without_answer,
            without_agent=without_agent,
            unknown_names=unknown_names,
            prices_changed=_prices_changed((drafted.book, today.book), since, now),
            can_measure=False,
            why_not=NO_TEXTS,
            tasks=tuple(part.result(task, names, task in unclear) for task, part in tasks),
            total=total.result(None, names, bool(unclear)),
        )


# What the log knows


@dataclass(frozen=True, slots=True)
class _Past:
    found: int
    every: int
    without_answer: int
    requests: Sequence[Row[Any]]
    firsts: Mapping[str, Row[Any]]
    """The answer that nobody got, for each request that a stronger model answered."""
    explanations: Mapping[str, Mapping[str, Any]]

    def chain(self, request: Row[Any]) -> tuple[Row[Any], ...]:
        first = self.firsts.get(request.id)
        return (first, request) if first is not None else (request,)


def _read(session: Session, since: datetime) -> _Past:
    where = DecisionFilter(since=since)
    everything = narrow(select(func.count()).select_from(DecisionRow), where).where(IS_REQUEST)
    usable = (
        IS_REQUEST,
        DecisionRow.result.in_((Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)),
        DecisionRow.target_id.is_not(None),
        DecisionRow.input_tokens.is_not(None),
        DecisionRow.output_tokens.is_not(None),
    )
    asked = session.scalar(everything) or 0
    found = session.scalar(everything.where(*usable)) or 0
    every = max(1, math.ceil(found / MOST_REQUESTS))
    query = narrow(select(*_ROW), where).where(*usable)
    if every > 1:
        # Not by the position itself: a request with two answers has two of them.
        number = func.row_number().over(order_by=DecisionRow.position).label("number")
        numbers = narrow(select(DecisionRow.position, number), where).where(*usable).subquery()
        chosen = select(numbers.c.position).where(numbers.c.number % every == 0)
        query = query.where(DecisionRow.position.in_(chosen))
    rows = session.execute(query.order_by(DecisionRow.position)).all()
    requests = cast(Sequence[Row[Any]], rows)
    raised = [r.id for r in requests if r.hard_case == HardCaseOutcome.PASSED_UP]
    firsts: dict[str, Row[Any]] = {}
    for n in range(0, len(raised), 500):
        found_firsts = select(*_ROW).where(DecisionRow.part_of.in_(raised[n : n + 500]))
        firsts |= {row.part_of: row for row in session.execute(found_firsts)}
    digests = sorted({row.explanation for row in requests})
    explanations: dict[str, Mapping[str, Any]] = {}
    for n in range(0, len(digests), 500):
        texts = session.execute(
            select(ExplanationRow.digest, ExplanationRow.content).where(
                ExplanationRow.digest.in_(digests[n : n + 500])
            )
        )
        explanations |= {digest: json.loads(content) for digest, content in texts}
    return _Past(found, every, asked - found, requests, firsts, explanations)


def _as_request(
    row: Row[Any],
    explanations: Mapping[str, Mapping[str, Any]],
    now: datetime,
    prices: ReplayPrices,
) -> Request:
    details = json.loads(row.details)
    unknown = explanations.get(row.explanation, {}).get("unknown_details", ())
    said: dict[str, Any] = {
        name: _UNKNOWN if name in unknown else details.get(name)
        for name in ("data_class", "region", "user_group")
    }
    named = row.task
    if row.unknown_task:
        named = _UNKNOWN
    elif details.get("task_known_by") == "signs":
        named = None  # The signs of the draft can say something else.
    return Request(
        agent_id=row.agent_id,
        at=row.at if prices is ReplayPrices.THEN else now,
        id=row.id,
        named_task=named,
        has_tools=bool(details.get("has_tools")),
        input_tokens=details.get("request_tokens", row.input_tokens),
        max_output_tokens=details.get("max_output_tokens"),
        **said,
    )


def _what_it_said(row: Row[Any], learned: Learned) -> Chances | None:
    """The question is gone, and what the router model said about it is in the log. Another
    router model could have said something else, so then the rule decides."""
    said = json.loads(row.details).get(ROUTER_MODEL)
    if said is None or said["learned_id"] != learned.id:
        return None
    chances = {name: (chance,) * learned.votes for name, chance in said["chances"].items()}
    if chances.keys() != {model.target_id for model in learned.models}:
        return None
    return Chances(chances, is_familiar=said["decided"])


# One request


class _From(StrEnum):
    THIS_REQUEST = "this_request"
    ESTIMATE = "estimate"


@dataclass(frozen=True, slots=True)
class _Answer:
    """What one model did, or would have done, for a request."""

    its: Its
    cost: tuple[str, int] | None
    """The currency and the amount in picos. None: not known."""
    total_ms: float | None
    """Only when it did answer this very request."""
    source: _From


type _Answers = tuple[_Answer, ...]
"""More than one when a stronger model answered after the first one."""


def _models(answers: _Answers | None) -> tuple[Its, ...]:
    return tuple(answer.its for answer in answers or ())


@dataclass(slots=True)
class _Player:
    """Plays the requests one after the other, so that a conversation stays with its model."""

    book: Book
    policy: RoutingPolicy
    now: datetime
    prices: ReplayPrices
    _bonds: dict[str, tuple[Bond, str | None, datetime]] = field(default_factory=dict)
    _keys: dict[str, gateway.Key] = field(init=False)

    def __post_init__(self) -> None:
        self._keys = {key.id: key for key in self.book.settings.keys}

    def what_happened(self, rows: Iterable[Row[Any]], request: Row[Any]) -> _Answers:
        return tuple(
            _Answer(
                Its(row.target_id, row.version_id),
                self._cost_then(row, request),
                row.total_ms,
                _From.THIS_REQUEST,
            )
            for row in rows
        )

    def _cost_then(self, row: Row[Any], request: Row[Any]) -> tuple[str, int] | None:
        if self.prices is ReplayPrices.TODAY:
            target = self.book.targets.get(row.target_id)
            return self._cost(target, row, request) if target is not None else None
        if row.cost_micros is None or row.currency is None:
            return None
        return row.currency, row.cost_micros * PICOS_PER_MICRO + (row.cost_picos or 0)

    def _cost(
        self, target: gateway.Target, used: Row[Any], request: Row[Any]
    ) -> tuple[str, int] | None:
        if target.is_free:
            return "", 0
        at = request.at if self.prices is ReplayPrices.THEN else self.now
        if (price := price_at(target, at)) is None:
            return None
        tokens = (used.input_tokens or 0, used.output_tokens or 0, used.cached_input_tokens or 0)
        return price.currency, cost_picos(price, *tokens)

    def play(self, asked: Request, row: Row[Any], then: _Answers) -> _Answers | None:
        """None: no model may answer it."""
        key = self._keys.get(row.key_id or "")
        again = partial(
            decide,
            self.book,
            asked,
            key,
            bond_for=self._bond_for(row),
            chances_for=partial(_what_it_said, row),
        )
        try:
            decision = again()
            if self._is_a_sign(row, decision, then):
                signal = SignalKind(row.signal)
                raised = again(signal=signal)
                if raised.plan[0] != decision.plan[0]:
                    is_before = signal is SignalKind.UNFAMILIAR
                    first = () if is_before else (decision.plan[0],)
                    return self._answered(row, raised, (*first, raised.plan[0]), then)
        except TaskNotAllowedError:
            return None
        if not decision.plan:
            return None
        return self._answered(row, decision, (decision.plan[0],), then)

    def _is_a_sign(self, row: Row[Any], decision: Decision, then: _Answers) -> bool:
        """The log has a sign of a hard case, and it would count for the draft, too. A sign in
        an answer says something about the model that gave this answer, and about no other."""
        rule, stronger = self.policy.hard_case_of(decision.task), decision.stronger
        if row.signal is None or rule is None or stronger is None or not stronger.may_answer:
            return False
        if stronger.is_first or not decision.plan:
            return False
        if row.signal == SignalKind.UNFAMILIAR:
            return rule.unfamiliar
        counts = bool(rule.checks)
        if row.signal == SignalKind.LOW_CONFIDENCE:
            counts = rule.least_confidence is not None
        return counts and decision.plan[0] == then[0].its.target_id

    def _answered(
        self, row: Row[Any], decision: Decision, plan: Sequence[str], then: _Answers
    ) -> _Answers:
        known = {answer.its: answer for answer in then}
        answers = []
        for target_id in plan:
            target = self.book.targets[target_id]
            its = Its(target_id, target.version_id)
            answer = known.get(its)
            if answer is None:
                answer = _Answer(its, self._cost(target, row, row), None, _From.ESTIMATE)
            answers.append(answer)
        if row.conversation_digest is not None and self.policy.conversation_minutes:
            stronger = decision.stronger
            raised = stronger is not None and stronger.is_first
            bond = Bond(
                target_id=answers[-1].its.target_id,
                version_id=answers[-1].its.version_id,
                raised_by=stronger.rule_id if stronger is not None and raised else None,
            )
            self._bonds[row.conversation_digest] = bond, decision.task, row.at
        return tuple(answers)

    def _bond_for(self, row: Row[Any]) -> Callable[[str | None], Bond] | None:
        found = self._bonds.get(row.conversation_digest or "")
        if found is None:
            return None
        bond, task, last = found
        if row.at - last > timedelta(minutes=self.policy.conversation_minutes):
            return None
        # Another task begins anew, as in the gateway.
        ended = Bond(target_id=bond.target_id, ended="router.conversation_other_task")
        return lambda now: bond if now == task else ended


# The sums


class _Times:
    """How long each model took for the requests that it has answered."""

    def __init__(self, past: _Past) -> None:
        self._of_task: dict[tuple[Its, str | None], list[float]] = defaultdict(list)
        self._of_model: dict[Its, list[float]] = defaultdict(list)
        for request in past.requests:
            for row in past.chain(request):
                # The time of a request that went up holds both answers.
                is_whole = row.hard_case != HardCaseOutcome.PASSED_UP
                if row.total_ms is not None and is_whole and row.result == Result.ANSWERED:
                    its = Its(row.target_id, row.version_id)
                    self._of_task[its, request.task].append(row.total_ms)
                    self._of_model[its].append(row.total_ms)

    def of(self, its: Its, task: str | None, number: int) -> float | None:
        """The time of one of its answers, another one for each request. So the result is as
        spread as in reality, and the same each time."""
        for found in (self._of_task.get((its, task), []), self._of_model.get(its, [])):
            if len(found) >= LEAST_ANSWERS:
                return found[number * 2_654_435_761 % 2**32 % len(found)]
        return None


class _Tests:
    """The test result of each model for each task, asked once."""

    def __init__(self, tests: ModelResults, lines: Mapping[str, str | None]) -> None:
        self._tests = tests
        self._lines = lines
        self._known: dict[tuple[Its, str], ModelResult | None] = {}

    def rate(self, its: Its, task: str | None) -> float | None:
        line_id = self._lines.get(task) if task is not None else None
        if line_id is None:
            return None
        if (its, line_id) not in self._known:
            self._known[its, line_id] = self._tests.of(its.target_id, its.version_id, line_id)
        found = self._known[its, line_id]
        return found.rate if found is not None else None


@dataclass(slots=True)
class _Side:
    known: Counter[str] = field(default_factory=Counter)
    estimated: Counter[str] = field(default_factory=Counter)
    without_cost: int = 0
    times: list[float] = field(default_factory=list)
    guessed_times: int = 0
    without_time: int = 0
    passed: float = 0.0
    with_tests: int = 0
    without_tests: int = 0

    def result(self) -> ReplaySide:
        times = sorted(self.times)
        return ReplaySide(
            cost=ReplayCost(
                known=_amounts(self.known),
                estimated=_amounts(self.estimated),
                unknown_requests=self.without_cost,
            ),
            time=ReplayTime(
                p50_ms=percentile(times, 50),
                p95_ms=percentile(times, 95),
                estimated_requests=self.guessed_times,
                unknown_requests=self.without_time,
            ),
            quality=ReplayQuality(
                rate=self.passed / self.with_tests if self.with_tests else None,
                unknown_requests=self.without_tests,
            ),
        )


class _Sum:
    def __init__(self, times: _Times, tests: _Tests) -> None:
        self.requests = self._moved = self._refused = self._moved_anyway = 0
        self._then, self._draft = _Side(), _Side()
        self._ways: Counter[tuple[tuple[Its, ...], tuple[Its, ...]]] = Counter()
        self._times, self._tests = times, tests

    def add(
        self, request: Row[Any], then: _Answers, draft: _Answers | None, *, moved_anyway: bool
    ) -> None:
        self.requests += 1
        self._moved_anyway += moved_anyway
        self._count(self._then, request, then, request.total_ms)
        if draft is None:
            self._refused += 1
        else:
            is_same = _models(draft) == _models(then)
            self._count(self._draft, request, draft, request.total_ms if is_same else None)
        if _models(draft) != _models(then):
            self._moved += draft is not None
            self._ways[_models(then), _models(draft)] += 1

    def _count(
        self, side: _Side, request: Row[Any], answers: _Answers, total_ms: float | None
    ) -> None:
        costs = [answer.cost for answer in answers]
        if None in costs:
            side.without_cost += 1
        else:
            for answer in answers:
                assert answer.cost is not None
                currency, picos = answer.cost
                known = answer.source is _From.THIS_REQUEST
                (side.known if known else side.estimated)[currency] += picos
        if total_ms is None:
            guessed = [self._time_of(answer, request) for answer in answers]
            if None not in guessed:
                total_ms = math.fsum(ms for ms in guessed if ms is not None)
                side.guessed_times += 1
        if total_ms is None:
            side.without_time += 1
        else:
            side.times.append(total_ms)
        rate = self._tests.rate(answers[-1].its, request.task)
        if rate is None:
            side.without_tests += 1
        else:
            side.passed += rate
            side.with_tests += 1

    def _time_of(self, answer: _Answer, request: Row[Any]) -> float | None:
        return self._times.of(answer.its, request.task, request.position)

    def result(self, task: str | None, names: _Names, hard_cases_unknown: bool) -> ReplayedTask:
        ways = [
            ReplayWay(from_name=names.of(then), to_name=names.of(draft) or None, requests=n)
            for (then, draft), n in self._ways.most_common(MOST_WAYS)
        ]
        return ReplayedTask(
            task=task,
            requests=self.requests,
            moved=self._moved,
            refused=self._refused,
            moved_anyway=self._moved_anyway,
            hard_cases_unknown=hard_cases_unknown,
            then=self._then.result(),
            draft=self._draft.result(),
            ways=tuple(ways),
        )


def _amounts(sums: Counter[str]) -> tuple[Money, ...]:
    """A free model has no currency, and adds nothing."""
    return tuple(
        Money.from_picos(sums[currency], currency) for currency in sorted(sums) if currency
    )


class _Names:
    def __init__(self, past: _Past, book: Book) -> None:
        self._names = {
            Its(c["target_id"], c["version_id"]): c["target_name"]
            for explanation in past.explanations.values()
            for c in explanation.get("candidates", ())
        }
        self._names |= {Its(t.id, t.version_id): t.name for t in book.targets.values()}

    def of(self, models: Sequence[Its]) -> str:
        return ", then ".join(self._names.get(its, its.target_id) for its in models)


def _other_hard_cases(
    active: RoutingHardCase | None, draft: RoutingPolicy, task: str | None
) -> bool:
    """A new rule finds hard cases that the log does not know. A stricter one, too."""
    rule = draft.hard_case_of(task)
    if rule is None or not rule.has_sign:
        return False
    if active is None:
        return True
    names = ("least_confidence", "checks", "unfamiliar")
    return any(getattr(rule, name) != getattr(active, name) for name in names)


def _prices_changed(books: Iterable[Book], since: datetime, now: datetime) -> bool:
    targets = [target for book in books for target in book.targets.values()]
    return any(price_at(target, since) != price_at(target, now) for target in targets)
