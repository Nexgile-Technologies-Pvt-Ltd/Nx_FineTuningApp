"""Routes of the decision log. The app adds `/api/v1/router` in front of each path."""

from __future__ import annotations

import csv
import functools
import io
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import Field

from nx_engine.contracts.pricing import Money as ExactMoney
from nx_engine.contracts.router import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    DecisionEntry,
    DecisionFilter,
    FirstAnswer,
    HardCaseOutcome,
    ModelKind,
    Result,
)
from nx_engine.core.types import ContractModel, Money, UtcDatetime
from nx_engine.modules.router.decision_log import ROUTER_MODEL
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import (
    CandidateView,
    Service,
    candidate_view,
    logs,
    money_view,
)

router = APIRouter()

type Outcome = Literal[
    "answered", "answered_by_fallback", "refused", "failed", "interrupted", "cancelled"
]
type Text = Annotated[str, Field(max_length=200)]


class LogQuery(ContractModel):
    since: UtcDatetime | None = Field(default=None, description="Included.")
    until: UtcDatetime | None = Field(default=None, description="Not included.")
    project_id: Text | None = None
    agent_id: Text | None = None
    task: Text | None = None
    target_id: Text | None = None
    policy_version_id: Text | None = None
    result: list[Outcome] = Field(default=[], description="Empty means every result.")
    unknown_task: bool = Field(
        default=False, description="Only requests with a task that the policy does not know."
    )
    user_digest: Text | None = None
    conversation_digest: Text | None = None
    include_tests: bool = False

    def where(self) -> DecisionFilter:
        return DecisionFilter(
            since=self.since,
            until=self.until,
            project_id=self.project_id,
            agent_id=self.agent_id,
            task=self.task,
            target_id=self.target_id,
            policy_version_id=self.policy_version_id,
            results=frozenset(Result(r) for r in self.result),
            unknown_task=self.unknown_task,
            user_digest=self.user_digest,
            conversation_digest=self.conversation_digest,
            include_tests=self.include_tests,
        )


class LogPageQuery(LogQuery):
    cursor: Text | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT


class LogExportQuery(LogQuery):
    format: Literal["csv", "jsonl"] = "csv"


class LogEntryView(ContractModel):
    id: str
    at: UtcDatetime
    project_id: str
    agent_id: str
    agent_name: str
    task: str | None
    unknown_task: bool
    target_id: str | None
    target_name: str | None = Field(description="The name at the time of the request.")
    kind: ModelKind | None
    result: Outcome
    error_code: str | None
    reason: str
    policy_number: int
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None
    usage_estimated: bool = Field(description="The model did not count its tokens itself.")
    cost: Money | None = Field(description="None when it is not known. Never zero then.")
    first_token_ms: float | None
    total_ms: float | None
    added_ms: float | None
    streamed: bool
    is_test: bool


class LogConversation(ContractModel):
    known_by: str = Field(description="`name`: by its ID. `text`: by its messages.")
    state: str = Field(description="`new`, `kept`, `changed`, or empty without an answer.")
    from_target_id: str | None
    from_target_name: str | None
    reason_code: str
    reason: str


class LogFirstAnswer(ContractModel):
    target_id: str
    target_name: str
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None
    total_ms: float | None
    cost: Money | None = Field(description="It comes on top of the cost of the entry.")


class LogHardCase(ContractModel):
    rule_id: str
    to_target_id: str
    to_target_name: str
    outcome: HardCaseOutcome
    signal: str | None = Field(description="`low_confidence`, `failed_check` or `unfamiliar`.")
    what: str | None
    value: float | None
    limit: float | None
    reason_code: str
    reason: str
    first: LogFirstAnswer | None = Field(description="The answer that nobody got.")


class LogChance(ContractModel):
    target_id: str
    target_name: str
    percent: float


class LogRouterModel(ContractModel):
    """What a router model said about the question."""

    id: str
    target_name: str = Field(description="The model that it found the best one for its price.")
    confidence: float = Field(description="From 0 to 1: how sure it was against the rule.")
    is_familiar: bool = Field(description="False: the question is unlike the test cases.")
    decided: bool = Field(description="False: the rule decided.")
    chances: list[LogChance] = Field(description="How likely a good answer of each model is.")


