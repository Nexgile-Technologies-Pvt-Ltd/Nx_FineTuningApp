"""Add up lines by day, task, agent and model, with the reasons for every line that is left out."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nx_engine.contracts.fit import FitError
from nx_engine.contracts.pricing import Money

from .interpret import Skipped, Use
from .prices import PriceFinder, UsageSpendBasis, UsageSpendWhy

MAX_NAMES = 10_000
MAX_NAME_LENGTH = 200
_GROUPS_IN_MEMORY = 50_000
_EXAMPLES = 5


@dataclass(slots=True)
class _Group:
    lines: int = 0
    first_line: int = 0
    last_line: int = 0
    requests: int = 0
    without_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached: int = 0
    cache_write: int = 0
    spend_picos: int = 0


@dataclass(slots=True)
class SkippedLines:
    count: int = 0
    lines: list[int] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Tally:
    """The sums over the whole file. They must match the file, so nothing here is rounded."""

    lines: int = 0
    counted: int = 0
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    assumed_output_tokens: int = 0
    spend_picos: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, SkippedLines] = field(default_factory=dict)
    without: dict[str, int] = field(default_factory=dict)
    """Lines that do not say something, by what is missing."""


class Grouper:
    """Holds the groups in memory and hands them on in parts, so that the memory stays small."""

    def __init__(self, finder: PriceFinder, write: Callable[[list[dict[str, Any]]], None]) -> None:
        self._finder = finder
        self._write = write
        self._groups: dict[tuple[Any, ...], _Group] = {}
        self._names: dict[str, set[str]] = {"task": set(), "agent": set(), "model": set()}
        self.tally = Tally()

    def skip(self, number: int, skipped: Skipped) -> None:
        self.tally.lines += 1
        found = self.tally.skipped.setdefault(skipped.code, SkippedLines())
        found.count += 1
        if len(found.lines) < _EXAMPLES:
            found.lines.append(number)
            if skipped.example:
                found.examples.append(skipped.example)

    def add(self, number: int, use: Use) -> None:
        self._check_names(number, use)
        tally = self.tally
        tally.lines += 1
        tally.counted += 1
        requests = use.requests or 0
        # Long prompts can have a rate of their own, so they are added up apart.
        rate = (
            self._finder.longest_rate(use.model, use.day, -(-use.input_tokens // max(requests, 1)))
            if use.spend_picos is None and use.input_tokens
            else 0
        )
        key = (
            use.day,
            use.task,
            use.agent,
            use.model,
            use.currency if use.spend_picos is not None else None,
            use.input_tokens is None,
            use.output_tokens is None,
            use.output_assumed,
            rate,
        )
        group = self._groups.get(key)
        if group is None:
            if len(self._groups) >= _GROUPS_IN_MEMORY:
                self.hand_on()
            group = self._groups[key] = _Group(first_line=number)
        group.lines += 1
        group.last_line = number
        group.requests += requests
        group.input_tokens += use.input_tokens or 0
        group.output_tokens += use.output_tokens or 0
        group.cached += use.cached
        group.cache_write += use.cache_write
        tally.requests += requests
        tally.input_tokens += use.input_tokens or 0
        if use.output_assumed:
            tally.assumed_output_tokens += use.output_tokens or 0
        else:
            tally.output_tokens += use.output_tokens or 0
        if use.spend_picos is not None:
            group.spend_picos += use.spend_picos
            tally.spend_picos[use.currency] = (
                tally.spend_picos.get(use.currency, 0) + use.spend_picos
            )
        if use.requests is None:
            group.without_requests += 1
        for name, missing in (
            ("requests", use.requests is None),
            ("input_tokens", use.input_tokens is None),
            ("output_tokens", use.output_tokens is None),
            ("spend", use.spend_picos is None),
            ("task", not use.task),
            ("model", not use.model),
        ):
            if missing:
                tally.without[name] = tally.without.get(name, 0) + 1

    def _check_names(self, number: int, use: Use) -> None:
        for kind, name in (("task", use.task), ("agent", use.agent), ("model", use.model)):
            known = self._names[kind]
            if name in known:
                continue
            if len(name) > MAX_NAME_LENGTH:
                raise FitError(
                    "usage_names_too_long",
                    f"The {kind} in line {number:,} has {len(name):,} characters. The column seems "
                    "to hold texts, not names.",
                    f"Choose the column that names the {kind}, or leave it out.",
                )
            known.add(name)
            if len(known) > MAX_NAMES:
                raise FitError(
                    "usage_too_many_names",
                    f"The chosen column has more than {MAX_NAMES:,} different values for the {kind}, "
                    "so it seems to number the requests.",
                    f"Choose the column that names the {kind}, or leave it out.",
                )

    def hand_on(self) -> None:
        """Pass on all groups with their spend."""
        rows = []
        for key, group in self._groups.items():
            day, task, agent, model, currency, no_input, no_output, assumed, _ = key
            row: dict[str, Any] = {
                "day": day,
                "task": task,
                "agent": agent,
                "model": model,
                "lines": group.lines,
                "first_line": group.first_line,
                "last_line": group.last_line,
                "requests": group.requests,
                "lines_without_requests": group.without_requests,
                "input_tokens": None if no_input else group.input_tokens,
                "cached_tokens": group.cached,
                "cache_write_tokens": group.cache_write,
                "output_tokens": None if no_output else group.output_tokens,
                "output_assumed": assumed,
            }
            if currency is not None:
                row |= spend_values(
                    UsageSpendBasis.FILE,
                    UsageSpendWhy.NONE,
                    Money.from_picos(group.spend_picos, currency),
                )
            else:
                row |= calculated(self._finder, row)
            rows.append(row)
        self._groups.clear()
        if rows:
            self._write(rows)


def calculated(finder: PriceFinder, row: dict[str, Any]) -> dict[str, Any]:
    """The spend of a group whose file does not name it."""
    spend = finder.spend(
        model=row["model"],
        day=row["day"],
        requests=row["requests"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        output_assumed=row["output_assumed"],
        cached=row["cached_tokens"],
        cache_write=row["cache_write_tokens"],
    )
    return spend_values(spend.basis, spend.why, spend.amount, spend.price_id)


def spend_values(
    basis: UsageSpendBasis, why: UsageSpendWhy, amount: Money | None, price_id: str | None = None
) -> dict[str, Any]:
    return {
        "spend_basis": basis.value,
        "spend_why": why.value,
        "spend_micros": amount.micros if amount else None,
        "spend_picos": amount.picos if amount else None,
        "currency": amount.currency if amount else None,
        "price_id": price_id,
    }
