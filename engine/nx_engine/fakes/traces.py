"""A working stand-in for the ``traces`` module.

ALL DATA IN THIS FILE IS MADE UP. The company, its people and its claims do not exist.

``FakeTraces()`` has a few sample traces of the sample agent for claims. ``FakeTraces(())``
is empty, and ``make_trace`` gives a trace of your own. ``take`` stores what it gets, and
``deliveries`` keeps it, so that a test of the gateway can look at it.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from nx_engine.contracts.traces import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    AgentTrace,
    AnswerState,
    CapturedRequest,
    CaptureRule,
    ConsentBasis,
    ConsentSign,
    Delivery,
    InvalidTraceFilterError,
    LeftOut,
    Origin,
    Part,
    PartKind,
    TraceCounts,
    TraceFilter,
    TraceMessage,
    TraceNotFoundError,
    TracePage,
    Withdrawal,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.router import CLAIMS_AGENT_ID

#: Fixed, so that every test sees the same times.
SAMPLE_START = datetime(2026, 11, 2, 9, tzinfo=UTC)
SAMPLE_KEEP = timedelta(days=30)

_LOOKS_PERSONAL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\b\d[\d -]{6,}\d\b")


def message(role: str, *texts: str) -> TraceMessage:
    parts = tuple(Part(kind=PartKind.TEXT, text=text) for text in texts)
    return TraceMessage(role=role, parts=parts)


def make_trace(
    trace_id: str,
    question: str = "SAMPLE: Which papers does a storm claim need?",
    answer: str | TraceMessage | None = "SAMPLE: The claim form and photos of the damage.",
    **changes: Any,
) -> AgentTrace:
    """A complete trace of the sample agent. ``changes`` are fields of ``AgentTrace``."""
    at = changes.get("at", SAMPLE_START)
    trace = AgentTrace(
        id=trace_id,
        project_id=CLAIMS_PROJECT_ID,
        agent_id=CLAIMS_AGENT_ID,
        conversation_id=f"conversation-{trace_id}",
        at=at,
        origin=Origin.GATEWAY,
        messages=(message("user", question),),
        answer=message("assistant", answer) if isinstance(answer, str) else answer,
        state=AnswerState.COMPLETE if answer is not None else AnswerState.FAILED,
        consent=ConsentBasis.REQUEST,
        local_only=True,
        keep_until=at + SAMPLE_KEEP,
        task="claims",
        line_id=CLAIMS_LINE_ID,
        input_tokens=40,
        output_tokens=20,
        total_ms=900.0,
        redaction_version="sample-rules-1",
    )
    return replace(trace, **changes)


def sample_traces() -> tuple[AgentTrace, ...]:
    first = make_trace("sample-trace-1", conversation_id="sample-conversation-1")
    follow_up = "SAMPLE: And how long does it take?"
    assert first.answer is not None
    return (
        first,
        make_trace(
            "sample-trace-2",
            follow_up,
            "SAMPLE: Ten working days after the last paper has arrived.",
            conversation_id="sample-conversation-1",
            at=SAMPLE_START + timedelta(minutes=1),
            messages=(*first.messages, first.answer, message("user", follow_up)),
        ),
        make_trace(
            "sample-trace-3",
            "SAMPLE: Please write to [EMAIL] that the claim is closed.",
            "SAMPLE: The mail to [EMAIL] is ready. It says that",
            at=SAMPLE_START + timedelta(hours=1),
            state=AnswerState.CUT_OFF,
            redactions={"email": 2},
        ),
        make_trace(
            "sample-trace-4",
            "SAMPLE: What is the state of this claim?",
            at=SAMPLE_START + timedelta(hours=2),
            answer=TraceMessage(
                role="assistant",
                parts=(
                    Part(
                        kind=PartKind.TOOL_CALL,
                        name="look_up_claim",
                        text='{"claim": "SAMPLE-17"}',
                        call_id="call-1",
                    ),
                ),
            ),
        ),
        make_trace(
            "sample-trace-5",
            "SAMPLE: Is hail damage to a car covered?",
            None,
            at=SAMPLE_START + timedelta(days=1),
            error_code="router.no_model",
        ),
    )


class FakeTraces:
    def __init__(
        self,
        traces: Iterable[AgentTrace] | None = None,
        *,
        rules: Iterable[CaptureRule] | None = None,
        left_out: Mapping[LeftOut, int] | None = None,
    ) -> None:
        chosen = sample_traces() if traces is None else traces
        self._traces = {trace.id: trace for trace in chosen}
        given = (CaptureRule(agent_id=CLAIMS_AGENT_ID, needs_yes=True),) if rules is None else rules
        self.rules = {rule.agent_id: rule for rule in given}
        self.left_out = Counter({LeftOut.NO_CONSENT: 3} if left_out is None else left_out)
        self.deliveries: list[Delivery] = []

    def capture_rules(self) -> Mapping[str, CaptureRule]:
        return dict(self.rules)

    def take(self, delivery: Delivery) -> None:
        self.deliveries.append(delivery)
        for refused in delivery.not_given:
            self.left_out[refused.reason] += refused.count
        for withdrawal in delivery.withdrawals:
            self._forget(withdrawal)
        for request in delivery.requests:
            rule = self.rules.get(request.agent_id)
            if (
                rule is None
                or request.consent in {ConsentSign.NO, ConsentSign.WITHDRAWN}
                or (rule.needs_yes and request.consent is None)
            ):
                self.left_out[LeftOut.NO_CONSENT] += 1
            else:
                self._traces.setdefault(request.id, _trace_of(request))

    def why_none(self, project_id: str) -> str | None:
        return None if self.rules else "No agent of this project is captured."

    def list_traces(
        self,
        where: TraceFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> TracePage:
        found = self._found(where or TraceFilter())
        ids = [trace.id for trace in found]
        if not 1 <= limit <= MAX_LIMIT or (cursor is not None and cursor not in ids):
            raise InvalidTraceFilterError("This page of the list cannot be shown.")
        start = ids.index(cursor) + 1 if cursor is not None else 0
        items = found[start : start + limit]
        has_more = start + limit < len(found)
        return TracePage(items=items, next_cursor=items[-1].id if has_more else None)

    def get_trace(self, trace_id: str) -> AgentTrace:
        if (trace := self._traces.get(trace_id)) is None:
            raise TraceNotFoundError("This trace is not here any more.")
        return trace

    def counts(self, where: TraceFilter | None = None) -> TraceCounts:
        return TraceCounts(
            stored=len(self._found(where or TraceFilter())), left_out=dict(self.left_out)
        )

    def _found(self, where: TraceFilter) -> Sequence[AgentTrace]:
        found = [trace for trace in self._traces.values() if _fits(trace, where)]
        return sorted(found, key=lambda trace: (trace.at, trace.id), reverse=True)

    def _forget(self, withdrawal: Withdrawal) -> None:
        # The stand-in knows no people, so only the conversation counts.
        for trace in list(self._traces.values()):
            if (trace.agent_id, trace.conversation_id) == (
                withdrawal.agent_id,
                withdrawal.conversation_digest,
            ):
                del self._traces[trace.id]


def _fits(trace: AgentTrace, where: TraceFilter) -> bool:
    same = ("project_id", "agent_id", "line_id", "version_id", "task")
    return (
        all(getattr(where, name) in (None, getattr(trace, name)) for name in same)
        and (where.since is None or trace.at >= where.since)
        and (where.until is None or trace.at < where.until)
        and (not where.states or trace.state in where.states)
        and (not where.origins or trace.origin in where.origins)
    )


def _trace_of(request: CapturedRequest) -> AgentTrace:
    """Knows texts only. The real module also keeps tools, and removes much more."""
    messages = [
        message(str(said.get("role", "user")), _clean(said.get("content")))
        for said in request.request.get("messages", ())
    ]
    answer = _clean(request.answer.get("content")) if request.answer is not None else None
    state = AnswerState.COMPLETE if request.is_whole else AnswerState.CUT_OFF
    return make_trace(
        request.id,
        answer=answer,
        messages=tuple(messages),
        project_id=request.project_id,
        agent_id=request.agent_id,
        conversation_id=request.conversation_digest or request.id,
        at=request.at,
        keep_until=request.at + SAMPLE_KEEP,
        state=state if answer is not None else AnswerState.FAILED,
        task=request.task,
        line_id=request.line_id,
        version_id=request.version_id,
        model=request.model,
    )


def _clean(content: object) -> str:
    return _LOOKS_PERSONAL.sub("[REMOVED]", content if isinstance(content, str) else "")
