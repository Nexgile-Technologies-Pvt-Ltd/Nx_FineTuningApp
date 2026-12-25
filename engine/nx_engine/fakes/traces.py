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
    CaseSide,
    CaseTakenError,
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
    TraceGrade,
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
        self.uses: dict[str, str] = {}
        """What the conversations were used for, in the words of ``used_by``."""
        self.grades: dict[str, TraceGrade] = {}
        """What graders said, by the ID of the trace."""
        self._sides: dict[str, CaseSide] = {}
        """By what a conversation begins with, so that a copy has the same side."""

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
        found = [self._with_side(trace) for trace in self._found(where or TraceFilter())]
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
        return self._with_side(trace)

    def counts(self, where: TraceFilter | None = None) -> TraceCounts:
        return TraceCounts(
            stored=len(self._found(where or TraceFilter())), left_out=dict(self.left_out)
        )

    def use_for(self, trace_ids: Sequence[str], side: CaseSide, *, used_by: str) -> None:
        traces = [self.get_trace(trace_id) for trace_id in trace_ids]
        if taken := [it.id for it in traces if it.side not in {CaseSide.FREE, side}]:
            raise CaseTakenError(f"{len(taken)} of these cases are for the other side.", taken)
        for trace in traces:
            self._sides[self._beginning(trace)] = side
            self.uses.setdefault(trace.conversation_id, used_by)

    def sides_like(
        self, project_id: str, conversations: Sequence[Sequence[str]]
    ) -> Mapping[int, frozenset[CaseSide]]:
        """Knows the same words only. The real module also finds texts that are nearly the same."""
        found = {
            place: self._sides.get(f"{project_id}/{_words(said[0])}")
            for place, said in enumerate(conversations)
            if said
        }
        return {place: frozenset({side}) for place, side in found.items() if side is not None}

    def note_grade(self, trace_id: str, grade: TraceGrade) -> None:
        if trace_id in self._traces:
            self.grades[trace_id] = grade

    def _with_side(self, trace: AgentTrace) -> AgentTrace:
        return replace(trace, side=self._sides.get(self._beginning(trace), CaseSide.FREE))

    def _beginning(self, trace: AgentTrace) -> str:
        together = [
            it for it in self._traces.values() if it.conversation_id == trace.conversation_id
        ]
        first = min(together, key=lambda it: (it.at, it.id), default=trace)
        said = next((it.text for it in first.messages if it.role == "user"), first.id)
        return f"{trace.project_id}/{_words(said)}"

    def _found(self, where: TraceFilter) -> Sequence[AgentTrace]:
        found = [
            trace
            for trace in self._traces.values()
            if _fits(trace, where)
            and (not where.sides or self._with_side(trace).side in where.sides)
            and (not where.opinions or trace.opinion in where.opinions)
        ]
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
    same = ("project_id", "agent_id", "line_id", "version_id", "task", "model")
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


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _clean(content: object) -> str:
    return _LOOKS_PERSONAL.sub("[REMOVED]", content if isinstance(content, str) else "")