class LogEntryDetails(ContractModel):
    entry: LogEntryView
    candidates: list[CandidateView]
    policy_version_id: str
    rule_names: list[str]
    limit_names: list[str]
    price_id: str | None
    details: dict[str, str | int | bool | None] = Field(
        description="What the decision looked at. Only values that the policy knows."
    )
    unknown_details: list[str] = Field(
        description="Where the agent said something that the policy does not know."
    )
    user_digest: str | None
    conversation_digest: str | None
    conversation: LogConversation | None
    hard_case: LogHardCase | None
    confidence: float | None = Field(description="The mean probability of the tokens.")
    router_model: LogRouterModel | None = None


class LogPage(ContractModel):
    items: list[LogEntryView]
    next_cursor: str | None


class LogGapView(ContractModel):
    since: UtcDatetime | None
    until: UtcDatetime
    lost: int | None = Field(description="None when nobody knows if an entry is missing.")
    reason: str


class LogStateView(ContractModel):
    days: int | None = Field(description="None keeps every entry for good.")
    oldest_at: UtcDatetime | None
    summarised_until: UtcDatetime | None
    gaps: list[LogGapView]
    waiting_entries: int
    problem: str | None = Field(description="Why the log cannot be stored now.")
    without_cost: int = Field(description="Entries that the ledger of costs does not know yet.")
    ledger_problem: str | None = Field(description="Why the ledger does not take them.")


class LogTimeChange(ContractModel):
    days: int | None = Field(description="None keeps every entry for good.")


class LogSearch(ContractModel):
    text: Annotated[str, Field(min_length=1, max_length=1000)]


class LogDigests(ContractModel):
    user_digest: str
    conversation_digest: str


@router.get("/log")
def list_log(query: Annotated[LogPageQuery, Query()], service: Service) -> LogPage:
    """List the decisions, the newest first."""
    page = service.list_decisions(query.where(), cursor=query.cursor, limit=query.limit)
    names = _Names(service)
    return LogPage(
        items=[_entry_view(entry, names) for entry in page.items], next_cursor=page.next_cursor
    )


@router.get("/log/entries/{entry_id}")
def get_log_entry(entry_id: str, service: Service) -> LogEntryDetails:
    """Return one decision with every model that was looked at. The ID stands in the header
    `x-nx-request-id` of each answer."""
    entry = service.get_decision(entry_id)
    decision, names = entry.decision, _Names(service)
    rules, limits = service.routing.names_in(
        decision.policy_version_id, decision.rule_ids, decision.limit_ids
    )
    return LogEntryDetails(
        entry=_entry_view(entry, names),
        candidates=[candidate_view(c) for c in decision.candidates],
        policy_version_id=decision.policy_version_id,
        rule_names=rules,
        limit_names=limits,
        price_id=entry.price_id,
        details={name: v for name, v in entry.details.items() if name != ROUTER_MODEL},
        unknown_details=list(decision.unknown_details),
        user_digest=entry.user_digest,
        conversation_digest=entry.conversation_digest,
        conversation=_conversation_view(entry, names),
        hard_case=_hard_case_view(entry, names),
        confidence=entry.confidence,
        router_model=_router_model_view(entry, names),
    )


@router.get("/log/export")
def export_log(query: Annotated[LogExportQuery, Query()], service: Service) -> StreamingResponse:
    """Return all entries that fit as one file, the oldest first."""
    entries, names = service.log.everything(query.where()), _Names(service)
    if query.format == "jsonl":
        return StreamingResponse(_as_jsonl(entries, names), media_type="application/x-ndjson")
    return StreamingResponse(_as_csv(entries, names), media_type="text/csv; charset=utf-8")


