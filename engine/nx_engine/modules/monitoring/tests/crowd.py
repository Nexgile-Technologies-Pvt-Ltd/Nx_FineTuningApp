"""Made-up live traffic with known changes, and stand-ins for the log, the stored requests, the
reference and the judge. The words, tasks and shares are all invented."""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.evaluation import LiveScore, LiveScorer
from nx_engine.contracts.llm import CancelToken, Message
from nx_engine.contracts.pricing import Money, TokenUsage
from nx_engine.contracts.router import (
    DEFAULT_LIMIT,
    Candidate,
    Decision,
    DecisionEntry,
    DecisionFilter,
    DecisionPage,
    ModelKind,
    Result,
    RouteRequest,
    Target,
    Verdict,
)
from nx_engine.core.ids import new_id
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, FakeRegistry
from nx_engine.fakes.router import (
    CLAIMS_AGENT_ID,
    FRONTIER_TARGET_ID,
    SERVICE_AGENT_ID,
    FakeRouter,
)
from nx_engine.modules.monitoring.ports import LiveTrace

QUESTIONS = {
    "motor": "The car was hit at a crossing in {}. Which claim type is it?",
    "travel": "A suitcase was lost on the flight to {}. Which claim type is it?",
    "home": "Water ran through the ceiling of a flat in {}. Which claim type is it?",
    "storm": "The storm last night took tiles off the roof in {}. Which claim type is it?",
}
PLACES = ("Aadorf", "Bebra", "Calw", "Dahme", "Eutin", "Fulda", "Gotha", "Husum")


@dataclass(frozen=True, slots=True, kw_only=True)
class Crowd:
    """What people do on one day. At the weekend there are fewer, and they use another agent."""

    requests: int = 200
    tasks: Mapping[str, float] = field(
        default_factory=lambda: {"claims-triage": 0.7, "claims-status": 0.3}
    )
    topics: Mapping[str, float] = field(
        default_factory=lambda: {"motor": 0.5, "travel": 0.3, "home": 0.2}
    )
    agents: Mapping[str, float] = field(
        default_factory=lambda: {CLAIMS_AGENT_ID: 0.8, SERVICE_AGENT_ID: 0.2}
    )
    agents_at_weekends: Mapping[str, float] = field(
        default_factory=lambda: {CLAIMS_AGENT_ID: 0.4, SERVICE_AGENT_ID: 0.6}
    )
    share_at_weekends: float = 0.4
    tokens: float = 300.0
    good: float = 0.85
    """The share of answers that are as good as those of the reference."""
    stored: float = 1.0
    """The share of requests that may be stored."""


