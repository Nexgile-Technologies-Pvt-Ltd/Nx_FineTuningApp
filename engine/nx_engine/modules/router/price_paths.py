"""All ways to buy an answer for one task, side by side, each with its price for this task."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from fractions import Fraction

from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.pricing import (
    TOKENS_PER_MILLION,
    Money,
    PriceAnswer,
    PriceStatus,
    PricingError,
    PurchasePath,
    TokenPrice,
    TokenUsage,
    round_half_even,
    token_cost,
)
from nx_engine.contracts.router import DecisionFilter, ModelKind, RouterError, Target
from nx_engine.modules.router.decision_log import FREE_CURRENCY, DecisionLog
from nx_engine.modules.router.elsewhere import COPY
from nx_engine.modules.router.own_gpus import THIS_COMPUTERS_GPUS, OwnGpuPrice, is_own_gpu
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.targets import VERSION, Targets

#: The days of the log that show how long a usual request is (proposed).
USUAL_DAYS = 30
#: Prices are shown for this many requests, because one alone costs less than a cent.
REQUESTS = 1_000


class SizeSource(StrEnum):
    GIVEN = "given"
    MEASURED = "measured"
    EXAMPLE = "example"


@dataclass(frozen=True, slots=True, kw_only=True)
class Size:
    """The tokens of a usual request."""

    input_tokens: int
    cached_input_tokens: int = 0
    output_tokens: int
    source: SizeSource = SizeSource.GIVEN
    requests: int = 0
    """How many requests were measured."""


#: Until the log knows this task (proposed).
EXAMPLE = Size(input_tokens=2_000, output_tokens=500, source=SizeSource.EXAMPLE)


class SizeError(RouterError):
    code = "router.size_not_allowed"
    next_step = "Correct the numbers of tokens."


@dataclass(frozen=True, slots=True, kw_only=True)
class PricedPath:
    """One way to get answers from one model."""

    name: str
    model_id: str | None
    kind: ModelKind | None
    path: str | None
    """As in the price book. None: nobody said how this model is paid."""
    region: str | None
    target_id: str | None = None
    """None: the price book has a price, but no service is set up for it."""
    price: TokenPrice | None = None
    own_gpu: OwnGpuPrice | None = None
    is_free: bool = False
    """A model on this computer, whose GPU hours nobody entered."""
    needs_check: bool = False
    cost: Money | None = None
    """For 1,000 usual requests."""
    per_million: Money | None = None
    """The blended price for 1M tokens of this size."""
    problem: str | None = None
    """Why there is no price."""
    next_step: str | None = None
    not_allowed: str | None = None
    """Why this model may not get this task."""
    is_cheapest: bool = False

    @property
    def way(self) -> PurchasePath | None:
        try:
            return PurchasePath.parse(self.path) if self.path is not None else None
        except PricingError:
            return None

    @property
    def can_answer(self) -> bool:
        return self.target_id is not None and self.not_allowed is None


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceComparison:
    task: str | None
    tasks: Sequence[str]
    on: date
    size: Size
    paths: Sequence[PricedPath]
    currencies: Sequence[str]


class PricePaths:
    def __init__(self, parts: Parts, targets: Targets, routing: Routing, log: DecisionLog) -> None:
        self._parts = parts
        self._targets = targets
        self._routing = routing
        self._log = log

    def compare(
        self, task: str | None = None, on: date | None = None, size: Size | None = None
    ) -> PriceComparison:
        now = self._parts.clock().astimezone(UTC)
        day = on or now.date()
        at = now if day == now.date() else datetime.combine(day, datetime.min.time(), UTC)
        policy = self._routing.policies.active().intact()
        known = next((t for t in policy.tasks if t.name == task), None)
        if task is not None and known is None:
            raise RouterError(
                f"The policy knows no task “{task}”.", next_step="Choose a task from the list."
            )
        size = _checked(size) if size is not None else self.usual_size(task)
        line_id = known.line_id if known is not None else None
        targets = [
            target
            for target in self._targets.every()
            if target.version_id is None or task is None or target.line_id == line_id
        ]
        paths = [self._path_of(target, task, at, size) for target in targets]
        paths += self._without_a_service(targets, at, size)
        paths.sort(key=_order)
        currencies = sorted({p.cost.currency for p in paths if p.cost and p.cost.total_picos})
        return PriceComparison(
            task=task,
            tasks=[t.name for t in policy.tasks],
            on=day,
            size=size,
            paths=_mark_the_cheapest(paths, currencies),
            currencies=currencies,
        )

    def usual_size(self, task: str | None) -> Size:
        """The average of the last 30 days."""
        since = self._parts.clock() - timedelta(days=USUAL_DAYS)
        rows = self._log.usage(DecisionFilter(since=since, task=task))
        counted = sum(row.requests - row.requests_without_tokens for row in rows)
        if not counted:
            return EXAMPLE
        return Size(
            input_tokens=round(sum(row.input_tokens for row in rows) / counted),
            cached_input_tokens=round(sum(row.cached_input_tokens for row in rows) / counted),
            output_tokens=round(sum(row.output_tokens for row in rows) / counted),
            source=SizeSource.MEASURED,
            requests=counted,
        )

    def _path_of(self, target: Target, task: str | None, at: datetime, size: Size) -> PricedPath:
        # A version that runs here has no way of buying. A copy at another place has one.
        path = target.price_path or (THIS_COMPUTER if target.version_id is not None else None)
        found = PricedPath(
            name=target.name,
            model_id=target.model_id,
            kind=target.kind,
            path=path,
            region=target.region,
            target_id=target.id,
            not_allowed=self._why_not(target, task),
        )
        if path is None or target.model_id is None:
            return replace(
                found,
                problem="Nobody entered how this model is paid.",
                next_step="Change the model, and enter its way of buying.",
            )
        if is_own_gpu(path):
            plan_id = THIS_COMPUTERS_GPUS if path == THIS_COMPUTER else target.id
            return _on_own_gpus(found, self._targets.gpus.price(plan_id, path, at), size)
        try:
            answer = self._parts.pricing.price(target.model_id, path, at)
        except PricingError as error:
            return replace(found, problem=error.detail, next_step=error.next_step)
        return _with_answer(found, answer, size)

    def _why_not(self, target: Target, task: str | None) -> str | None:
        if not target.ready:
            return target.not_ready_reason or "It cannot answer now."
        if task is None:
            return None
        is_here = target.version_id is not None and not target.id.startswith(COPY)
        name = f"{VERSION}{target.version_id}" if is_here else target.id
        proofs = self._routing.may_get(name, task).target.proofs
        if any(proof.task == task for proof in proofs):
            return None
        return "It has not passed the tests for this task."

    def _without_a_service(
        self, targets: Sequence[Target], at: datetime, size: Size
    ) -> list[PricedPath]:
        """The price book knows more ways to buy the same models."""
        used = {(target.model_id, target.price_path) for target in targets}
        models = {t.model_id: t for t in targets if t.model_id is not None and t.version_id is None}
        found = []
        for model_id, target in models.items():
            for price in self._parts.pricing.paths(model_id, at):
                if (model_id, str(price.path)) in used:
                    continue
                path = PricedPath(
                    name=model_id,
                    model_id=model_id,
                    kind=target.kind,
                    path=str(price.path),
                    region=price.path.region,
                )
                answer = PriceAnswer(PriceStatus.KNOWN, price)
                found.append(_with_answer(path, answer, size))
        return found


def _with_answer(found: PricedPath, answer: PriceAnswer[TokenPrice], size: Size) -> PricedPath:
    if answer.price is None:
        return replace(found, problem=answer.reason, next_step=answer.next_step)
    usage = TokenUsage(size.input_tokens, size.output_tokens, size.cached_input_tokens)
    one = token_cost(answer.price, usage).amount
    found = replace(found, price=answer.price, needs_check=answer.needs_check)
    return _at(found, one, size)


def _on_own_gpus(found: PricedPath, own: OwnGpuPrice | None, size: Size) -> PricedPath:
    if own is None and found.path == THIS_COMPUTER:
        nothing = Money.zero(FREE_CURRENCY)
        return replace(found, is_free=True, cost=nothing, per_million=nothing)
    if own is None:
        return replace(
            found,
            problem="Nobody entered the hours of these GPUs yet.",
            next_step="Enter the GPU, its paid hours and the tokens that you expect.",
        )
    if own.rate is None:
        return replace(found, own_gpu=own, problem=own.problem, next_step=own.next_step)
    # The gateway decides with the same rounded rate.
    rate = own.rate.per_million
    picos = (size.input_tokens + size.output_tokens) * rate.micros
    found = replace(found, own_gpu=own, needs_check=own.needs_check)
    return _at(found, Money.from_picos(picos, rate.currency), size)


def _at(found: PricedPath, one: Money, size: Size) -> PricedPath:
    """From the price of one request."""
    tokens = size.input_tokens + size.output_tokens
    blended = round_half_even(Fraction(one.total_picos * TOKENS_PER_MILLION, tokens))
    return replace(
        found,
        cost=Money.from_picos(one.total_picos * REQUESTS, one.currency),
        per_million=Money.from_picos(blended, one.currency).rounded(),
    )


def _order(path: PricedPath) -> tuple[object, ...]:
    """The cheapest first. Between equals the name and the way of buying decide, so the
    order is the same each time."""
    known = path.cost is not None
    cost = path.cost or Money.zero(FREE_CURRENCY)
    free = known and not cost.total_picos
    return (
        not known,
        "" if free else cost.currency,
        cost.total_picos,
        path.name,
        path.path or "",
        path.target_id or "",
    )


def _mark_the_cheapest(
    paths: Sequence[PricedPath], currencies: Sequence[str]
) -> Sequence[PricedPath]:
    """Only among those that can answer, and only when the prices can be compared."""
    if len(currencies) > 1:
        return paths
    first = next((p for p in paths if p.cost is not None and p.can_answer), None)
    return [replace(p, is_cheapest=p is first) for p in paths]


def _checked(size: Size) -> Size:
    if size.input_tokens < 0 or size.output_tokens < 0 or size.cached_input_tokens < 0:
        raise SizeError("A number of tokens cannot be below 0.")
    if size.input_tokens + size.output_tokens == 0:
        raise SizeError("A request without any tokens has no price.")
    if size.cached_input_tokens > size.input_tokens:
        raise SizeError("The cached tokens are a part of the request, so they cannot be more.")
    return size