@router.get("/log/state")
def get_log_state(service: Service) -> LogStateView:
    """Return how long entries stay, and where entries are missing."""
    state, status = service.history.state(), service.status()
    return LogStateView(
        days=state.days,
        oldest_at=state.oldest_at,
        summarised_until=state.summarised_until,
        gaps=[
            LogGapView(since=g.since, until=g.until, lost=g.lost, reason=g.reason)
            for g in state.gaps
        ],
        waiting_entries=status.waiting_entries,
        problem=status.log_problem,
        without_cost=service.ledger.waiting(),
        ledger_problem=service.ledger_problem,
    )


@router.put("/log/time", openapi_extra=logs("router.log_time_changed"))
def change_log_time(body: LogTimeChange, service: Service) -> LogStateView:
    """Change how long single entries stay. Older ones become sums for each hour."""
    service.history.change_days(body.days)
    return get_log_state(service)


@router.post("/log/digests", openapi_extra={"x-audit": "It only calculates."})
def get_digests(body: LogSearch, service: Service) -> LogDigests:
    """Say how the log writes an ID of a person or a conversation, to look for it."""
    return LogDigests(
        user_digest=service.digest_of_user(body.text),
        conversation_digest=service.digest_of_conversation(body.text),
    )


class _Names:
    """What agents and models are called."""

    def __init__(self, service: RouterService) -> None:
        self._agents = {id: row.name for id, row in service.agents.with_archived().items()}
        self._now = functools.cache(service.targets.display_name)

    def agent(self, agent_id: str) -> str:
        return self._agents.get(agent_id, agent_id)

    def model(self, entry: DecisionEntry, target_id: str) -> str:
        """The name at that time. A model that was not in the list of this decision, such as
        the stronger one of a rule, has the name of today."""
        names = {c.target_id: c.target_name for c in entry.decision.candidates}
        return names.get(target_id) or self._now(target_id)


def _entry_view(entry: DecisionEntry, names: _Names) -> LogEntryView:
    decision = entry.decision
    chosen = next((c for c in decision.candidates if c.target_id == decision.target_id), None)
    return LogEntryView(
        id=entry.id,
        at=entry.at,
        project_id=entry.project_id,
        agent_id=decision.agent_id,
        agent_name=names.agent(decision.agent_id),
        task=decision.task,
        unknown_task=decision.unknown_task,
        target_id=decision.target_id,
        target_name=chosen.target_name if chosen is not None else None,
        kind=entry.kind,
        result=entry.result.value,
        error_code=entry.error_code,
        reason=decision.reason,
        policy_number=decision.policy_number,
        input_tokens=entry.input_tokens,
        cached_input_tokens=entry.cached_input_tokens,
        output_tokens=entry.output_tokens,
        usage_estimated=entry.usage_estimated,
        cost=money_view(entry.cost),
        first_token_ms=entry.first_token_ms,
        total_ms=entry.total_ms,
        added_ms=entry.added_ms,
        streamed=entry.streamed,
        is_test=entry.is_test,
    )


def _conversation_view(entry: DecisionEntry, names: _Names) -> LogConversation | None:
    if (step := entry.conversation) is None:
        return None
    before = step.from_target_id
    return LogConversation(
        **asdict(step), from_target_name=names.model(entry, before) if before else None
    )


def _hard_case_view(entry: DecisionEntry, names: _Names) -> LogHardCase | None:
    if (hard := entry.hard_case) is None:
        return None
    values, first = asdict(hard), hard.first
    del values["first"]
    return LogHardCase(
        **values,
        to_target_name=names.model(entry, hard.to_target_id),
        first=_first_view(entry, first, names) if first is not None else None,
    )


def _router_model_view(entry: DecisionEntry, names: _Names) -> LogRouterModel | None:
    if (kept := entry.details.get(ROUTER_MODEL)) is None:
        return None
    said = json.loads(str(kept))
    return LogRouterModel(
        id=said["learned_id"],
        target_name=names.model(entry, said["target_id"]),
        confidence=said["confidence"],
        is_familiar=said["is_familiar"],
        decided=said["decided"],
        chances=[
            LogChance(target_id=name, target_name=names.model(entry, name), percent=100 * chance)
            for name, chance in said["chances"].items()
        ],
    )


