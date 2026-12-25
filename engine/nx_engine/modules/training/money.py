"""What a run holds of a budget, and what it pays.

Money is held for a part of the work and paid when the part ends: at a pause, or at the end of
the run. A run that lasts longer than planned holds more, one part after the other. So a budget
is never passed by surprise, and a refusal comes while there is still money for the last save.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nx_engine.contracts.compute import Estimate, Gpu, price_name
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    BudgetRefusedError,
    Cost,
    CostEntry,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage, Money, Pricing
from nx_engine.contracts.training import RunSpec, TargetKind
from nx_engine.core.types import utc_now

from .models import RunRow
from .plan import scope_of

SHARE = 10
"""A further part is a tenth of the planned cost (proposed)."""
SHORTEST_PART_S = 600
"""And at least what ten minutes cost, so that nobody asks all the time (proposed)."""
USED_GPUS = 1
"""A run trains on one GPU: "One process uses one GPU" (`workers/trainer/torch_backend.py`)."""


@dataclass(frozen=True, slots=True)
class Planned:
    """The upper estimate for the whole run. None means unknown."""

    seconds: int | None
    amount: Money | None

    @classmethod
    def of(cls, estimate: Estimate, amount: Money | None) -> Planned:
        return cls(estimate.time.high_seconds, amount)


def _rate(row: RunRow) -> float:
    """What one second costs, in micros. 0 when the run is free or nobody knows."""
    if not row.planned_seconds or not row.planned_micros:
        return 0.0
    return row.planned_micros / row.planned_seconds


def _part(row: RunRow) -> int:
    return max((row.planned_micros or 0) // SHARE, round(_rate(row) * SHORTEST_PART_S))


def _money(row: RunRow, micros: int | None) -> Money | None:
    if micros is None or row.currency is None:
        return None
    return Money(micros, row.currency)


def _key(row: RunRow) -> str:
    """One for each stretch of work between two payments."""
    return row.id if row.settled_seconds == 0 else f"{row.id}:{row.settled_seconds}"


def hold(cost: Cost, row: RunRow, *, running: bool) -> dict[str, Any]:
    """Holds what is left of the plan. The same call again changes nothing, so it also works
    after a restart of the engine, which forgets what was held. Gives the new values of the row.
    Raises `BudgetRefusedError`."""
    amount = row.planned_micros
    if amount is not None and row.settled_seconds:
        amount = max(amount - round(_rate(row) * row.settled_seconds), _part(row))
    held = cost.reserve(
        scope_of(row.project_id, row.line_id, row.id),
        _money(row, amount),
        key=_key(row),
        model=row.model_id,
        running=running,
    )
    if not held.decision.allowed:
        raise BudgetRefusedError(held.decision)
    if row.reservation_id != held.id:
        return {
            "reservation_id": held.id,
            "held_micros": amount,
            "more_reservations": [],
            "part_started_at": utc_now(),
        }
    for number in range(len(row.more_reservations)):
        _reserve_part(cost, row, number + 1)
    return {}


def hold_more(cost: Cost, row: RunRow, used_seconds: float) -> dict[str, Any]:
    """The next part, when what is held runs out soon. Empty when it is enough for now."""
    rate, part = _rate(row), _part(row)
    if not rate or row.held_micros is None:
        return {}
    spent = rate * (used_seconds - row.settled_seconds)
    if spent + part / 2 < row.held_micros:
        return {}
    more = _reserve_part(cost, row, len(row.more_reservations) + 1)
    return {
        "held_micros": row.held_micros + part,
        "more_reservations": [*row.more_reservations, more],
    }


def _reserve_part(cost: Cost, row: RunRow, number: int) -> str | None:
    held = cost.reserve(
        scope_of(row.project_id, row.line_id, row.id),
        _money(row, _part(row)),
        key=f"{_key(row)}/{number}",
        model=row.model_id,
        running=True,
    )
    if not held.decision.allowed:
        raise BudgetRefusedError(held.decision)
    return held.id


def ledger_item(row: RunRow, spec: RunSpec, gpu: Gpu | None) -> tuple[str, str]:
    """What the ledger entry names, and how it was bought. The price book knows the GPU by
    `price_name`, and a server by `own_gpu:<target id>`, as the estimate of `compute` does.
    Without a GPU the base model names what was trained."""
    item = price_name(gpu) if gpu is not None else spec.base_model.id
    path = THIS_COMPUTER if spec.target.kind is not TargetKind.SSH else f"own_gpu:{row.target_id}"
    return item, path


def paid_from(row: RunRow) -> datetime:
    """The time of the price of the next payment."""
    return row.part_started_at or row.started_at or row.created_at


def price_per_hour(pricing: Pricing, row: RunRow, spec: RunSpec, gpu: Gpu | None) -> Money | None:
    """What the ledger pays for one hour of this run, for all of its GPUs together. None when
    the price book has no price for it."""
    item, path = ledger_item(row, spec, gpu)
    answer = pricing.gpu_price(item, path, paid_from(row))
    if answer.price is None:
        return None
    return Money(answer.price.hourly_micros * USED_GPUS, answer.price.currency)


def settle(
    cost: Cost, row: RunRow, spec: RunSpec, gpu_seconds: int, gpu: Gpu | None = None
) -> dict[str, Any]:
    """Pays for the time since the last payment, and frees what was held."""
    seconds = gpu_seconds - row.settled_seconds
    if seconds > 0:
        item, path = ledger_item(row, spec, gpu)
        entry = CostEntry(
            key=f"training:{_key(row)}",
            occurred_at=paid_from(row),
            scope=scope_of(row.project_id, row.line_id, row.id),
            source=CostSource(SourceKind.JOB, row.id),
            item=item,
            path=path,
            usage=GpuUsage(USED_GPUS, seconds),
        )
        if row.reservation_id is not None:
            cost.settle(row.reservation_id, entry)
        else:
            cost.record(entry)
    elif row.reservation_id is not None:
        cost.release(row.reservation_id)
    for held in row.more_reservations:
        cost.release(held)
    return {
        "settled_seconds": max(gpu_seconds, row.settled_seconds),
        "reservation_id": None,
        "held_micros": None,
        "more_reservations": [],
    }
