"""Filters and sums over the decision log.

Old entries become sums for each hour. A total has to count both, so every filter here
works on the entries and on the hours.
"""

from __future__ import annotations

from array import array
from collections.abc import Sequence
from typing import Any

from nx_gateway.timing import percentile
from sqlalchemy import Select, case, func, literal, select
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DecisionFilter,
    LatencySummary,
    Result,
    UsageGroup,
    UsageRow,
)
from nx_engine.modules.router.models import DecisionRow, LogHourRow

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

type Table = type[DecisionRow | LogHourRow]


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
    names = _EQUAL if table is LogHourRow else _EQUAL + _ONLY_IN_ENTRIES
    for name in names:
        if (value := getattr(w, name)) is not None:
            query = query.where(getattr(table, name) == value)
    if w.unknown_task:
        query = query.where(table.unknown_task.is_(True))
    if w.results:
        query = query.where(table.result.in_(sorted(w.results)))
    return query


def usage(
    session: Session, where: DecisionFilter | None, by: Sequence[UsageGroup]
) -> list[UsageRow]:
    names = [_COLUMNS[group] for group in by]
    tables: list[Table] = [DecisionRow]
    if where is None or all(getattr(where, name) is None for name in _ONLY_IN_ENTRIES):
        tables.append(LogHourRow)
    found: dict[tuple[str | None, ...], list[int]] = {}
    for table in tables:
        for row in session.execute(_sums(table, names, where)):
            key, values = tuple(row[: len(by) + 1]), [int(v or 0) for v in row[len(by) + 1 :]]
            before = found.get(key, [0] * len(values))
            found[key] = [a + b for a, b in zip(before, values, strict=True)]
    rows = [_usage_row(by, key, values) for key, values in found.items()]
    return sorted(
        rows, key=lambda r: [*(x or "" for x in r.keys.values()), str(r.cost and r.cost.currency)]
    )


def _sums(table: Table, names: Sequence[str], where: DecisionFilter | None) -> Select[Any]:
    """One row for each group and currency. The order of the sums is that of _usage_row."""
    keys = [*names, "currency"]
    wanted = [getattr(table, name) for name in [*keys, "result", *ADDED_UP]]
    if table is LogHourRow:
        wanted += [LogHourRow.requests, LogHourRow.requests_without_tokens]
    else:
        without = case((DecisionRow.input_tokens.is_(None), 1), else_=0)
        wanted += [literal(1).label("requests"), without.label("requests_without_tokens")]
    # OFFSET 0 keeps the database from walking an index in the order of the groups. With a
    # million entries that takes ten times as long as reading the table once.
    rows = narrow(select(*wanted), where, table).offset(0).subquery().c
    failed = rows.result.in_([Result.FAILED, Result.INTERRUPTED])
    groups = [rows[name] for name in keys]
    return select(
        *groups,
        func.sum(rows.requests),
        func.sum(case((failed, rows.requests), else_=0)),
        func.sum(case((rows.result == Result.CANCELLED, rows.requests), else_=0)),
        func.sum(rows.requests_without_tokens),
        *(func.sum(rows[name]) for name in ADDED_UP),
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
    tables: tuple[Table, ...] = (DecisionRow, LogHourRow)
    for table in tables:
        count: Any = LogHourRow.requests if table is LogHourRow else 1
        no_task = table.unknown_task.is_(False) & table.task.is_(None)
        query = select(
            func.sum(count),
            func.sum(case((table.unknown_task.is_(True), count), else_=0)),
            func.sum(case((no_task, count), else_=0)),
        )
        row = session.execute(narrow(query, where, table)).one()
        sums = [a + int(b or 0) for a, b in zip(sums, row, strict=True)]
    return sums[0], sums[1], sums[2]


def latency(session: Session, where: DecisionFilter | None) -> LatencySummary:
    columns = (DecisionRow.first_token_ms, DecisionRow.total_ms, DecisionRow.added_ms)
    requests = 0
    # Sorting here takes a second for a million entries. In SQLite it takes much longer.
    measured = [array("d") for _ in columns]
    for row in session.execute(narrow(select(*columns), where)):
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
