"""Which limits fit a move: worked out from what the old model does now (RTR-13).

A proposal is a start for the person who fills in the form. Nothing counts before they save it.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import timedelta

from nx_gateway.decide import price_at
from nx_gateway.timing import percentile
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import DecisionFilter, Result
from nx_engine.modules.router.job_budgets import is_free
from nx_engine.modules.router.log_queries import IS_REQUEST, narrow
from nx_engine.modules.router.models import DecisionRow, ExplanationRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.rollout_limits import LimitAction, LimitKind, RolloutLimit
from nx_engine.modules.router.rollouts import Rollouts
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.scoring import ScoringProblem, why_not_scored

#: All numbers here are proposed.
DAYS = 7
MOST_READ = 5_000
LEAST = 20
"""With fewer requests, the old model says nothing about what is usual."""
_MIN_REQUESTS, _MIN_SCORES, _MINUTES = 50, 20, 10
_LEAST_ERRORS = 0.05
_LONGER = _DEARER = 1.5
_QUALITY, _SAMPLE_PERCENT = 0.8, 20
_WITHOUT_TIMES = 30_000.0


@dataclass(frozen=True, slots=True, kw_only=True)
class OldFigures:
    """What the model that has the task now did in the last days."""

    name: str
    days: int
    requests: int
    error_share: float | None
    p95_ms: float | None
    cost: Money | None
    """The mean of the requests whose cost is known, in the currency of most of them."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Proposal:
    old: OldFigures | None
    """None: nobody can say which model gives the task away."""
    limits: tuple[RolloutLimit, ...]
    """One for each kind. The limit for the cost is zero when nobody knows a cost."""
    cost_currency: str | None
    """The one that the limit must have. None: the new model costs nothing for each request."""
    cost_problem: str | None
    """Why the cost cannot have a limit."""
    scoring_problem: ScoringProblem | None
    """Why the quality cannot have a limit."""


def propose(
    parts: Parts,
    routing: Routing,
    rollouts: Rollouts,
    task: str,
    to_target_id: str,
    from_target_id: str | None = None,
) -> Proposal:
    snapshot = routing.without_moves()
    now = [t for t in routing.models_of_task(task, snapshot) if t != to_target_id]
    giver = from_target_id if from_target_id in now else now[0] if len(now) == 1 else None
    old = _figures(parts, task, giver, snapshot.book.targets[giver].name) if giver else None
    target = routing.may_get(rollouts.model_of(to_target_id), task).target
    price = None if is_free(target) else price_at(target, parts.clock())
    cost_problem = None
    if price is None and not is_free(target):
        cost_problem = f"Nobody knows what “{target.name}” costs."

    enough = old is not None and old.requests >= LEAST
    errors = old.error_share if old is not None and enough else None
    p95 = old.p95_ms if old is not None and enough else None
    cost = old.cost if old is not None and enough else None
    currency = price.currency if price is not None else cost.currency if cost else "USD"
    fits = cost is not None and cost.currency == currency
    limits = (
        RolloutLimit(
            kind=LimitKind.QUALITY,
            threshold=_QUALITY,
            action=LimitAction.TO_START,
            min_requests=_MIN_SCORES,
            minutes=0,
            sample_percent=_SAMPLE_PERCENT,
        ),
        RolloutLimit(
            kind=LimitKind.ERRORS,
            threshold=max(_LEAST_ERRORS, 2 * (errors or 0.0)) if (errors or 0) < 0.4 else 0.9,
            action=LimitAction.TO_START,
            min_requests=_MIN_REQUESTS,
            minutes=_MINUTES,
        ),
        RolloutLimit(
            kind=LimitKind.TIME,
            threshold=_LONGER * p95 if p95 else _WITHOUT_TIMES,
            action=LimitAction.STEP_BACK,
            min_requests=_MIN_REQUESTS,
            minutes=_MINUTES,
        ),
        RolloutLimit(
            kind=LimitKind.COST,
            threshold=_DEARER * cost.total_picos if cost is not None and fits else 0.0,
            currency=currency,
            action=LimitAction.HOLD,
            min_requests=_MIN_REQUESTS,
            minutes=_MINUTES,
        ),
    )
    line_id = next(
        (t.line_id for t in routing.policies.active().intact().tasks if t.name == task), None
    )
    return Proposal(
        old=old,
        limits=limits,
        cost_currency=price.currency if price is not None else None,
        cost_problem=cost_problem,
        scoring_problem=why_not_scored(parts, line_id),
    )


def _where_it_failed(session: Session, target_id: str, digests: Collection[str]) -> set[str]:
    """The explanations that name this model as one that was asked and gave no answer."""
    found, names = set[str](), list(digests)
    for start in range(0, len(names), 500):
        rows = select(ExplanationRow).where(ExplanationRow.digest.in_(names[start : start + 500]))
        for row in session.scalars(rows):
            candidates = json.loads(row.content).get("candidates", ())
            if any((c["target_id"], c["verdict"]) == (target_id, "failed") for c in candidates):
                found.add(row.digest)
    return found


def _figures(parts: Parts, task: str, target_id: str, name: str) -> OldFigures:
    """A request that another model answered in its place counts as its error."""
    row, where = DecisionRow, DecisionFilter(since=parts.clock() - timedelta(days=DAYS), task=task)
    columns = (row.target_id, row.result, row.explanation, row.total_ms)
    query = narrow(select(*columns, row.cost_micros, row.cost_picos, row.currency), where)
    newest = query.where(IS_REQUEST).order_by(row.position.desc()).limit(MOST_READ)
    with parts.read_session() as session:
        rows = session.execute(newest).all()
        failures = _where_it_failed(session, target_id, {one.explanation for one in rows})
    mine = [one for one in rows if one.target_id == target_id]
    whole = [one for one in mine if one.result == Result.ANSWERED]
    failed = sum(one.explanation in failures and one.target_id != target_id for one in rows)
    failed += sum(one.result in (Result.FAILED, Result.INTERRUPTED) for one in mine)
    costs = [
        Money(one.cost_micros, one.currency, one.cost_picos or 0)
        for one in whole
        if one.cost_micros is not None and one.currency is not None
    ]
    currencies = [cost.currency for cost in costs]
    usual = max(set(currencies), key=currencies.count) if currencies else None
    picos = [cost.total_picos for cost in costs if cost.currency == usual]
    count = len(whole) + failed
    return OldFigures(
        name=name,
        days=DAYS,
        requests=count,
        error_share=failed / count if count else None,
        p95_ms=percentile(sorted(one.total_ms for one in whole if one.total_ms is not None), 95),
        cost=Money.from_picos(round(sum(picos) / len(picos)), usual) if usual else None,
    )
