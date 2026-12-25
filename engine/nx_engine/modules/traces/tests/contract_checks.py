"""Checks that every implementation of the ``traces`` contract has to pass.

``test_contract.py`` runs them against the fake and against the real module. Each starts with
an empty module that captures ``AGENT`` for requests that say yes, and ``OPEN_AGENT`` for all.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nx_engine.contracts.traces import (
    AnswerState,
    CapturedRequest,
    CaseSide,
    CaseTakenError,
    ConsentSign,
    Delivery,
    InvalidTraceFilterError,
    LeftOut,
    NotGiven,
    PartKind,
    TraceFilter,
    TraceGrade,
    TraceNotFoundError,
    Traces,
    Withdrawal,
)

PROJECT, AGENT, OPEN_AGENT = "project-1", "agent-1", "agent-2"
START = datetime(2026, 11, 2, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
ROOF = "What does the insurance pay for a damaged roof after a storm?"
CAR = "Is a rental car paid for while my own one is being repaired?"


def request(
    request_id: str,
    question: str = "Which papers does a storm claim need?",
    answer: str | None = "The claim form and photos.",
    **changes: Any,
) -> CapturedRequest:
    said: Mapping[str, Any] | None = {"role": "assistant", "content": answer}
    values: dict[str, Any] = {
        "id": request_id,
        "agent_id": AGENT,
        "project_id": PROJECT,
        "at": START,
        "request": {"model": "auto", "messages": [{"role": "user", "content": question}]},
        "answer": said if answer is not None else None,
        "is_whole": True,
        "finish_reason": "stop",
        "consent": ConsentSign.YES,
    }
    return CapturedRequest(**{**values, **changes})


def take(traces: Traces, *requests: CapturedRequest) -> None:
    traces.take(Delivery(requests=requests))


def ids(traces: Traces, **where: Any) -> list[str]:
    return [trace.question for trace in traces.list_traces(TraceFilter(**where)).items]


def check_interface(traces: Traces) -> None:
    assert isinstance(traces, Traces)
    rules = traces.capture_rules()
    assert {agent: rule.needs_yes for agent, rule in rules.items()} == {
        AGENT: True,
        OPEN_AGENT: False,
    }
    assert traces.why_none(PROJECT) is None


def check_a_request_with_a_yes_is_stored(traces: Traces) -> None:
    take(traces, request("r1", task="claims", version_id="version-1", input_tokens=12))
    (trace,) = traces.list_traces().items
    assert (trace.project_id, trace.agent_id, trace.task) == (PROJECT, AGENT, "claims")
    assert trace.version_id == "version-1"
    assert trace.at == START
    assert trace.keep_until > START
    assert trace.question == "Which papers does a storm claim need?"
    assert trace.answer_text == "The claim form and photos."
    assert trace.state is AnswerState.COMPLETE
    assert trace.is_text_only
    assert traces.get_trace(trace.id) == trace


def check_without_a_yes_only_the_count_is_kept(traces: Traces) -> None:
    take(
        traces,
        request("r1", consent=None),
        request("r2", consent=ConsentSign.NO),
        request("r3", agent_id=OPEN_AGENT, consent=ConsentSign.NO),
        request("r4", agent_id="agent-without-a-rule"),
    )
    traces.take(
        Delivery(
            not_given=[
                NotGiven(
                    agent_id=AGENT,
                    project_id=PROJECT,
                    reason=LeftOut.NO_CONSENT,
                    at=START,
                    count=5,
                )
            ]
        )
    )
    counts = traces.counts()
    assert counts.stored == 0
    assert counts.left_out[LeftOut.NO_CONSENT] == 9
    assert not traces.list_traces().items


def check_an_agent_can_have_a_yes_for_everybody(traces: Traces) -> None:
    take(traces, request("r1", agent_id=OPEN_AGENT, consent=None))
    assert traces.counts().stored == 1


def check_the_same_request_twice(traces: Traces) -> None:
    take(traces, request("r1"), request("r1"))
    take(traces, request("r1"))
    assert traces.counts().stored == 1


def check_personal_data_is_gone(traces: Traces) -> None:
    mail = "ada.sample@example.com"
    take(traces, request("r1", f"Write to {mail}", f"I wrote to {mail}."))
    (trace,) = traces.list_traces().items
    assert mail not in repr(trace)
    assert trace.question.startswith("Write to [")


def check_a_cut_answer(traces: Traces) -> None:
    take(
        traces,
        request("r1", "One", is_whole=False, finish_reason=None),
        request("r2", "Two", None, is_whole=False, finish_reason=None, error_code="x.y"),
    )
    states = {trace.question: trace.state for trace in traces.list_traces().items}
    assert states == {"One": AnswerState.CUT_OFF, "Two": AnswerState.FAILED}
    assert ids(traces, states=frozenset({AnswerState.CUT_OFF})) == ["One"]


def check_a_conversation_stays_together(traces: Traces) -> None:
    take(
        traces,
        request("r1", conversation_digest="c1"),
        request("r2", conversation_digest="c1"),
        request("r3", conversation_digest="c2"),
    )
    found = [trace.conversation_id for trace in traces.list_traces().items]
    assert sorted(found.count(name) for name in set(found)) == [1, 2]


def check_a_yes_can_be_taken_back(traces: Traces) -> None:
    take(traces, request("r1", "Gone", conversation_digest="c1"))
    take(traces, request("r2", "Stays", conversation_digest="c2"))
    gone = next(it.id for it in traces.list_traces().items if it.question == "Gone")
    traces.take(
        Delivery(
            withdrawals=[Withdrawal(agent_id=AGENT, project_id=PROJECT, conversation_digest="c1")]
        )
    )
    assert ids(traces) == ["Stays"]
    with pytest.raises(TraceNotFoundError):
        traces.get_trace(gone)


def check_pages_and_filters(traces: Traces) -> None:
    for number in range(5):
        take(
            traces,
            request(
                f"r{number}",
                str(number),
                at=START + timedelta(hours=number),
                task="claims" if number % 2 else None,
            ),
        )
    seen: list[str] = []
    cursor = None
    while True:
        page = traces.list_traces(cursor=cursor, limit=2)
        seen += [trace.question for trace in page.items]
        if (cursor := page.next_cursor) is None:
            break
    assert seen == ["4", "3", "2", "1", "0"]
    assert ids(traces, task="claims") == ["3", "1"]
    since, until = START + timedelta(hours=1), START + timedelta(hours=3)
    assert ids(traces, since=since, until=until) == ["2", "1"]
    assert ids(traces, project_id="another project") == []
    assert traces.counts(TraceFilter(task="claims")).stored == 2
    for limit in (0, 201):
        with pytest.raises(InvalidTraceFilterError):
            traces.list_traces(limit=limit)
    with pytest.raises(InvalidTraceFilterError):
        traces.list_traces(cursor="not a cursor")


def check_unknown_trace(traces: Traces) -> None:
    with pytest.raises(TraceNotFoundError):
        traces.get_trace("not-a-trace")


def check_a_case_is_used_for_one_side_only(traces: Traces) -> None:
    take(
        traces,
        request("r1", ROOF, conversation_digest="talk-1"),
        request("r2", "And the gutter?", conversation_digest="talk-1", at=START + MINUTE),
        request("r3", ROOF.lower(), conversation_digest="talk-2", at=START + 2 * MINUTE),
        request("r4", CAR, conversation_digest="talk-3", at=START + 3 * MINUTE),
    )
    found = {trace.question: trace for trace in traces.list_traces().items}
    roof, more, again, car = (found[it] for it in (ROOF, "And the gutter?", ROOF.lower(), CAR))
    assert {trace.side for trace in found.values()} == {CaseSide.FREE}
    traces.use_for([roof.id], CaseSide.TESTING, used_by="test set 1")
    traces.use_for([roof.id], CaseSide.TESTING, used_by="test set 2")

    for trace in (roof, more, again):
        assert traces.get_trace(trace.id).side is CaseSide.TESTING, trace.question
        with pytest.raises(CaseTakenError) as caught:
            traces.use_for([car.id, trace.id], CaseSide.TRAINING, used_by="dataset 1")
        assert caught.value.trace_ids == (trace.id,)
    assert traces.get_trace(car.id).side is CaseSide.FREE, "all or nothing"
    traces.use_for([car.id], CaseSide.TRAINING, used_by="dataset 1")

    assert ids(traces, sides=frozenset({CaseSide.TRAINING})) == [CAR]
    testing = ids(traces, sides=frozenset({CaseSide.TESTING}))
    assert set(testing) == {ROOF, ROOF.lower(), "And the gutter?"}
    assert ids(traces, sides=frozenset({CaseSide.FREE})) == []
    with pytest.raises(TraceNotFoundError):
        traces.use_for(["not-there"], CaseSide.TRAINING, used_by="dataset 1")


def check_texts_without_a_trace_are_found(traces: Traces) -> None:
    take(traces, request("r1", ROOF), request("r2", CAR, at=START + MINUTE))
    car, roof = traces.list_traces().items
    traces.use_for([roof.id], CaseSide.TESTING, used_by="test set 1")
    traces.use_for([car.id], CaseSide.TRAINING, used_by="dataset 1")
    said = [["Where is my bill for this month?"], [ROOF.upper(), "And now?"], [], [CAR]]
    assert traces.sides_like(PROJECT, said) == {
        1: frozenset({CaseSide.TESTING}),
        3: frozenset({CaseSide.TRAINING}),
    }
    assert traces.sides_like("another-project", said) == {}


def check_a_grade_never_changes_a_trace(traces: Traces) -> None:
    take(traces, request("r1"))
    (trace,) = traces.list_traces().items
    grade = TraceGrade(grader="judge-1", grader_name="A made-up judge", is_good=False)
    traces.note_grade(trace.id, grade)
    traces.note_grade("not-a-trace", grade)
    assert traces.get_trace(trace.id) == trace


def check_parts_that_are_no_text(traces: Traces) -> None:
    """The stand-in keeps texts only, so this one is for the real module."""
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    asked = {"role": "user", "content": [{"type": "text", "text": "What is this?"}, picture]}
    take(traces, request("r1", request={"model": "auto", "messages": [asked]}))
    (trace,) = traces.list_traces().items
    assert not trace.is_text_only
    kinds = [part.kind for part in trace.messages[0].parts]
    assert kinds == [PartKind.TEXT, PartKind.IMAGE]
    assert "QUJD" not in repr(trace)


ONLY_REAL = (check_parts_that_are_no_text,)
CONTRACT_CHECKS = tuple(
    check
    for name, check in list(globals().items())
    if name.startswith("check_") and check not in ONLY_REAL
)
