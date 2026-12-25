"""Filters and sums over the decision log.

Old entries become sums for each hour, and a long log has running sums. A total has to count
each request once, so ``places`` says what to read where. Every filter here works on the entries
and on the sums.
"""

from __future__ import annotations

from array import array
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from nx_gateway.timing import percentile
from sqlalchemy import BigInteger, ColumnElement, Select, case, cast, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DecisionFilter,
    LatencySummary,
    Result,
    UsageGroup,
    UsageRow,
)
from nx_engine.modules.router.models import (
    GATEWAY_ROW,
    DecisionRow,
    GatewayRow,
    LogHourRow,
    LogSumRow,
)

_COLUMNS = {
    UsageGroup.PROJECT: "project_id",
    UsageGroup.AGENT: "agent_id",
    UsageGroup.TASK: "task",
    UsageGroup.LINE: "line_id",
    UsageGroup.VERSION: "version_id",
    UsageGroup.TARGET: "target_id",
    UsageGroup.KIND: "kind",
}
_EQUAL = (
    "project_id",
    "agent_id",
    "task",
    "line_id",
    "version_id",
    "target_id",
    "policy_version_id",
)
_ONLY_IN_ENTRIES = ("user_digest", "conversation_digest")

ADDED_UP = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "cost_micros",
    "cost_picos",
)


def total(value: Any) -> ColumnElement[int]:
    """A sum of whole numbers. PostgreSQL would make a decimal number of it."""
    return cast(func.sum(value), BigInteger)


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyUse:
    """What came with one key in a period."""

    key_id: str
    requests: int
    refused: int
    """By a limit, a budget or a rule. They are part of ``requests``."""
    failed: int
    input_tokens: int
    output_tokens: int
    costs: tuple[Money, ...]
    """One for each currency, and none without a known price."""


type Table = type[DecisionRow | LogHourRow | LogSumRow]

#: Without the answers that nobody got, because a stronger model answered the hard case.
IS_REQUEST = DecisionRow.part_of.is_(None)
REQUESTS = case((IS_REQUEST, 1), else_=0)
WITHOUT_TOKENS = case((IS_REQUEST & DecisionRow.input_tokens.is_(None), 1), else_=0)


def narrow[S: Select[*tuple[Any, ...]]](
    query: S, where: DecisionFilter | None, table: Table = DecisionRow
) -> S:
    w = where or DecisionFilter()
    if not w.include_tests:
        query = query.where(table.is_test.is_(False))
    if w.since is not None:
        query = query.where(table.at >= w.since)
    if w.until is not None:
        query = query.where(table.at < w.until)
    names = _EQUAL + _ONLY_IN_ENTRIES if table is DecisionRow else _EQUAL
    for name in names:
        if (value := getattr(w, name)) is not None:
            query = query.where(getattr(table, name) == value)
    if w.unknown_task:
        query = query.where(table.unknown_task.is_(True))
    if w.results:
        query = query.where(table.result.in_(sorted(w.results)))
    return query


def _requests(table: Table) -> Any:
    return getattr(table, "requests", REQUESTS)


@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    """One table with a part of the requests that a filter means."""

    table: Table
    where: DecisionFilter
    which: ColumnElement[bool] | None = None

    def narrow[S: Select[*tuple[Any, ...]]](self, query: S) -> S:
        query = narrow(query, self.where, self.table)
        return query if self.which is None else query.where(self.which)


