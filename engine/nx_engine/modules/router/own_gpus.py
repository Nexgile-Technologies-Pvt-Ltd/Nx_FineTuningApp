"""What 1M tokens cost on own GPUs: the paid hours, spread over the tokens that came out.

A GPU costs the same whether it works or waits. So the price follows from how much it really
did: the full days of the last week in the decision log. Until there is such a day, the number
of tokens that a person expects stands in. Every price comes with these assumptions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import ColumnElement, func, or_, select

from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.pricing import (
    GpuPrice,
    OwnGpuRate,
    PathKind,
    PricingError,
    own_gpu_rate,
)
from nx_engine.contracts.router import RouterError, RouterNotFoundError
from nx_engine.core.sql import epoch, larger
from nx_engine.modules.router.elsewhere import COPY, copies
from nx_engine.modules.router.log_queries import total
from nx_engine.modules.router.models import DecisionRow, GpuPlanRow, TargetRow
from nx_engine.modules.router.parts import Parts

#: The ID of the plan for the GPUs in this computer. All models on it share them.
THIS_COMPUTERS_GPUS = "local"
#: Full days that count for the measured tokens (proposed). One quiet day changes little then.
MEASURED_DAYS = 7
SECONDS_PER_HOUR = 3_600


class GpuPlanError(RouterError):
    code = "router.gpu_plan_not_allowed"
    next_step = "Correct the marked values."


@dataclass(frozen=True, slots=True, kw_only=True)
class GpuPlan:
    """What a person says about GPUs that they pay by the hour."""

    gpu: str
    """As in the price book."""
    gpu_count: int
    hours_per_day: int
    """The hours that are paid, idle time included."""
    tokens_per_day: int
    """What the person expects. Measured tokens replace it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Measured:
    """What the GPUs did in some full days, by the decision log."""

    days: int
    requests: int
    tokens: int
    busy_seconds: int
    """The time in which at least one request was under way."""


@dataclass(frozen=True, slots=True, kw_only=True)
class OwnGpuPrice:
    plan: GpuPlan
    path: str
    hourly: GpuPrice | None
    problem: str | None = None
    """Why there is no price for tokens."""
    next_step: str | None = None
    rate: OwnGpuRate | None = None
    """With its hours and tokens. The tokens are measured if ``measured`` has some."""
    full_use: OwnGpuRate | None = None
    """What the same tokens cost if the GPUs worked all the time at the measured speed."""
    measured: Measured | None = None
    needs_check: bool = False

    @property
    def is_measured(self) -> bool:
        return self.measured is not None and self.measured.tokens > 0

    @property
    def paid_hours(self) -> int:
        days = self.measured.days if self.measured is not None and self.is_measured else 1
        return self.plan.hours_per_day * days

    @property
    def use(self) -> Decimal | None:
        """The share of the paid hours in which the GPUs worked, from 0 to 1."""
        if self.measured is None or not self.is_measured:
            return None
        share = Decimal(self.measured.busy_seconds) / (self.paid_hours * SECONDS_PER_HOUR)
        return min(Decimal(1), share.quantize(Decimal("0.0001")))

    @property
    def tokens_per_second(self) -> int | None:
        """While they worked."""
        if self.measured is None or not self.measured.busy_seconds:
            return None
        return round(self.measured.tokens / self.measured.busy_seconds)


