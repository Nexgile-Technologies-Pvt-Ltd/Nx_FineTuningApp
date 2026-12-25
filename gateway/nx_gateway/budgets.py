"""What requests have cost since the ledger was asked last, and what the open ones may cost.

The ledger of the engine keeps the budgets. It says now and then how much of each is used,
and up to which entry of the log. The gateway adds what came after that entry, by the same
prices. So a budget holds although the gateway never asks anybody before a request, and
also while the engine is away.
"""

from __future__ import annotations

import json
from collections import Counter, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nx_gateway.decide import cost_picos, month_of, price_at
from nx_gateway.log import Entry
from nx_gateway.settings import Budget, Budgets, Target


@dataclass(frozen=True, slots=True, kw_only=True)
class _Cost:
    month: str
    agent_id: str | None
    project_id: str | None
    line_id: str | None
    currency: str
    picos: int
    shadow_id: str | None = None
    instance: str = ""
    number: int = 0


class Tally:
    def __init__(self, instance: str) -> None:
        self._budgets: tuple[Budget, ...] = ()
        self._starts: Sequence[str] = (instance,)
        """Every start of the gateway whose entries can be here, the oldest first."""
        self._since: deque[_Cost] = deque()
        self._held: dict[str, tuple[_Cost, ...]] = {}
        self._sums: Counter[tuple[str, str]] = Counter()

    @property
    def is_needed(self) -> bool:
        return bool(self._budgets)

    def recover(
        self,
        starts: Sequence[tuple[str, Mapping[int, bytes]]],
        targets: Mapping[str, Target],
        budgets: Budgets | None,
    ) -> None:
        """``starts`` holds the entries that the engine has not fetched yet, by the start of
        the gateway that they come from. The oldest start is the first one."""
        self._starts = [instance for instance, _ in starts]
        for instance, entries in starts if self.is_needed else ():
            for number, content in entries.items():
                values = json.loads(content)
                if (shadow := values.get("shadow")) is not None:
                    values |= shadow | {"agent_id": None}
                target = targets.get(values.get("target_id") or "")
                if target is not None:
                    values["at"] = datetime.fromisoformat(values["at"])
                    self._add(values, target, instance, number)
                    first = first_answer(values.get("details"))
                    if first is not None and first["target_id"] in targets:
                        self._add(values | first, targets[first["target_id"]], instance, number)
        self.apply(budgets)

    def apply(self, budgets: Budgets | None) -> None:
        """New amounts from the ledger. None: it cannot be read, so the old ones stay."""
        if budgets is None:
            return
        self._budgets = budgets.each
        counted = budgets.counted_instance
        if counted is not None and counted in self._starts:
            reached = self._starts.index(counted)
            while self._since:
                oldest = self._since[0]
                start = self._starts.index(oldest.instance)
                if (start, oldest.number) > (reached, budgets.counted_number):
                    break
                self._since.popleft()
        self._sums = Counter()
        for cost in (*self._since, *(cost for held in self._held.values() for cost in held)):
            self._count(cost, 1)

    def used(self, at: datetime) -> dict[str, int]:
        """How much of each budget is used, in the month of this time."""
        month = month_of(at)
        return {b.id: b.used_in(month) + self._sums[b.id, _period(b, month)] for b in self._budgets}

    def hold(
        self,
        entry: Entry,
        target: Target,
        cost: int,
        *,
        also: bool = False,
        shadow_id: str | None = None,
    ) -> None:
        """The request goes to this model now, and may cost this much. ``also``: another model
        has answered it before, and that answer has its price, too."""
        if not also:
            self.release(entry.id)
        currency = _currency(target, entry.at)
        if cost == 0 or currency is None or not self.is_needed:
            return
        held = _Cost(
            month=month_of(entry.at),
            agent_id=entry.agent_id,
            project_id=entry.project_id,
            line_id=target.line_id,
            currency=currency,
            picos=cost,
            shadow_id=shadow_id,
        )
        self._held[entry.id] = (*self._held.get(entry.id, ()), held)
        self._count(held, 1)

    def release(self, request_id: str) -> None:
        for held in self._held.pop(request_id, ()):
            self._count(held, -1)

    def add(
        self,
        entry: Entry,
        target: Target | None,
        instance: str,
        number: int,
        *,
        first_target: Target | None = None,
        shadow_id: str | None = None,
    ) -> None:
        """The request has ended. What it really used replaces what was held for it."""
        self.release(entry.id)
        if target is not None and self.is_needed:
            values = {
                "at": entry.at,
                "agent_id": entry.agent_id,
                "project_id": entry.project_id,
                "input_tokens": entry.input_tokens,
                "cached_input_tokens": entry.cached_input_tokens,
                "output_tokens": entry.output_tokens,
                "shadow_id": shadow_id,
            }
            self._add(values, target, instance, number)
            first = first_answer(entry.details)
            if first is not None and first_target is not None:
                self._add(values | first, first_target, instance, number)

    def _add(self, entry: Mapping[str, object], target: Target, instance: str, number: int) -> None:
        at, given, returned = entry["at"], entry["input_tokens"], entry["output_tokens"]
        cached = entry["cached_input_tokens"]
        assert isinstance(at, datetime)
        if target.adds_no_cost or not isinstance(given, int) or not isinstance(returned, int):
            return
        price = price_at(target, at)
        if price is None:
            return
        cost = _Cost(
            month=month_of(at),
            agent_id=_text(entry["agent_id"]),
            project_id=_text(entry["project_id"]),
            line_id=target.line_id,
            currency=price.currency,
            picos=cost_picos(price, given, returned, cached if isinstance(cached, int) else 0),
            shadow_id=_text(entry.get("shadow_id")),
            instance=instance,
            number=number,
        )
        self._since.append(cost)
        self._count(cost, 1)

    def _count(self, cost: _Cost, sign: int) -> None:
        for budget in self._budgets:
            if cost.currency == budget.currency and budget.covers(
                agent_id=cost.agent_id,
                project_id=cost.project_id,
                line_id=cost.line_id,
                shadow_id=cost.shadow_id,
            ):
                self._sums[budget.id, _period(budget, cost.month)] += sign * cost.picos


def first_answer(details: object) -> dict[str, Any] | None:
    """What an answer used that nobody got, because a stronger model answered instead."""
    hard = details.get("hard_case") if isinstance(details, dict) else None
    first = hard.get("first") if isinstance(hard, dict) else None
    return first if isinstance(first, dict) else None


def _period(budget: Budget, month: str) -> str:
    return month if budget.month is not None else ""


def _currency(target: Target, at: datetime) -> str | None:
    price = None if target.adds_no_cost else price_at(target, at)
    return price.currency if price is not None else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None