class LoggedRouter(FakeRouter):
    """The log of the router, sorted by hour, because the simulation writes many entries. Its
    policy asks the live version of a line first, and then the models in ``next_models``."""

    def __init__(self, registry: FakeRegistry) -> None:
        super().__init__(with_log=False)
        self.registry = registry
        self.next_models = [FRONTIER_TARGET_ID]
        for version in registry.versions.values():
            self.targets[version.id] = Target(
                id=version.id,
                name=f"Sample: Claims triage {version.name}",
                kind=ModelKind.TUNED,
                line_id=version.line_id,
                version_id=version.id,
            )
            self.passed.add(version.id)
        self.by_hour: dict[datetime, list[DecisionEntry]] = defaultdict(list)
        self.broken: Exception | None = None

    def decide(self, request: RouteRequest) -> Decision:
        """As the gateway: a version that may not serve gets nothing."""
        agent = self.get_agent(request.agent_id)
        assert agent.project_id
        live = self.registry.live(CLAIMS_LINE_ID)
        order = [*([] if live is None else [live.id]), *self.next_models]
        candidates: list[Candidate] = []
        chosen = None
        for target_id in order:
            target = self.targets[target_id]
            verdict, reason = Verdict.CHOSEN, "It came first."
            if target.version_id is not None:
                check = self.registry.can_serve(target.version_id)
                if not check.allowed:
                    verdict, reason = Verdict.REFUSED, " ".join(check.reasons)
            if verdict is Verdict.CHOSEN and chosen is not None:
                verdict, reason = Verdict.NOT_NEEDED, "Another came first."
            elif verdict is Verdict.CHOSEN:
                chosen = target_id
            candidates.append(
                Candidate(
                    target_id=target_id,
                    target_name=target.name,
                    kind=target.kind,
                    verdict=verdict,
                    reason_code="sample.in_order",
                    reason=reason,
                    version_id=target.version_id,
                )
            )
        return self._decision(request.agent_id, request.task, candidates, chosen)

    def log(self, entry: DecisionEntry) -> None:
        self.entries.append(entry)
        self.by_hour[entry.at.replace(minute=0, second=0, microsecond=0)].append(entry)

    def _select(self, where: DecisionFilter | None) -> Iterable[DecisionEntry]:
        """Only the hours that are asked for, because this is read twice in each minute."""
        kept = self.entries
        if where is not None and where.since is not None:
            first = where.since.replace(minute=0, second=0, microsecond=0)
            hours = sorted(hour for hour in self.by_hour if hour >= first)
            self.entries = [entry for hour in hours for entry in self.by_hour[hour]]
        try:
            return list(super()._select(where))
        finally:
            self.entries = kept

    def list_decisions(
        self,
        where: DecisionFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DecisionPage:
        if self.broken is not None:
            raise self.broken
        if where is not None and (where.results or where.until is None):
            return super().list_decisions(where, cursor=cursor, limit=limit)
        assert where is not None and where.since is not None and where.until is not None
        assert where.until - where.since == timedelta(hours=1)
        found = [
            it
            for it in reversed(self.by_hour.get(where.since, []))
            if it.line_id == where.line_id and not it.is_test
        ]
        first = int(cursor or 0)
        following = first + limit
        return DecisionPage(
            items=found[first:following],
            next_cursor=str(following) if following < len(found) else None,
        )


class StoredRequests:
    """Plays `traces`: only what may be stored is in it."""

    def __init__(self) -> None:
        self.why_none: str | None = None
        self.kept: dict[str, LiveTrace] = {}
        self.by_day: dict[datetime, list[str]] = defaultdict(list)
        self.broken: Exception | None = None
        self.graded: dict[str, LiveScore] = {}

    def problem(self, project_id: str) -> str | None:
        return self.why_none

    def add(self, trace: LiveTrace) -> None:
        self.kept[trace.id] = trace
        day = trace.at.replace(hour=0, minute=0, second=0, microsecond=0)
        self.by_day[day].append(trace.id)

    def withdraw(self, trace_id: str) -> None:
        """Somebody took their consent back, or the retention time is over."""
        del self.kept[trace_id]

    def between(self, line_id: str, since: datetime, until: datetime) -> Iterator[LiveTrace]:
        if self.broken is not None:
            raise self.broken
        for day in sorted(it for it in self.by_day if since <= it < until):
            yield from (self.kept[it] for it in self.by_day[day] if it in self.kept)

    def get(self, trace_id: str) -> LiveTrace | None:
        return self.kept.get(trace_id)

    def count(self, project_id: str) -> int:
        return len(self.kept)

    def note_grade(self, trace_id: str, score: LiveScore) -> None:
        self.graded[trace_id] = score


class Judge:
    """Plays the reference and the judge. It knows which made-up answers are good. With a price it
    asks the ledger before each score and books it, as `llm` does."""

    def __init__(self, cost: FakeCost, clock: Callable[[], datetime]) -> None:
        self.cost = cost
        self.clock = clock
        self.good: dict[str, bool] = {}
        self.no_result: set[str] = set()
        self.read: list[str] = []
        """Each trace that it saw."""
        self.reference = ("reference-1", "Sample: Reference A")
        self.judge = ("judge-1", "Sample: Judge")
        self.problem: str | None = None
        self.broken: Exception | None = None
        self.price: Money | None = None

    def live_scorer(self, line_id: str) -> LiveScorer:
        if self.problem is None:
            return LiveScorer()
        return LiveScorer(problem=self.problem, next_step="Compare the judge with people.")

    def score_live_answer(
        self,
        line_id: str,
        messages: Sequence[Message],
        answer: str,
        *,
        job_id: str,
        local_only: bool = False,
        cancel: CancelToken | None = None,
    ) -> LiveScore:
        if self.broken is not None:
            raise self.broken
        trace_id = answer.rsplit(" ", 1)[1]
        if self.price is not None:
            self._pay(line_id, job_id, f"score:{trace_id}", self.price)
        self.read.append(trace_id)
        return LiveScore(
            is_good=None if trace_id in self.no_result else self.good[trace_id],
            reason=f"It says “{answer}”.",
            reference_key=self.reference[0],
            reference_name=self.reference[1],
            judge_key=self.judge[0],
            judge_name=self.judge[1],
        )

    def _pay(self, line_id: str, job_id: str, key: str, price: Money) -> None:
        scope = CostScope(activity=Activity.EVALUATION, line_id=line_id, job_id=job_id)
        held = self.cost.reserve(scope, price, key=key)
        held.decision.require()
        assert held.id is not None
        entry = CostEntry(
            key=key,
            occurred_at=self.clock(),
            scope=scope,
            source=CostSource(SourceKind.JOB, job_id),
            item="sample-large",
            path=THIS_COMPUTER,
            usage=TokenUsage(500, 100),
            measured_amount=price,
        )
        self.cost.settle(held.id, entry)


class Street:
    """Sends the made-up requests of one day after the other."""

    def __init__(self, router: LoggedRouter, stored: StoredRequests, judge: Judge) -> None:
        self.router, self.stored, self.judge = router, stored, judge
        self.dice = random.Random(18)
        self.version_id = LIVE_VERSION_ID
        self.line_id = CLAIMS_LINE_ID

    def day(self, day: datetime, crowd: Crowd) -> None:
        dice, at_weekend = self.dice, day.weekday() >= 5
        count = round(crowd.requests * (crowd.share_at_weekends if at_weekend else 1))
        agents = crowd.agents_at_weekends if at_weekend else crowd.agents
        moments = sorted(dice.uniform(0, 24 * 3600) for _ in range(count))
        for seconds in moments:
            at = day + timedelta(seconds=seconds)
            task = self._one_of(crowd.tasks)
            self.router.log(self._entry(at, task, self._one_of(agents), crowd))
            if dice.random() >= crowd.stored:
                continue
            question = QUESTIONS[self._one_of(crowd.topics)].format(dice.choice(PLACES))
            trace_id = f"{dice.getrandbits(128):032x}"
            trace = LiveTrace(
                id=trace_id,
                at=at,
                task=task,
                version_id=self.version_id,
                messages=(Message(role="user", content=question),),
                answer=f"Sample: it is claim {trace_id}",
            )
            self.stored.add(trace)
            self.judge.good[trace.id] = dice.random() < crowd.good

    def _one_of(self, shares: Mapping[str, float]) -> str:
        return self.dice.choices(list(shares), weights=list(shares.values()))[0]

    def _entry(self, at: datetime, task: str, agent_id: str, crowd: Crowd) -> DecisionEntry:
        return DecisionEntry(
            id=new_id(),
            at=at,
            decision=Decision(
                policy_version_id="sample-policy",
                policy_number=1,
                agent_id=agent_id,
                task=task,
                rule_ids=(),
                candidates=(),
                reason="Sample.",
                target_id=self.version_id,
            ),
            result=Result.ANSWERED,
            project_id=CLAIMS_PROJECT_ID,
            line_id=self.line_id,
            version_id=self.version_id,
            input_tokens=max(1, round(self.dice.lognormvariate(0, 0.4) * crowd.tokens)),
        )