class OwnGpus:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self._days: dict[tuple[str, date], Measured | None] = {}

    # What a person entered

    def plan(self, plan_id: str) -> GpuPlan | None:
        with self._parts.read_session() as session:
            row = session.get(GpuPlanRow, plan_id)
            return _as_plan(row) if row is not None else None

    def save(self, plan_id: str, plan: GpuPlan) -> None:
        plan, path = _checked(plan), self._path_of(plan_id)
        with self._parts.session() as session:
            row = session.get(GpuPlanRow, plan_id)
            if row is None:
                row = GpuPlanRow(id=plan_id, **asdict(plan))
                session.add(row)
            for name, value in asdict(plan).items():
                setattr(row, name, value)
            self._parts.security.audit.record(
                "router.own_gpus_changed",
                "own_gpus",
                plan_id,
                asdict(plan) | {"price_path": path},
                session=session,
            )

    def remove(self, plan_id: str) -> None:
        with self._parts.session() as session:
            row = session.get(GpuPlanRow, plan_id)
            if row is None:
                raise RouterNotFoundError("Nobody entered anything about these GPUs yet.")
            session.delete(row)
            self._parts.security.audit.record(
                "router.own_gpus_removed", "own_gpus", plan_id, {}, session=session
            )

    def _path_of(self, plan_id: str) -> str:
        if plan_id == THIS_COMPUTERS_GPUS:
            return THIS_COMPUTER
        if (copy := copies(self._parts).get(plan_id)) is not None:
            return copy.price_path
        with self._parts.read_session() as session:
            target = session.get(TargetRow, plan_id)
        if target is None or target.removed_at is not None:
            raise RouterNotFoundError(f"There is no model with the ID {plan_id}.")
        if not is_own_gpu(target.price_path) or target.price_path == THIS_COMPUTER:
            raise GpuPlanError(
                f"“{target.name}” is not paid as an own GPU.",
                next_step="Give the model a way of buying that starts with own_gpu, "
                "for example own_gpu:datacentre.",
            )
        assert target.price_path is not None
        return target.price_path

    # The price

    def price(self, plan_id: str, path: str, at: datetime | None = None) -> OwnGpuPrice | None:
        """What tokens cost now, or by the hourly price of another day. None when nobody
        entered a plan."""
        at = at or self._parts.clock()
        plan = self.plan(plan_id)
        if plan is None:
            return None
        try:
            answer = self._parts.pricing.gpu_price(plan.gpu, path, at)
        except PricingError as error:
            return OwnGpuPrice(
                plan=plan, path=path, hourly=None, problem=error.detail, next_step=error.next_step
            )
        if answer.price is None:
            return OwnGpuPrice(
                plan=plan,
                path=path,
                hourly=None,
                problem=answer.reason,
                next_step=answer.next_step,
            )
        measured = self._measured(plan_id)
        found = OwnGpuPrice(
            plan=plan,
            path=path,
            hourly=answer.price,
            measured=measured,
            needs_check=answer.needs_check,
        )
        tokens = measured.tokens if measured and found.is_measured else plan.tokens_per_day
        rate = own_gpu_rate(answer.price, plan.gpu_count, found.paid_hours, tokens)
        full_use = None
        if measured is not None and found.is_measured and measured.busy_seconds:
            busy = Decimal(measured.busy_seconds) / SECONDS_PER_HOUR
            hours = min(busy, Decimal(found.paid_hours))
            full_use = own_gpu_rate(answer.price, plan.gpu_count, hours, tokens)
        return OwnGpuPrice(
            plan=plan,
            path=path,
            hourly=answer.price,
            measured=measured,
            needs_check=answer.needs_check,
            rate=rate,
            full_use=full_use,
        )

    def _measured(self, plan_id: str) -> Measured | None:
        """The full days of the last week. It is counted once a day, so a price stays the
        same for a whole day."""
        today = self._parts.clock().astimezone(UTC).date()
        if (plan_id, today) not in self._days:
            self._days = {k: v for k, v in self._days.items() if k[1] == today}
            self._days[plan_id, today] = self._count(plan_id, today)
        return self._days[plan_id, today]

    def _count(self, plan_id: str, today: date) -> Measured | None:
        ours = self._on_these_gpus(plan_id)
        until = datetime.combine(today, datetime.min.time(), UTC)
        since = until - timedelta(days=MEASURED_DAYS)
        with self._parts.read_session() as session:
            earlier = session.scalar(select(DecisionRow.id).where(ours, DecisionRow.at < since))
            if earlier is None:
                first = session.scalar(select(func.min(DecisionRow.at)).where(ours))
                if first is None:
                    return None
                # The day on which it began is not a full one.
                began = datetime.combine(first.date(), datetime.min.time(), UTC)
                since = max(since, began + timedelta(days=1))
            if since >= until:
                return None
            here = (ours, DecisionRow.at >= since, DecisionRow.at < until)
            requests, tokens = session.execute(
                select(
                    func.count(),
                    func.coalesce(total(DecisionRow.input_tokens), 0)
                    + func.coalesce(total(DecisionRow.output_tokens), 0),
                ).where(*here)
            ).one()
            # The union of all requests: two at the same time keep the GPUs busy only once.
            start = epoch(DecisionRow.at)
            spans = (
                select(start.label("begin"), (start + DecisionRow.total_ms / 1000).label("end"))
                .where(*here, DecisionRow.total_ms.is_not(None))
                .subquery()
            )
            before = func.max(spans.c.end).over(order_by=spans.c.begin, rows=(None, -1))
            ordered = select(spans.c.begin, spans.c.end, before.label("before")).subquery().c
            begins = larger(ordered.begin, func.coalesce(ordered.before, ordered.begin))
            busy = session.scalar(select(func.sum(larger(0.0, ordered.end - begins))))
        return Measured(
            days=(until - since).days,
            requests=requests,
            tokens=tokens,
            busy_seconds=round(busy or 0),
        )

    def _on_these_gpus(self, plan_id: str) -> ColumnElement[bool]:
        if plan_id != THIS_COMPUTERS_GPUS:
            return DecisionRow.target_id == plan_id
        on_this_computer = select(TargetRow.id).where(TargetRow.price_path == THIS_COMPUTER)
        is_ours = DecisionRow.version_id.is_not(None) & ~DecisionRow.target_id.startswith(COPY)
        return or_(is_ours, DecisionRow.target_id.in_(on_this_computer))


def is_own_gpu(path: str | None) -> bool:
    return path is not None and path.split(":")[0] == PathKind.OWN_GPU


def _as_plan(row: GpuPlanRow) -> GpuPlan:
    return GpuPlan(
        gpu=row.gpu,
        gpu_count=row.gpu_count,
        hours_per_day=row.hours_per_day,
        tokens_per_day=row.tokens_per_day,
    )


def _checked(plan: GpuPlan) -> GpuPlan:
    if not plan.gpu.strip():
        raise GpuPlanError("This price needs a GPU.", next_step="Choose one from the price book.")
    if not 1 <= plan.gpu_count <= 1_000:
        raise GpuPlanError("The number of GPUs has to be from 1 to 1,000.")
    if not 1 <= plan.hours_per_day <= 24:
        raise GpuPlanError("A day has 1 to 24 paid hours.")
    if plan.tokens_per_day < 1:
        raise GpuPlanError(
            "Without tokens there is no price for a token.",
            next_step="Enter how many tokens you expect on a usual day.",
        )
    return GpuPlan(
        gpu=plan.gpu.strip(),
        gpu_count=plan.gpu_count,
        hours_per_day=plan.hours_per_day,
        tokens_per_day=plan.tokens_per_day,
    )
