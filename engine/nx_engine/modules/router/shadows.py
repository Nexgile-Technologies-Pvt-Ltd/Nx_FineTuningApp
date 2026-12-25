"""A model answers a share of the requests of a task too, and nobody gets its answers (RTR-12).

A person starts it and sees before that what it adds to the costs. It ends by itself: when
its time is over, when its budget is used up, when it has enough answers, or when the policy
does not know its task or its model any more. The gateway asks the model, see
``nx_gateway.shadow``.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from nx_gateway import settings as gateway
from nx_gateway.decide import cost_picos, price_at
from sqlalchemy import Row, func, select

from nx_engine.contracts.cost import (
    Budget,
    BudgetPeriod,
    BudgetScope,
    BudgetState,
    CostError,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.registry import RegistryError, VersionStatus
from nx_engine.contracts.router import (
    DecisionFilter,
    Result,
    RouterError,
    RouterNotFoundError,
    TargetNotAllowedError,
)
from nx_engine.contracts.security import THE_APP
from nx_engine.core.ids import new_id
from nx_engine.modules.router.log_queries import IS_REQUEST, narrow
from nx_engine.modules.router.model_servers import ModelServers
from nx_engine.modules.router.models import DecisionRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.rollouts import ModelChoice, Rollouts, checked_reason
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.shadow_store import NewShadow, Shadow, ShadowStore, job_of
from nx_engine.modules.router.targets import STARTING, VERSION, Resolved

log = logging.getLogger(__name__)

MAX_DAYS = 30
#: More answers say nothing new about a model (proposed).
MOST_ANSWERS = 20_000
#: The estimate looks at so many days, and at no more than so many requests (proposed).
ESTIMATE_DAYS = 7
MOST_SAMPLED = 20_000
#: The gateway did not ask the model, because too little was left of a budget.
_NO_MONEY = "router.budget_reached"

_PER_DAY = 86_400

#: Tokens in and out, and the cost: micros, picos, currency.
type _Asked = Row[int | None, int | None, int | None, int | None, str | None]


class ShadowNotPossibleError(RouterError):
    code = "router.shadow_not_possible"
    status = 409
    next_step = "Change the shadow, then try again."


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowTaskChoice:
    """What a person can choose for a shadow of one task."""

    task: str
    has_shadow: bool
    now: tuple[ModelChoice, ...]
    models: tuple[ModelChoice, ...]
    scoring_problem: str | None
    """Why nobody can score the answers of this task. None: somebody can."""
    scoring_next_step: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ShadowEstimate:
    """What the shadow adds to the costs, by the requests of the last days."""

    days: float
    """How long the log was looked at. Less than seven for a new task."""
    requests: int
    """In this time."""
    shadows_per_day: float
    cost_now_per_day: tuple[Money, ...]
    """What the real answers of the task cost now. One amount for each currency."""
    without_cost: int
    """Requests whose cost nobody knows. They are not in the amounts."""
    is_free: bool
    """The model costs nothing for each request."""
    cost_per_day: Money | None
    """What the shadow adds. None: nobody can say it, because there were no requests or the
    price is missing."""
    adds_percent: float | None
    """To the cost of the task now. None when there is nothing to compare with."""
    currency: str | None
    """The one that the limit must have. None: any will do."""


class Shadows:
    def __init__(
        self,
        parts: Parts,
        store: ShadowStore,
        routing: Routing,
        rollouts: Rollouts,
        servers: ModelServers,
        *,
        changed: Callable[[], None],
    ) -> None:
        self._parts = parts
        self._store = store
        self._routing = routing
        self._rollouts = rollouts
        self._servers = servers
        self._changed = changed
        self._lock = threading.RLock()
        servers.used_by(lambda: {shadow.target_id for shadow in store.active()})

    # Before the start

    def choices(self) -> list[ShadowTaskChoice]:
        lines = {t.name: t.line_id for t in self._routing.policies.active().intact().tasks}
        running = {shadow.task for shadow in self._store.active()}
        found = []
        for choice in self._rollouts.choices():
            problem = self._why_not_scored(lines.get(choice.task))
            found.append(
                ShadowTaskChoice(
                    task=choice.task,
                    has_shadow=choice.task in running,
                    now=choice.now,
                    models=choice.models,
                    scoring_problem=problem.detail if problem is not None else None,
                    scoring_next_step=problem.next_step if problem is not None else None,
                )
            )
        return found

    def _why_not_scored(self, line_id: str | None) -> ShadowNotPossibleError | None:
        if line_id is None:
            return ShadowNotPossibleError(
                "This task belongs to no model line, so no judge knows it.",
                next_step="Choose the model line of this task in the policy.",
            )
        scorer = self._parts.evaluation.live_scorer(line_id)
        if scorer.problem is None:
            return None
        return ShadowNotPossibleError(scorer.problem, next_step=scorer.next_step)

    def estimate(self, task: str, target_id: str, percent: int) -> ShadowEstimate:
        model = self._rollouts.model_of(target_id)
        target = self._routing.may_get(model, task).target
        now = self._parts.clock()
        since = now - timedelta(days=ESTIMATE_DAYS)
        where = DecisionFilter(
            since=since,
            task=task,
            results=frozenset({Result.ANSWERED, Result.ANSWERED_BY_FALLBACK}),
        )
        columns = (
            DecisionRow.input_tokens,
            DecisionRow.output_tokens,
            DecisionRow.cost_micros,
            DecisionRow.cost_picos,
            DecisionRow.currency,
        )
        requests = narrow(select(*columns), where).where(IS_REQUEST)
        latest = requests.order_by(DecisionRow.position.desc()).limit(MOST_SAMPLED)
        about = narrow(select(func.count(), func.min(DecisionRow.at)), where).where(IS_REQUEST)
        with self._parts.read_session() as session:
            count, first = session.execute(about).one()
            rows = session.execute(latest).all()
        # A task that is new today must not look like a small one. Below a day, one busy hour
        # would look like a busy day.
        days = max(1.0, (now - first).total_seconds() / _PER_DAY) if first is not None else 7.0
        per_day = count / len(rows) / days if rows else 0.0

        real: Counter[str] = Counter()
        for row in rows:
            if row.cost_micros is not None and row.currency is not None:
                real[row.currency] += Money(
                    row.cost_micros, row.currency, row.cost_picos
                ).total_picos
        price = price_at(target, now)
        cost, is_free = None, _is_free(target)
        counted = [(r.input_tokens, r.output_tokens) for r in rows if r.output_tokens is not None]
        if is_free:
            cost = Money.zero(price.currency if price is not None else "USD")
        elif price is not None and counted:
            each = sum(cost_picos(price, given or 0, back) for given, back in counted)
            whole = each * len(rows) / len(counted) * per_day * percent / 100
            cost = Money.from_picos(round(whole), price.currency)
        return ShadowEstimate(
            days=days,
            requests=count,
            shadows_per_day=count / days * percent / 100,
            cost_now_per_day=tuple(
                Money.from_picos(round(picos * per_day), currency)
                for currency, picos in sorted(real.items())
                if picos
            ),
            without_cost=sum(row.cost_micros is None for row in rows),
            is_free=is_free,
            cost_per_day=cost,
            adds_percent=0.0 if is_free else _adds(rows, price, percent),
            currency=price.currency if price is not None and not is_free else None,
        )

    # What a person does

    def start(
        self,
        task: str,
        target_id: str,
        *,
        percent: int,
        days: int,
        limit: Money | None,
        is_scored: bool,
        reason: str,
    ) -> Shadow:
        reason = checked_reason(reason)
        if not 1 <= percent <= 100 or not 1 <= days <= MAX_DAYS:
            raise ShadowNotPossibleError(
                f"A shadow answers 1% to 100% of the requests, for 1 to {MAX_DAYS} days."
            )
        with self._lock:
            line_id = self._line_of(task)
            if any(shadow.task == task for shadow in self._store.active()):
                raise ShadowNotPossibleError(
                    f"The task “{task}” already has a shadow.",
                    next_step="End it first, or wait until it is over.",
                )
            model = self._rollouts.model_of(target_id)
            allowed = self._rollouts.allowed(model, task)
            if self._routing.models_of_task(task) == [target_id]:
                raise ShadowNotPossibleError(
                    f"“{allowed.target.name}” already gets the task “{task}”.",
                    next_step="Choose another model.",
                )
            if is_scored and (problem := self._why_not_scored(line_id)) is not None:
                raise problem
            limit = self._checked_limit(allowed.target, limit, is_scored=is_scored)
            is_version = model.startswith(VERSION)
            starts_server = is_version and not self._servers.has_one(target_id)
            refusal = self._servers.start(model, allowed.target.refusal)
            if refusal is not None and refusal.code != STARTING:
                raise TargetNotAllowedError(
                    f"“{allowed.target.name}” cannot answer now. {refusal.reason}",
                    next_step="Look at this model on the serving screen, then try again.",
                )
            shadow_id = new_id()
            if limit is not None:
                self._set_budget(shadow_id, task, limit)
            shadow = self._store.add(
                NewShadow(
                    id=shadow_id,
                    task=task,
                    model=model,
                    target_id=target_id,
                    target_name=allowed.target.name,
                    percent=percent,
                    line_id=line_id if is_scored else None,
                    limit=limit,
                    reason=reason,
                    ends_at=self._parts.clock() + timedelta(days=days),
                    stops_model=starts_server,
                )
            )
            self._mark(shadow, VersionStatus.CANDIDATE, VersionStatus.SHADOW, reason)
            self._changed()
            return shadow

    def stop(self, shadow_id: str, *, reason: str) -> Shadow:
        """When this returns, the gateway begins no new answer in shadow for this task."""
        reason = checked_reason(reason)
        with self._lock:
            shadow = self._store.get(shadow_id)
            if not shadow.is_active:
                raise ShadowNotPossibleError(
                    "This shadow has already ended.", next_step="Start a new one if you need it."
                )
            return self._end(shadow, reason, by_the_app=False)

    def _line_of(self, task: str) -> str | None:
        for known in self._routing.policies.active().intact().tasks:
            if known.name == task:
                return known.line_id
        raise ShadowNotPossibleError(
            f"The active policy has no task “{task}”.", next_step="Choose a task of the policy."
        )

    def _checked_limit(
        self, target: gateway.Target, limit: Money | None, *, is_scored: bool
    ) -> Money | None:
        if _is_free(target) and not is_scored:
            return None
        if limit is None or limit.total_picos <= 0:
            raise ShadowNotPossibleError(
                "This shadow costs money, so it needs a limit above zero.",
                next_step="Enter what it may cost at most.",
            )
        if _is_free(target):
            return limit
        price = price_at(target, self._parts.clock())
        if price is None:
            raise ShadowNotPossibleError(
                f"Nobody knows what “{target.name}” costs, so no limit can be kept.",
                next_step="Enter its price on the prices screen first.",
            )
        if price.currency != limit.currency:
            raise ShadowNotPossibleError(
                f"“{target.name}” costs {price.currency}, so the limit must be in it, too.",
                next_step=f"Enter the limit in {price.currency}.",
            )
        return limit

    def _set_budget(self, shadow_id: str, task: str, limit: Money) -> None:
        budget = Budget(
            name=f"Shadow of “{task}”",
            scope=BudgetScope.JOB,
            scope_id=job_of(shadow_id),
            limit=limit,
            period=BudgetPeriod.TOTAL,
        )
        try:
            self._parts.cost.set_budget(budget, reason="Set together with the shadow.")
        except CostError as error:
            raise ShadowNotPossibleError(
                f"The limit could not be set. {error.detail}", next_step=error.next_step
            ) from None

    def spent(self, shadow: Shadow) -> BudgetState | None:
        """What the shadow and its scoring have cost. None: nothing of it costs money."""
        if shadow.limit is None:
            return None
        found = self._parts.cost.budgets(BudgetScope.JOB, job_of(shadow.id))
        return found[0][1] if found else None

    # What the app does by itself

    def look_after(self) -> None:
        """Called every few seconds. It ends what is over, and keeps the models running."""
        with self._lock:
            active = self._store.active()
            if active and self._routing.policies.active().policy is None:
                return  # The gateway refuses everything until a person has chosen a policy.
            for shadow in active:
                try:
                    if (reason := self._why_over(shadow)) is not None:
                        self._end(shadow, reason, by_the_app=True)
                except Exception:
                    log.exception("A shadow could not be looked after")
            for shadow in self._store.with_model_to_stop():
                try:
                    if self._servers.stop_unless_needed(shadow.target_id):
                        self._store.model_stopped(shadow.id)
                except Exception:
                    log.exception("The model server of a shadow could not be stopped")
            self._store.give_up_old_scores()

    def _why_over(self, shadow: Shadow) -> str | None:
        if self._parts.clock() >= shadow.ends_at:
            return "The planned time is over."
        if shadow.task not in {t.name for t in self._routing.policies.active().intact().tasks}:
            return f"The active policy does not know the task “{shadow.task}” any more."
        try:
            self._rollouts.model_of(shadow.target_id)
        except RouterNotFoundError:
            return f"“{shadow.target_name}” was removed."
        if self._routing.models_of_task(shadow.task) == [shadow.target_id]:
            return f"“{shadow.target_name}” gives the real answers now."
        if shadow.skipped.get(_NO_MONEY):
            return "A budget does not allow another answer."
        if (state := self.spent(shadow)) is not None and state.left.total_picos <= 0:
            return f"It has used up its limit of {state.limit.show()}."
        if self._store.answers(shadow.id) >= MOST_ANSWERS:
            return f"It has {MOST_ANSWERS:,} answers. More would say nothing new."
        model = self._routing.may_get(shadow.model, shadow.task)
        self._servers.start(shadow.model, model.target.refusal)
        return None

    def problem_of(self, shadow: Shadow) -> str | None:
        """Why the model gives no answers now, although the shadow runs."""
        try:
            model: Resolved = self._routing.may_get(shadow.model, shadow.task)
        except RouterError as error:
            return error.detail
        if model.target.refusal is not None:
            return model.target.refusal.reason
        if not model.target.proofs:
            return f"It has not passed the tests for “{shadow.task}” any more."
        return None

    def _end(self, shadow: Shadow, reason: str, *, by_the_app: bool) -> Shadow:
        actor = THE_APP if by_the_app else self._parts.security.identity.current()
        ended = self._store.end(shadow.id, reason, actor)
        self._changed()
        self._mark(shadow, VersionStatus.SHADOW, VersionStatus.CANDIDATE, reason)
        return ended

    def _mark(self, shadow: Shadow, before: VersionStatus, now: VersionStatus, reason: str) -> None:
        """The registry shows that this version works in shadow. That is only for people, so
        nothing fails without it. A canary or the live version stays what it is."""
        others = {s.target_id for s in self._store.active() if s.id != shadow.id}
        if not shadow.model.startswith(VERSION) or shadow.target_id in others:
            return
        try:
            registry = self._parts.registry
            if registry.get(shadow.target_id).status is before:
                registry.set_status(shadow.target_id, now, reason=reason)
        except RegistryError as error:
            log.warning("The registry did not take the state of a shadow: %s", error.detail)


def _adds(rows: Sequence[_Asked], price: gateway.Price | None, percent: int) -> float | None:
    """In percent of what the same requests cost now. A request whose cost nobody knows says
    nothing about that, so only the others count."""
    if price is None:
        return None
    real = shadow = 0
    for row in rows:
        known = row.cost_micros is not None and row.output_tokens is not None
        if known and row.currency == price.currency:
            real += Money(row.cost_micros, row.currency, row.cost_picos).total_picos
            shadow += cost_picos(price, row.input_tokens or 0, row.output_tokens)
    return percent * shadow / real if real else None


def _is_free(target: gateway.Target) -> bool:
    """A version runs on this computer, also when its model server is still to be started. Its
    hours can cost money, but no single answer does."""
    return target.adds_no_cost or target.version_id is not None
