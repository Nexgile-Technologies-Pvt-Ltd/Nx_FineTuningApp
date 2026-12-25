"""The contract, checked on the fake and on the real module."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from nx_engine.contracts.traces import AnswerState, CaptureRule, TraceFilter, Traces
from nx_engine.fakes.traces import FakeTraces
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    CONTRACT_CHECKS,
    ONLY_REAL,
    OPEN_AGENT,
)
from nx_engine.modules.traces.tests.standins import World

RULES = (
    CaptureRule(agent_id=AGENT, needs_yes=True),
    CaptureRule(agent_id=OPEN_AGENT, needs_yes=False),
)


@pytest.mark.parametrize("check", CONTRACT_CHECKS, ids=lambda check: check.__name__)
def test_the_fake(check: Callable[[Traces], None]) -> None:
    check(FakeTraces((), rules=RULES, left_out={}))


@pytest.mark.parametrize("check", [*CONTRACT_CHECKS, *ONLY_REAL], ids=lambda check: check.__name__)
def test_the_real_module(check: Callable[[Traces], None]) -> None:
    check(World.with_agents().traces)


def test_the_samples_show_every_state() -> None:
    fake = FakeTraces()
    traces = fake.list_traces().items
    assert {trace.state for trace in traces} == set(AnswerState)
    assert any(not trace.is_text_only for trace in traces)
    assert all("SAMPLE" in trace.question for trace in traces)
    talks = [trace.conversation_id for trace in traces]
    assert len(set(talks)) == len(talks) - 1
    assert not fake.list_traces(TraceFilter(project_id="nothing")).items