def places(session: Session, where: DecisionFilter | None) -> list[Place]:
    """What to read for a total. Together, these places have each request once."""
    w = where or DecisionFilter()
    if any(getattr(w, name) is not None for name in _ONLY_IN_ENTRIES):
        return [Place(table=DecisionRow, where=w)]
    old = Place(table=LogHourRow, where=w)
    gateway = session.get(GatewayRow, GATEWAY_ROW)
    done = gateway.summed_position if gateway is not None else 0
    since, until = w.since, w.until
    first = _full_hour(since + _ALMOST_AN_HOUR) if since is not None else None
    last = _full_hour(until) if until is not None else None
    if not done or (first is not None and last is not None and first >= last):
        return [Place(table=DecisionRow, where=w), old]
    # A group of sums that was added a moment ago is not read, because its entries still are.
    sums = LogSumRow.position <= done
    found = [
        old,
        Place(table=LogSumRow, where=replace(w, since=first, until=last), which=sums),
        Place(table=DecisionRow, where=w, which=DecisionRow.position > done),
    ]
    in_sums = DecisionRow.position <= done
    if since != first:
        found.append(Place(table=DecisionRow, where=replace(w, until=first), which=in_sums))
    if until != last:
        found.append(Place(table=DecisionRow, where=replace(w, since=last), which=in_sums))
    return found


_ALMOST_AN_HOUR = timedelta(hours=1) - timedelta.resolution


def _full_hour(moment: datetime) -> datetime:
    """The last full hour in UTC up to this moment."""
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def usage(
    session: Session, where: DecisionFilter | None, by: Sequence[UsageGroup]
) -> list[UsageRow]:
    found = _added_up(session, [_COLUMNS[group] for group in by], where)
    rows = [_usage_row(by, key, values) for key, values in found.items()]
    return sorted(
        rows, key=lambda r: [*(x or "" for x in r.keys.values()), str(r.cost and r.cost.currency)]
    )


def use_of_keys(session: Session, key_ids: Sequence[str], since: datetime) -> list[KeyUse]:
    """What came with each of these keys, tests included. Hours that were summed up before the
    app counted keys belong to no key."""
    where = DecisionFilter(since=since, include_tests=True)
    found: dict[str, list[UsageRow]] = defaultdict(list)
    refused: Counter[str] = Counter()
    for (key_id, result, currency), values in _added_up(
        session, ["key_id", "result"], where, key_ids
    ).items():
        assert key_id is not None
        row = _usage_row((), (currency,), values)
        found[key_id].append(row)
        refused[key_id] += row.requests if result == Result.REFUSED else 0
    return [_key_use(key_id, rows, refused[key_id]) for key_id, rows in found.items()]


@dataclass(frozen=True, slots=True, kw_only=True)
class HardCaseSum:
    task: str | None
    hard_case: str | None
    """As in the log, also FIRST_ANSWER and NO_CONFIDENCE."""
    signal: str | None
    requests: int
    cost: Money | None
    has_unknown_cost: bool


def hard_case_sums(session: Session, where: DecisionFilter) -> list[HardCaseSum]:
    found = []
    names = ["task", "hard_case", "signal"]
    for (*key, currency), values in _added_up(session, names, where).items():
        row = _usage_row((), (currency,), values)
        found.append(
            HardCaseSum(
                **dict(zip(names, key, strict=True)),
                requests=row.requests,
                cost=row.cost,
                has_unknown_cost=row.cost is None and row.input_tokens > 0,
            )
        )
    return found


def _key_use(key_id: str, rows: Sequence[UsageRow], refused: int) -> KeyUse:
    costs: dict[str, Money] = {}
    for cost in (row.cost for row in rows if row.cost is not None):
        before = costs.get(cost.currency)
        costs[cost.currency] = cost if before is None else before + cost
    return KeyUse(
        key_id=key_id,
        requests=sum(row.requests for row in rows),
        refused=refused,
        failed=sum(row.failed for row in rows),
        input_tokens=sum(row.input_tokens for row in rows),
        output_tokens=sum(row.output_tokens for row in rows),
        costs=tuple(costs[currency] for currency in sorted(costs)),
    )


