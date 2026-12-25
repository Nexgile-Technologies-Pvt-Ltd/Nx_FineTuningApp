"""The decision log: one entry for each request, with the reason for the chosen model."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import Select, case, func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Candidate,
    Decision,
    DecisionEntry,
    DecisionFilter,
    DecisionPage,
    Evidence,
    LatencySummary,
    ModelKind,
    Result,
    RouterError,
    RouterNotFoundError,
    UsageGroup,
    UsageRow,
    Verdict,
)
from nx_engine.modules.router.models import DecisionRow, ExplanationRow, GatewayRow
from nx_engine.modules.router.parts import Parts

GATEWAY_ROW = 1

#: What a model on this computer costs is zero, and the ledger of `cost` writes this zero
#: in US dollars. The same amount has to look the same on both screens.
FREE_CURRENCY = "USD"

_GROUPS = {
    UsageGroup.PROJECT: DecisionRow.project_id,
    UsageGroup.AGENT: DecisionRow.agent_id,
    UsageGroup.TASK: DecisionRow.task,
    UsageGroup.LINE: DecisionRow.line_id,
    UsageGroup.VERSION: DecisionRow.version_id,
    UsageGroup.TARGET: DecisionRow.target_id,
    UsageGroup.KIND: DecisionRow.kind,
}


class CursorError(RouterError):
    code = "router.bad_cursor"
    next_step = "Load the list again from the start."


class Priced(Protocol):
    """Gives the cost of one entry, and the price that it used."""

    def __call__(self, entry: Mapping[str, Any]) -> tuple[Money, str | None] | None: ...


class DecisionLog:
    def __init__(self, parts: Parts, cost_of: Priced) -> None:
        self._parts = parts
        self._cost_of = cost_of

    # From the gateway

    def position(self) -> tuple[str | None, int]:
        with self._parts.read_session() as session:
            row = session.get(GatewayRow, GATEWAY_ROW)
            return (row.log_instance, row.log_number) if row is not None else (None, 0)

    def store(self, instance: str, entries: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """Store the entries and how far we are, in one step. An entry that comes twice
        counts once. Returns the new ones."""
        prepared = [(entry, *_explain(entry), self._cost_of(entry)) for entry in entries]
        new: list[Mapping[str, Any]] = []
        with self._parts.session() as session:
            known = set(
                session.scalars(
                    select(DecisionRow.id).where(DecisionRow.id.in_([e["id"] for e in entries]))
                )
            )
            last = session.scalar(select(func.max(DecisionRow.position))) or 0
            texts = {digest: text for _, digest, text, _, _ in prepared}
            session.execute(
                insert(ExplanationRow)
                .values([{"digest": d, "content": t} for d, t in texts.items()])
                .on_conflict_do_nothing()
            )
            for entry, digest, _, costs, cost in prepared:
                if entry["id"] in known:
                    continue
                last += 1
                session.add(_row(entry, last, digest, costs, cost))
                new.append(entry)
            gateway = session.get_one(GatewayRow, GATEWAY_ROW)
            gateway.log_instance, gateway.log_number = instance, entries[-1]["number"]
        return new

    # Reading

    def page(
        self, where: DecisionFilter | None, *, cursor: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> DecisionPage:
        limit = max(1, min(limit, MAX_LIMIT))
        query = _where(select(DecisionRow), where).order_by(DecisionRow.position.desc())
        if cursor is not None:
            if not cursor.isdecimal():
                raise CursorError("The position in this list is not valid.")
            query = query.where(DecisionRow.position < int(cursor))
        with self._parts.read_session() as session:
            rows = session.scalars(query.limit(limit + 1)).all()
            more = len(rows) > limit
            items = _entries(session, rows[:limit])
        return DecisionPage(
            items=tuple(items), next_cursor=str(rows[limit - 1].position) if more else None
        )

    def get(self, entry_id: str) -> DecisionEntry:
        with self._parts.read_session() as session:
            row = session.scalar(select(DecisionRow).where(DecisionRow.id == entry_id))
            if row is None:
                raise RouterNotFoundError(f"There is no log entry with the ID {entry_id}.")
            return _entries(session, [row])[0]

    def usage(self, where: DecisionFilter | None, by: Sequence[UsageGroup] = ()) -> list[UsageRow]:
        groups = [_GROUPS[group] for group in by]
        failed = DecisionRow.result.in_([Result.FAILED, Result.INTERRUPTED])
        query = _where(
            select(
                *groups,
                DecisionRow.currency,
                func.count(),
                func.sum(case((failed, 1), else_=0)),
                func.sum(case((DecisionRow.result == Result.CANCELLED, 1), else_=0)),
                func.coalesce(func.sum(DecisionRow.input_tokens), 0),
                func.coalesce(func.sum(DecisionRow.cached_input_tokens), 0),
                func.coalesce(func.sum(DecisionRow.output_tokens), 0),
                func.sum(case((DecisionRow.input_tokens.is_(None), 1), else_=0)),
                func.coalesce(func.sum(DecisionRow.cost_micros), 0),
                func.coalesce(func.sum(DecisionRow.cost_picos), 0),
            ),
            where,
        ).group_by(*groups, DecisionRow.currency)
        with self._parts.read_session() as session:
            found: list[tuple[Any, ...]] = [tuple(row) for row in session.execute(query)]
        rows = []
        for values in found:
            keys, currency = values[: len(by)], values[len(by)]
            sums: list[int] = [int(value or 0) for value in values[len(by) + 1 :]]
            micros, picos = sums.pop(-2), sums.pop(-1)
            cost = None
            if currency is not None:
                cost = Money.from_picos(micros * 1_000_000 + picos, currency)
            rows.append(
                UsageRow(
                    keys=dict(zip(by, keys, strict=True)),
                    cost=cost,
                    requests=sums[0],
                    failed=sums[1],
                    cancelled=sums[2],
                    input_tokens=sums[3],
                    cached_input_tokens=sums[4],
                    output_tokens=sums[5],
                    requests_without_tokens=sums[6],
                )
            )
        return sorted(
            rows,
            key=lambda r: [*(x or "" for x in r.keys.values()), str(r.cost and r.cost.currency)],
        )

    def latency(self, where: DecisionFilter | None) -> LatencySummary:
        columns = (DecisionRow.first_token_ms, DecisionRow.total_ms, DecisionRow.added_ms)
        with self._parts.read_session() as session:
            requests = session.scalar(_where(select(func.count(DecisionRow.position)), where)) or 0
            found: list[float | None] = []
            for column in columns:
                values = _where(select(column), where).where(column.is_not(None))
                count = session.scalar(select(func.count()).select_from(values.subquery())) or 0
                for percent in (50, 95):
                    # The nearest rank, so the answer is always a value that was measured.
                    rank = max(0, -(-count * percent // 100) - 1)
                    found.append(
                        session.scalar(values.order_by(column).offset(rank).limit(1))
                        if count
                        else None
                    )
        return LatencySummary(
            requests=requests,
            first_token_ms_p50=found[0],
            first_token_ms_p95=found[1],
            total_ms_p50=found[2],
            total_ms_p95=found[3],
            added_ms_p50=found[4],
            added_ms_p95=found[5],
        )


def _explain(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    """The part that many requests share, its digest, and the costs of this request."""
    decision = dict(entry["decision"] or {})
    candidates = [dict(c) for c in decision.get("candidates", ())]
    costs = [candidate.pop("cost_picos", None) for candidate in candidates]
    decision["candidates"] = candidates
    text = json.dumps(decision, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest(), text, json.dumps(costs)


def _row(
    entry: Mapping[str, Any],
    position: int,
    explanation: str,
    costs: str,
    cost: tuple[Money, str | None] | None,
) -> DecisionRow:
    decision = entry["decision"] or {}
    amount, price_id = cost if cost is not None else (None, None)
    return DecisionRow(
        position=position,
        id=entry["id"],
        at=datetime.fromisoformat(entry["at"]),
        operation=entry["operation"],
        project_id=entry["project_id"],
        agent_id=entry["agent_id"],
        key_id=entry["key_id"],
        task=entry["task"],
        unknown_task=bool(decision.get("unknown_task")),
        policy_version_id=entry["policy_version_id"] or "",
        policy_number=entry["policy_number"] or 0,
        explanation=explanation,
        costs=costs,
        target_id=entry["target_id"],
        line_id=entry["line_id"],
        version_id=entry["version_id"],
        kind=entry["kind"],
        result=entry["result"],
        status=entry["status"],
        error_code=entry["error_code"],
        input_tokens=entry["input_tokens"],
        cached_input_tokens=entry["cached_input_tokens"],
        output_tokens=entry["output_tokens"],
        cost_micros=amount.micros if amount is not None else None,
        cost_picos=amount.picos if amount is not None else None,
        currency=amount.currency if amount is not None else None,
        price_id=price_id,
        first_token_ms=entry["first_token_ms"],
        total_ms=entry["total_ms"],
        added_ms=entry["added_ms"],
        streamed=entry["streamed"],
        is_test=entry["is_test"],
        rollout_id=entry.get("rollout_id"),
    )


def _where[S: Select[*tuple[Any, ...]]](query: S, where: DecisionFilter | None) -> S:
    w = where or DecisionFilter()
    if not w.include_tests:
        query = query.where(DecisionRow.is_test.is_(False))
    if w.since is not None:
        query = query.where(DecisionRow.at >= w.since)
    if w.until is not None:
        query = query.where(DecisionRow.at < w.until)
    for column, value in (
        (DecisionRow.project_id, w.project_id),
        (DecisionRow.agent_id, w.agent_id),
        (DecisionRow.task, w.task),
        (DecisionRow.line_id, w.line_id),
        (DecisionRow.version_id, w.version_id),
        (DecisionRow.target_id, w.target_id),
    ):
        if value is not None:
            query = query.where(column == value)
    if w.results:
        query = query.where(DecisionRow.result.in_(sorted(w.results)))
    return query


def _entries(session: Session, rows: Iterable[DecisionRow]) -> list[DecisionEntry]:
    rows = list(rows)
    wanted = {row.explanation for row in rows}
    found = session.execute(
        select(ExplanationRow.digest, ExplanationRow.content).where(
            ExplanationRow.digest.in_(wanted)
        )
    )
    explanations = {digest: json.loads(content) for digest, content in found}
    return [_entry(row, explanations.get(row.explanation, {})) for row in rows]


def _entry(row: DecisionRow, explanation: Mapping[str, Any]) -> DecisionEntry:
    cost = None
    if row.cost_micros is not None and row.currency is not None:
        cost = Money(row.cost_micros, row.currency, row.cost_picos or 0)
    costs = json.loads(row.costs)
    candidates = explanation.get("candidates", [])
    return DecisionEntry(
        id=row.id,
        at=row.at,
        decision=Decision(
            policy_version_id=row.policy_version_id,
            policy_number=row.policy_number,
            agent_id=row.agent_id,
            task=row.task,
            rule_ids=tuple(explanation.get("rule_ids", ())),
            candidates=tuple(
                as_candidate(c, row.task, estimate)
                for c, estimate in zip(candidates, costs, strict=True)
            ),
            reason=explanation.get("reason")
            or "The request ended before the router looked for a model.",
            target_id=row.target_id,
        ),
        result=Result(row.result),
        project_id=row.project_id,
        line_id=row.line_id,
        version_id=row.version_id,
        kind=ModelKind(row.kind) if row.kind is not None else None,
        error_code=row.error_code,
        input_tokens=row.input_tokens,
        cached_input_tokens=row.cached_input_tokens,
        output_tokens=row.output_tokens,
        cost=cost,
        price_id=row.price_id,
        first_token_ms=row.first_token_ms,
        total_ms=row.total_ms,
        added_ms=row.added_ms,
        streamed=row.streamed,
        is_test=row.is_test,
        rollout_id=row.rollout_id,
    )


def as_candidate(
    candidate: Mapping[str, Any], task: str | None, cost_picos: int | None
) -> Candidate:
    """From the words of the gateway into those of the contract."""
    proof = candidate["proof"]
    evidence = None
    if proof is not None and task is not None:
        at = proof["decided_at"]
        evidence = Evidence(
            task=task,
            passed=True,
            evaluation_id=proof["evaluation_id"],
            decided_at=datetime.fromisoformat(at) if at is not None else None,
        )
    estimate = None
    if cost_picos is not None:
        estimate = Money.from_picos(cost_picos, candidate["currency"] or FREE_CURRENCY)
    return Candidate(
        target_id=candidate["target_id"],
        target_name=candidate["target_name"],
        kind=ModelKind(candidate["kind"]),
        verdict=Verdict(candidate["verdict"]),
        reason_code=candidate["reason_code"],
        reason=candidate["reason"],
        version_id=candidate["version_id"],
        evidence=evidence,
        estimated_cost=estimate,
        price_id=candidate["price_id"],
    )