def _first_view(entry: DecisionEntry, first: FirstAnswer, names: _Names) -> LogFirstAnswer:
    return LogFirstAnswer(
        target_id=first.target_id,
        target_name=names.model(entry, first.target_id),
        input_tokens=first.input_tokens,
        cached_input_tokens=first.cached_input_tokens,
        output_tokens=first.output_tokens,
        total_ms=first.total_ms,
        cost=money_view(first.cost),
    )


# Files

_COLUMNS = (
    "at",
    "id",
    "agent_name",
    "task",
    "policy_number",
    "target_name",
    "kind",
    "result",
    "error_code",
    "reason",
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "usage_estimated",
    "first_token_ms",
    "total_ms",
    "added_ms",
    "streamed",
    "is_test",
)
#: Of the answer that nobody got. Without its cost, the sum of a file would be too small.
_FIRST = ("target_name", "input_tokens", "cached_input_tokens", "output_tokens")


def _as_jsonl(entries: Iterable[DecisionEntry], names: _Names) -> Iterator[str]:
    for entry in entries:
        row = _entry_view(entry, names).model_dump(mode="json")
        row["cost"] = _exact_cost(entry.cost)
        row["policy_version_id"] = entry.decision.policy_version_id
        row["price_id"] = entry.price_id
        row["details"] = {n: value for n, value in entry.details.items() if n != ROUTER_MODEL}
        for name, part in (
            ("conversation", _conversation_view(entry, names)),
            ("hard_case", _hard_case_view(entry, names)),
            (ROUTER_MODEL, _router_model_view(entry, names)),
        ):
            row[name] = part.model_dump(mode="json") if part is not None else None
        if (first := _first_of(entry)) is not None:
            row["hard_case"]["first"]["cost"] = _exact_cost(first.cost)
        row["confidence"] = entry.confidence
        row["candidates"] = [
            candidate_view(c).model_dump(mode="json") for c in entry.decision.candidates
        ]
        yield json.dumps(row, ensure_ascii=False) + "\n"


def _as_csv(entries: Iterable[DecisionEntry], names: _Names) -> Iterator[str]:
    columns = [*_COLUMNS, "cost", "currency", "price_id", "hard_case", "signal"]
    yield _csv_line([*columns, *(f"first_{name}" for name in (*_FIRST, "cost", "currency"))])
    for entry in entries:
        row = _entry_view(entry, names).model_dump(mode="json")
        hard, first = entry.hard_case, _first_of(entry)
        values = [row[name] for name in _COLUMNS]
        values += [*_amount(entry.cost), entry.price_id]
        values += [hard.outcome.value, hard.signal] if hard is not None else [None, None]
        if first is not None:
            view = _first_view(entry, first, names).model_dump(mode="json")
            values += [*(view[name] for name in _FIRST), *_amount(first.cost)]
        yield _csv_line(values + [None] * (len(columns) + len(_FIRST) + 2 - len(values)))


def _first_of(entry: DecisionEntry) -> FirstAnswer | None:
    return entry.hard_case.first if entry.hard_case is not None else None


def _amount(cost: ExactMoney | None) -> tuple[str | None, str | None]:
    exact = _exact_cost(cost)
    return (exact["amount"], exact["currency"]) if exact is not None else (None, None)


def _exact_cost(cost: ExactMoney | None) -> dict[str, str] | None:
    """A file must not round, so that its sum is the sum on the screen."""
    if cost is None:
        return None
    whole, rest = divmod(cost.total_picos, 10**12)
    amount = f"{whole}.{rest:012d}".rstrip("0").rstrip(".")
    return {"amount": amount, "currency": cost.currency}


def _csv_line(values: Sequence[object]) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(["" if v is None else _harmless(v) for v in values])
    return out.getvalue()


def _harmless(value: object) -> object:
    """A spreadsheet runs a cell that starts with one of these as a formula. People choose
    the names of agents and models. The quote makes it plain text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value
