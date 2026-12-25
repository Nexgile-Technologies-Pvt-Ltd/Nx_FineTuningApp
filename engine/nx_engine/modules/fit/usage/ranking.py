"""Rank tasks, agents or models by what they cost (FIT-3), and open the lines behind a number."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from fractions import Fraction
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.fit import FitError
from nx_engine.contracts.pricing import PICOS_PER_MICRO

from ..models import UsageImportRow, UsageRow
from .prices import UsageSpendBasis
from .service import UsageImportState


class UsageGroup(StrEnum):
    TASK = "task"
    AGENT = "agent"
    MODEL = "model"


class UsageSort(StrEnum):
    SPEND = "spend"
    VOLUME = "volume"  # input and output tokens together
    RATIO = "ratio"  # input tokens for each output token
    REQUESTS = "requests"


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageFilter:
    """An empty name means "the file does not name it". None means "all"."""

    project_id: str
    task: str | None = None
    agent: str | None = None
    model: str | None = None
    import_id: str | None = None
    first_day: date | None = None
    last_day: date | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        counted = select(UsageImportRow.id).where(
            UsageImportRow.project_id == self.project_id,
            UsageImportRow.state == UsageImportState.DONE,
        )
        found = [UsageRow.project_id == self.project_id, UsageRow.import_id.in_(counted)]
        for column, name in (
            (UsageRow.task, self.task),
            (UsageRow.agent, self.agent),
            (UsageRow.model, self.model),
            (UsageRow.import_id, self.import_id),
        ):
            if name is not None:
                found.append(column == name)
        if self.first_day is not None:
            found.append(UsageRow.day >= self.first_day)
        if self.last_day is not None:
            found.append(UsageRow.day <= self.last_day)
        return found


@dataclass(slots=True)
class Ranked:
    """The use of one task, agent or model. Spend is in millionths of a micro-unit, by currency."""

    name: str
    lines: int = 0
    requests: int = 0
    lines_without_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    assumed_output_tokens: int = 0
    lines_without_input: int = 0
    lines_without_output: int = 0
    lines_without_spend: int = 0
    both_input: int = 0  # of the lines that give input and output
    both_output: int = 0
    spend: dict[str, dict[UsageSpendBasis, int]] = field(default_factory=dict)
    first_day: date | None = None
    last_day: date | None = None

    @property
    def volume(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def ratio(self) -> Fraction | None:
        """Input tokens for each output token. None when the output is unknown or zero."""
        return Fraction(self.both_input, self.both_output) if self.both_output else None

    def spent(self, currency: str | None) -> int | None:
        parts = self.spend.get(currency or "")
        return sum(parts.values()) if parts else None

    def add(self, found: Any) -> None:
        self.lines += int(found.lines)
        for name in (
            "requests",
            "lines_without_requests",
            "input_tokens",
            "output_tokens",
            "assumed_output_tokens",
            "lines_without_input",
            "lines_without_output",
            "both_input",
            "both_output",
        ):
            setattr(self, name, getattr(self, name) + int(getattr(found, name) or 0))
        if found.spend_basis == UsageSpendBasis.UNKNOWN:
            self.lines_without_spend += int(found.lines)
        else:
            basis = UsageSpendBasis(found.spend_basis)
            parts = self.spend.setdefault(found.currency, {})
            picos = int(found.micros or 0) * PICOS_PER_MICRO + int(found.picos or 0)
            parts[basis] = parts.get(basis, 0) + picos
        self.first_day = min(filter(None, (self.first_day, found.first_day)))
        self.last_day = max(filter(None, (self.last_day, found.last_day)))


@dataclass(frozen=True, slots=True, kw_only=True)
class Ranking:
    items: tuple[Ranked, ...]
    total: Ranked
    currency: str | None
    """The currency of the ranking. Amounts in another one are never converted."""
    currencies: tuple[str, ...]


def rank(
    session: Session,
    chosen: UsageFilter,
    group_by: UsageGroup,
    sort: UsageSort = UsageSort.SPEND,
    *,
    ascending: bool = False,
    currency: str | None = None,
) -> Ranking:
    column = {
        UsageGroup.TASK: UsageRow.task,
        UsageGroup.AGENT: UsageRow.agent,
        UsageGroup.MODEL: UsageRow.model,
    }[group_by]
    both = and_(UsageRow.input_tokens.is_not(None), UsageRow.output_tokens.is_not(None))
    query = (
        select(
            column.label("name"),
            UsageRow.currency,
            UsageRow.spend_basis,
            func.sum(UsageRow.lines).label("lines"),
            func.sum(UsageRow.requests).label("requests"),
            func.sum(UsageRow.lines_without_requests).label("lines_without_requests"),
            func.sum(UsageRow.input_tokens).label("input_tokens"),
            func.sum(UsageRow.output_tokens).label("output_tokens"),
            func.sum(case((UsageRow.output_assumed, UsageRow.output_tokens), else_=0)).label(
                "assumed_output_tokens"
            ),
            func.sum(case((UsageRow.input_tokens.is_(None), UsageRow.lines), else_=0)).label(
                "lines_without_input"
            ),
            func.sum(case((UsageRow.output_tokens.is_(None), UsageRow.lines), else_=0)).label(
                "lines_without_output"
            ),
            func.sum(case((both, UsageRow.input_tokens), else_=0)).label("both_input"),
            func.sum(case((both, UsageRow.output_tokens), else_=0)).label("both_output"),
            func.sum(UsageRow.spend_micros).label("micros"),
            func.sum(UsageRow.spend_picos).label("picos"),
            func.min(UsageRow.day).label("first_day"),
            func.max(UsageRow.day).label("last_day"),
        )
        .where(*chosen.conditions())
        .group_by(column, UsageRow.currency, UsageRow.spend_basis)
    )
    items: dict[str, Ranked] = {}
    total = Ranked("")
    lines_in: dict[str, int] = {}
    for found in session.execute(query):
        items.setdefault(found.name, Ranked(found.name)).add(found)
        total.add(found)
        if found.currency:
            lines_in[found.currency] = lines_in.get(found.currency, 0) + int(found.lines)
    currencies = tuple(sorted(lines_in, key=lambda code: (-lines_in[code], code)))
    if currency is None and currencies:
        currency = currencies[0]
    return Ranking(
        items=tuple(_in_order(items.values(), sort, currency, ascending=ascending)),
        total=total,
        currency=currency,
        currencies=currencies,
    )


def _in_order(
    items: Any, sort: UsageSort, currency: str | None, *, ascending: bool
) -> Sequence[Ranked]:
    """Unknown values come last in both directions, and equal ones in the order of their names."""

    def value(item: Ranked) -> Fraction | int | None:
        match sort:
            case UsageSort.SPEND:
                return item.spent(currency)
            case UsageSort.VOLUME:
                return item.volume
            case UsageSort.RATIO:
                return item.ratio
            case UsageSort.REQUESTS:
                return item.requests

    by_name = sorted(items, key=lambda item: item.name)
    known = [item for item in by_name if value(item) is not None]
    known.sort(key=lambda item: value(item) or 0, reverse=not ascending)
    return known + [item for item in by_name if value(item) is None]


@dataclass(frozen=True, slots=True, kw_only=True)
class SpendGap:
    """Lines whose spend is unknown or estimated, with the reason."""

    model: str
    basis: UsageSpendBasis
    why: str
    lines: int
    requests: int


def gaps(session: Session, chosen: UsageFilter) -> tuple[SpendGap, ...]:
    query = (
        select(
            UsageRow.model,
            UsageRow.spend_basis,
            UsageRow.spend_why,
            func.sum(UsageRow.lines).label("lines"),
            func.sum(UsageRow.requests).label("requests"),
        )
        .where(*chosen.conditions(), UsageRow.spend_why != "")
        .group_by(UsageRow.model, UsageRow.spend_basis, UsageRow.spend_why)
        .order_by(func.sum(UsageRow.lines).desc(), UsageRow.model)
        .limit(200)
    )
    return tuple(
        SpendGap(
            model=found.model,
            basis=UsageSpendBasis(found.spend_basis),
            why=found.spend_why,
            lines=int(found.lines),
            requests=int(found.requests),
        )
        for found in session.execute(query)
    )


def rows(
    session: Session, chosen: UsageFilter, cursor: str | None, limit: int
) -> tuple[list[tuple[UsageRow, str]], str | None]:
    """The lines behind a number, the newest day first, each with the name of its file."""
    query = (
        select(UsageRow, UsageImportRow.file_name)
        .join(UsageImportRow, UsageImportRow.id == UsageRow.import_id)
        .where(*chosen.conditions())
        .order_by(UsageRow.day.desc(), UsageRow.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        day, last = _read_cursor(cursor)
        query = query.where(or_(UsageRow.day < day, and_(UsageRow.day == day, UsageRow.id < last)))
    found = [(row, name) for row, name in session.execute(query)]
    if len(found) <= limit:
        return found, None
    end = found[limit - 1][0]
    text = f"{end.day.isoformat()} {end.id}"
    return found[:limit], base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _read_cursor(cursor: str) -> tuple[date, int]:
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        day, _, last = text.partition(" ")
        return date.fromisoformat(day), int(last)
    except (ValueError, binascii.Error):
        raise FitError(
            "usage_bad_cursor",
            "The position in this list is not valid.",
            "Load the list again from the start.",
            status=400,
        ) from None