def _added_up(
    session: Session,
    names: Sequence[str],
    where: DecisionFilter | None,
    key_ids: Sequence[str] | None = None,
) -> dict[tuple[str | None, ...], list[int]]:
    """The sums by the values of the columns ``names`` and by currency."""
    found: dict[tuple[str | None, ...], list[int]] = {}
    for place in places(session, where):
        for row in session.execute(_sums(place, names, key_ids)):
            key, values = tuple(row[: len(names) + 1]), row[len(names) + 1 :]
            before = found.get(key, [0] * len(values))
            found[key] = [a + int(b or 0) for a, b in zip(before, values, strict=True)]
    # What was taken out of a running sum leaves zeros.
    return {key: values for key, values in found.items() if any(values)}


def _sums(place: Place, names: Sequence[str], key_ids: Sequence[str] | None) -> Select[Any]:
    """One row for each group and currency. The order of the sums is that of _usage_row."""
    keys = [*names, "currency"]
    table = place.table
    wanted = [getattr(table, name) for name in [*keys, "result", *ADDED_UP]]
    without = getattr(table, "requests_without_tokens", WITHOUT_TOKENS)
    wanted += [_requests(table).label("requests"), without.label("requests_without_tokens")]
    # OFFSET 0 keeps the database from walking an index in the order of the groups. With a
    # million entries that takes ten times as long as reading the table once.
    query = place.narrow(select(*wanted))
    if key_ids is not None:
        query = query.where(table.key_id.in_(key_ids))
    rows = query.offset(0).subquery().c
    failed = rows.result.in_([Result.FAILED, Result.INTERRUPTED])
    groups = [rows[name] for name in keys]
    return select(
        *groups,
        total(rows.requests),
        total(case((failed, rows.requests), else_=0)),
        total(case((rows.result == Result.CANCELLED, rows.requests), else_=0)),
        total(rows.requests_without_tokens),
        *(total(rows[name]) for name in ADDED_UP),
    ).group_by(*groups)


def _usage_row(
    by: Sequence[UsageGroup], key: tuple[str | None, ...], values: list[int]
) -> UsageRow:
    *keys, currency = key
    requests, failed, cancelled, without, given, cached, returned, micros, picos = values
    cost = None
    if currency is not None:
        cost = Money.from_picos(micros * 1_000_000 + picos, currency)
    return UsageRow(
        keys=dict(zip(by, keys, strict=True)),
        cost=cost,
        requests=requests,
        failed=failed,
        cancelled=cancelled,
        input_tokens=given,
        cached_input_tokens=cached,
        output_tokens=returned,
        requests_without_tokens=without,
    )


def task_counts(session: Session, where: DecisionFilter) -> tuple[int, int, int]:
    """All requests, those with an unknown task, and those without any task."""
    sums = [0, 0, 0]
    for place in places(session, where):
        table = place.table
        count = _requests(table)
        no_task = table.unknown_task.is_(False) & table.task.is_(None)
        query = select(
            total(count),
            total(case((table.unknown_task.is_(True), count), else_=0)),
            total(case((no_task, count), else_=0)),
        )
        row = session.execute(place.narrow(query)).one()
        sums = [a + int(b or 0) for a, b in zip(sums, row, strict=True)]
    return sums[0], sums[1], sums[2]


def latency(session: Session, where: DecisionFilter | None) -> LatencySummary:
    columns = (DecisionRow.first_token_ms, DecisionRow.total_ms, DecisionRow.added_ms)
    requests = 0
    # Sorting here takes a second for a million entries. In SQLite it takes much longer.
    measured = [array("d") for _ in columns]
    for row in session.execute(narrow(select(*columns), where).where(IS_REQUEST)):
        requests += 1
        for values, value in zip(measured, row, strict=True):
            if value is not None:
                values.append(value)
    ordered = [sorted(values) for values in measured]
    first, total, added = ([percentile(values, p) for p in (50, 95)] for values in ordered)
    return LatencySummary(
        requests=requests,
        first_token_ms_p50=first[0],
        first_token_ms_p95=first[1],
        total_ms_p50=total[0],
        total_ms_p95=total[1],
        added_ms_p50=added[0],
        added_ms_p95=added[1],
    )
