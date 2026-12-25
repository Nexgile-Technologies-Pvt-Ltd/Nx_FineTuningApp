"""How many requests of each task went to a stronger model, why, and what that cost."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import DecisionFilter, HardCaseOutcome
from nx_engine.modules.router import log_queries
from nx_engine.modules.router.log_queries import HardCaseSum
from nx_engine.modules.router.models import FIRST_ANSWER, NO_CONFIDENCE
from nx_engine.modules.router.policy import RoutingHardCase, RoutingPolicy

#: With fewer requests, a share says little (proposed).
LEAST_REQUESTS = 50

#: The requests that a stronger model answered because of a hard case.
_RAISED = (HardCaseOutcome.PASSED_UP, HardCaseOutcome.STAYS)


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskHardCases:
    task: str | None
    """None: the requests without a known task."""
    requests: int
    raised: int
    """A stronger model answered, because of a sign in this question or an earlier one of the
    same conversation."""
    signals: dict[str, int]
    """The requests with each sign, also those that did not go up."""
    not_allowed: int
    failed: int
    waiting: int
    """The answer was on its way already, so only the next question went up."""
    without_confidence: int
    """The policy asked for a confidence value, and the model gave none."""
    cost: tuple[Money, ...]
    """Of all requests, one for each currency."""
    cost_of_stronger: tuple[Money, ...]
    """Part of ``cost``: the answers of the stronger model."""
    cost_of_unused: tuple[Money, ...]
    """Part of ``cost``: the first answers, which nobody got."""
    cost_is_complete: bool
    """False when a price or a number of tokens is not known."""
    rule: RoutingHardCase | None
    """The rule of the active policy for this task."""

    @property
    def share(self) -> float:
        return self.raised / self.requests if self.requests else 0.0

    @property
    def is_too_many(self) -> bool:
        if self.rule is None or self.requests < LEAST_REQUESTS:
            return False
        return self.share * 100 > self.rule.warn_above_percent


def task_hard_cases(
    session: Session, policy: RoutingPolicy | None, since: datetime
) -> list[TaskHardCases]:
    """Each task with a rule or with hard cases since then, the largest share first. Requests
    from a test field do not count."""
    parts: dict[str | None, list[HardCaseSum]] = defaultdict(list)
    for part in log_queries.hard_case_sums(session, DecisionFilter(since=since)):
        parts[part.task].append(part)
    rules = policy or RoutingPolicy()
    with_rule = {t.name for t in rules.tasks if rules.hard_case_of(t.name) is not None}
    shown = {task for task, found in parts.items() if any(p.hard_case for p in found)} | with_rule
    if None in parts and rules.hard_case_of(None) is not None:
        shown.add(None)
    rows = [_of_task(task, parts[task], rules.hard_case_of(task)) for task in shown]
    return sorted(rows, key=lambda row: (-row.share, -row.requests, row.task or ""))


def _of_task(
    task: str | None, parts: Sequence[HardCaseSum], rule: RoutingHardCase | None
) -> TaskHardCases:
    outcomes: Counter[str] = Counter()
    signals: Counter[str] = Counter()
    for part in parts:
        outcomes[part.hard_case or ""] += part.requests
        if part.signal is not None:
            signals[part.signal] += part.requests
    return TaskHardCases(
        task=task,
        requests=sum(part.requests for part in parts),
        raised=sum(outcomes[outcome] for outcome in _RAISED),
        signals=dict(signals),
        not_allowed=outcomes[HardCaseOutcome.NOT_ALLOWED],
        failed=outcomes[HardCaseOutcome.FAILED],
        waiting=outcomes[HardCaseOutcome.NEXT_QUESTION],
        without_confidence=outcomes[NO_CONFIDENCE],
        cost=_added(part.cost for part in parts),
        cost_of_stronger=_added(part.cost for part in parts if part.hard_case in _RAISED),
        cost_of_unused=_added(part.cost for part in parts if part.hard_case == FIRST_ANSWER),
        cost_is_complete=not any(part.has_unknown_cost for part in parts),
        rule=rule,
    )


def _added(costs: Iterable[Money | None]) -> tuple[Money, ...]:
    sums: dict[str, Money] = {}
    for cost in costs:
        if cost is not None:
            before = sums.get(cost.currency)
            sums[cost.currency] = cost if before is None else before + cost
    return tuple(sums[currency] for currency in sorted(sums))
