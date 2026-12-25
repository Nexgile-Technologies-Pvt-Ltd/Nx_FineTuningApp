"""The decision log: one entry for each request, with the reason for the chosen model."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Candidate,
    ConversationStep,
    Decision,
    DecisionEntry,
    DecisionFilter,
    DecisionPage,
    Evidence,
    FirstAnswer,
    HardCase,
    HardCaseOutcome,
    LatencySummary,
    ModelKind,
    Result,
    RouterError,
    RouterNotFoundError,
    UsageGroup,
    UsageRow,
    Verdict,
)
from nx_engine.contracts.security import THE_APP, AuditCategory, AuditResult
from nx_engine.modules.router import log_queries
from nx_engine.modules.router.log_queries import KeyUse, narrow
from nx_engine.modules.router.models import (
    GATEWAY_ROW,
    AgentRow,
    DecisionRow,
    ExplanationRow,
    GatewayRow,
    KeyRow,
    LogGapRow,
)
from nx_engine.modules.router.parts import Parts

#: What a model on this computer costs is zero, and the ledger of `cost` writes this zero
#: in US dollars. The same amount has to look the same on both screens.
FREE_CURRENCY = "USD"


class CursorError(RouterError):
    code = "router.bad_cursor"
    next_step = "Load the list again from the start."


class Count(Protocol):
    """Counts new entries for somebody else, in the transaction that stores them."""

    def __call__(self, session: Session, entries: Sequence[Mapping[str, Any]]) -> None: ...


class DecisionLog:
    def __init__(self, parts: Parts, count: Count) -> None:
        self._parts = parts
        self._count = count

    # From the gateway

    def position(self) -> tuple[str | None, int]:
        with self._parts.read_session() as session:
            row = session.get(GatewayRow, GATEWAY_ROW)
            return (row.log_instance, row.log_number) if row is not None else (None, 0)

    def store(self, instance: str, items: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """Store the entries and how far we are, in one step. An entry that comes twice
        counts once. Their costs come from the ledger later. Returns the new ones."""
        entries = [item for item in items if "gap" not in item and "notice" not in item]
        prepared = {e["id"]: _explain(e) for e in entries}
        new: list[Mapping[str, Any]] = []
        with self._parts.session() as session:
            known = set(
                session.scalars(
                    select(DecisionRow.id).where(DecisionRow.id.in_([e["id"] for e in entries]))
                )
            )
            last = session.scalar(select(func.max(DecisionRow.position))) or 0
            texts = {digest: text for digest, text, _ in prepared.values()}
            if texts:
                session.execute(
                    insert(ExplanationRow)
                    .values([{"digest": d, "content": t} for d, t in texts.items()])
                    .on_conflict_do_nothing()
                )
            gateway = session.get_one(GatewayRow, GATEWAY_ROW)
            stored = before = gateway.log_number if gateway.log_instance == instance else 0
            rows, gaps = [], []
            for item in items:
                if (missing := item["number"] - before - 1) > 0:
                    gaps.append(_numbers_missing(instance, before, missing, last, item))
                    gateway.lost_entries += missing
                before = item["number"]
                if "gap" in item:
                    gaps.append(_as_gap(item, last))
                elif "notice" in item:
                    if item["number"] > stored:
                        self._note(session, item["notice"])
                elif item["id"] not in known:
                    known.add(item["id"])
                    last += 1
                    digest, _, costs = prepared[item["id"]]
                    rows.append(_row(item, last, digest, costs))
                    new.append(item)
            if rows:
                session.execute(insert(DecisionRow), rows)
                _note_last_use(session, rows)
            if gaps:
                session.execute(insert(LogGapRow).on_conflict_do_nothing(), gaps)
            gateway.log_instance, gateway.log_number = instance, before
            self._count(session, new)
        return new

    def _note(self, session: Session, notice: Mapping[str, Any]) -> None:
        """Somebody tried many keys. The activity log shows it, and never any key."""
        agent = session.get(AgentRow, notice["agent_id"]) if notice["agent_id"] else None
        self._parts.security.audit.record(
            notice["code"],
            "gateway",
            "gateway",
            {
                "address": notice["address"],
                "tries": notice["tries"],
                "since": notice["from"],
                "until": notice["to"],
                "agent_id": agent.id if agent is not None else None,
                "agent_name": agent.name if agent is not None else None,
            },
            category=AuditCategory.SECURITY,
            result=AuditResult.REFUSED,
            project_id=agent.project_id if agent is not None else None,
            actor=THE_APP,
            session=session,
        )

    # Reading

    def page(
        self, where: DecisionFilter | None, *, cursor: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> DecisionPage:
        limit = max(1, min(limit, MAX_LIMIT))
        query = narrow(select(DecisionRow), where).order_by(DecisionRow.position.desc())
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
        with self._parts.read_session() as session:
            return log_queries.usage(session, where, by)

    def use_of_keys(self, key_ids: Sequence[str], since: datetime) -> list[KeyUse]:
        with self._parts.read_session() as session:
            return log_queries.use_of_keys(session, key_ids, since)

    def latency(self, where: DecisionFilter | None) -> LatencySummary:
        with self._parts.read_session() as session:
            return log_queries.latency(session, where)

    def everything(self, where: DecisionFilter | None) -> Iterator[DecisionEntry]:
        """All entries that fit, the oldest first. For a file."""
        after = 0
        while True:
            query = narrow(select(DecisionRow), where).where(DecisionRow.position > after)
            with self._parts.read_session() as session:
                rows = session.scalars(query.order_by(DecisionRow.position).limit(1_000)).all()
                entries = _entries(session, rows)
            if not rows:
                return
            yield from entries
            after = rows[-1].position


def _note_last_use(session: Session, rows: Iterable[Mapping[str, Any]]) -> None:
    """The key keeps it, so it is still known when the entries are gone."""
    last: dict[str, datetime] = {}
    for row in rows:
        if row["key_id"] is not None:
            last[row["key_id"]] = max(row["at"], last.get(row["key_id"], row["at"]))
    for key_id, at in last.items():
        key = session.get(KeyRow, key_id)
        if key is not None and (key.last_used_at is None or key.last_used_at < at):
            key.last_used_at = at


def _numbers_missing(
    instance: str, before: int, missing: int, position: int, item: Mapping[str, Any]
) -> dict[str, Any]:
    """The gateway had no room for some entries while the engine was away."""
    at = item["at"] if "at" in item else (item.get("gap") or item["notice"])["to"]
    return {
        "id": f"{instance}:{before}",
        "position": position,
        "since": None,
        "until": datetime.fromisoformat(at),
        "lost": missing,
        "reason": "router.log_full",
    }


def _as_gap(item: Mapping[str, Any], position: int) -> dict[str, Any]:
    gap = item["gap"]
    since = gap["from"]
    return {
        "id": item["id"],
        "position": position,
        "since": datetime.fromisoformat(since) if since is not None else None,
        "until": datetime.fromisoformat(gap["to"]),
        "lost": None,
        "reason": gap["reason"],
    }


def _explain(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    """The part that many requests share, its digest, and the costs of this request."""
    decision = dict(entry["decision"] or {})
    candidates = [dict(c) for c in decision.get("candidates", ())]
    costs = [candidate.pop("cost_picos", None) for candidate in candidates]
    decision["candidates"] = candidates
    text = json.dumps(decision, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest(), text, json.dumps(costs)


def _row(entry: Mapping[str, Any], position: int, explanation: str, costs: str) -> dict[str, Any]:
    decision = entry["decision"] or {}
    return {
        "position": position,
        "id": entry["id"],
        "at": datetime.fromisoformat(entry["at"]),
        "operation": entry["operation"],
        "project_id": entry["project_id"],
        "agent_id": entry["agent_id"],
        "key_id": entry["key_id"],
        "task": entry["task"],
        "unknown_task": bool(decision.get("unknown_task")),
        "policy_version_id": entry["policy_version_id"] or "",
        "policy_number": entry["policy_number"] or 0,
        "explanation": explanation,
        "costs": costs,
        "target_id": entry["target_id"],
        "line_id": entry["line_id"],
        "version_id": entry["version_id"],
        "kind": entry["kind"],
        "result": entry["result"],
        "status": entry["status"],
        "error_code": entry["error_code"],
        "input_tokens": entry["input_tokens"],
        "cached_input_tokens": entry["cached_input_tokens"],
        "output_tokens": entry["output_tokens"],
        "usage_estimated": bool(entry.get("usage_estimated")),
        "first_token_ms": entry["first_token_ms"],
        "total_ms": entry["total_ms"],
        "added_ms": entry["added_ms"],
        "streamed": entry["streamed"],
        "is_test": entry["is_test"],
        "rollout_id": entry.get("rollout_id"),
        "details": json.dumps(entry["details"]),
        "user_digest": entry["user_digest"],
        "conversation_digest": entry["conversation_digest"],
    }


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
    details = json.loads(row.details)
    conversation, hard = details.pop("conversation", None), details.pop("hard_case", None)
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
            limit_ids=tuple(explanation.get("limit_ids", ())),
            unknown_task=row.unknown_task,
            unknown_details=tuple(explanation.get("unknown_details", ())),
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
        usage_estimated=row.usage_estimated,
        cost=cost,
        price_id=row.price_id,
        first_token_ms=row.first_token_ms,
        total_ms=row.total_ms,
        added_ms=row.added_ms,
        streamed=row.streamed,
        is_test=row.is_test,
        rollout_id=row.rollout_id,
        conversation=_conversation(conversation) if conversation else None,
        hard_case=_hard_case(hard) if hard else None,
        confidence=details.pop("confidence", None),
        details=details,
        user_digest=row.user_digest,
        conversation_digest=row.conversation_digest,
    )


def _conversation(known: Mapping[str, Any]) -> ConversationStep:
    return ConversationStep(
        known_by=known["by"],
        state=known.get("state", ""),
        from_target_id=known.get("from_target_id"),
        reason_code=known.get("reason_code", ""),
        reason=known.get("reason", ""),
    )


def _hard_case(known: Mapping[str, Any]) -> HardCase:
    first = known.get("first")
    names = ("signal", "what", "value", "limit")
    return HardCase(
        rule_id=known["rule_id"],
        to_target_id=known["to_target_id"],
        outcome=HardCaseOutcome(known["outcome"]),
        **{name: known.get(name) for name in names},
        reason_code=known.get("reason_code", ""),
        reason=known.get("reason", ""),
        first=_first_answer(first) if first else None,
    )


def _first_answer(first: Mapping[str, Any]) -> FirstAnswer:
    return FirstAnswer(
        target_id=first["target_id"],
        version_id=first["version_id"],
        input_tokens=first["input_tokens"],
        cached_input_tokens=first["cached_input_tokens"],
        output_tokens=first["output_tokens"],
        total_ms=first["total_ms"],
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
