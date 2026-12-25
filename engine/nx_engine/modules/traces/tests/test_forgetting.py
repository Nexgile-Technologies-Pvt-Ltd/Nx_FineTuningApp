"""Traces go when their time is over, except under a legal hold."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from nx_engine.contracts.security import THE_APP, DataKind
from nx_engine.contracts.traces import (
    TOPIC_TRACES_REMOVED,
    Delivery,
    TraceFilter,
    TraceNotFoundError,
    TracesError,
    Withdrawal,
)
from nx_engine.modules.traces.capture import CaptureChoice
from nx_engine.modules.traces.models import Base, TraceRow
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    OPEN_AGENT,
    PROJECT,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.standins import World


@pytest.fixture
def world() -> World:
    return World.with_agents()


def rows(world: World) -> dict[str, int]:
    with world.database.read_session() as session:
        return {
            table.name: session.execute(table.select()).fetchall().__len__()
            for table in Base.metadata.sorted_tables
        }


def test_a_trace_goes_when_its_time_is_over(world: World) -> None:
    take(world.traces, request("r1", keep_days=1), request("r2"))
    [_, trace] = world.traces.list_traces().items
    first = next(t for t in world.traces.list_traces().items if t.keep_until < START + timedelta(2))
    world.time = first.keep_until
    with pytest.raises(TraceNotFoundError):  # at once, before the clean-up comes
        world.traces.get_trace(first.id)
    assert world.traces.counts().stored == 1
    assert rows(world)["traces_trace"] == 2

    assert world.traces.forgetting.clean_up() == 1
    assert rows(world)["traces_trace"] == rows(world)["traces_conversation"] == 1
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.actor) == ("traces.time_over", THE_APP)
    assert dict(entry.details) == {"trace_count": 1}
    assert world.published[-1] == (TOPIC_TRACES_REMOVED, {"project_id": PROJECT, "count": 1})
    assert world.traces.forgetting.clean_up() == 0
    assert world.security.audit.entries[-1] == entry, "nothing deleted, nothing noted"
    del trace


def test_many_go_in_steps(world: World) -> None:
    take(world.traces, *[request(f"r{n}", f"Question {n}") for n in range(1100)])
    world.time = START + timedelta(days=30)
    assert world.traces.forgetting.clean_up() == 1100
    assert rows(world)["traces_trace"] == rows(world)["traces_conversation"] == 0


def test_a_shorter_time_counts_for_what_is_there(world: World) -> None:
    take(world.traces, request("r1"), request("r2", agent_id=OPEN_AGENT))
    choice = next(a.choice for a in world.traces.agents(PROJECT) if a.agent_id == AGENT)
    world.traces.change_capture(AGENT, replace(choice, keep_days=2, is_on=False))
    until = {trace.agent_id: trace.keep_until for trace in world.traces.list_traces().items}
    assert until == {AGENT: START + timedelta(days=2), OPEN_AGENT: START + timedelta(days=30)}
    # A longer time counts for new ones only. Nobody agreed to it for the old ones.
    world.traces.change_capture(AGENT, replace(choice, keep_days=90))
    until = {trace.agent_id: trace.keep_until for trace in world.traces.list_traces().items}
    assert until[AGENT] == START + timedelta(days=2)


def test_a_legal_hold_keeps_the_data_and_hides_them(world: World) -> None:
    take(world.traces, request("r1", user_digest="ada"), request("r2", keep_days=1))
    world.security.retention.holds["a document"] = PROJECT
    world.traces.take(
        Delivery(withdrawals=[Withdrawal(agent_id=AGENT, project_id=PROJECT, user_digest="ada")])
    )
    world.time = START + timedelta(days=2)
    assert world.traces.forgetting.clean_up() == 0
    assert world.traces.counts().stored == 0
    assert rows(world)["traces_trace"] == 2
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.details["waits_for_hold"]) == ("traces.withdrawn", True)

    world.security.retention.holds.clear()
    assert world.traces.forgetting.clean_up() == 2
    assert rows(world)["traces_trace"] == 0


def test_a_person_deletes_one_trace(world: World) -> None:
    take(world.traces, request("r1"), request("r2"))
    trace = world.traces.list_traces().items[0]
    world.traces.delete_trace(trace.id)
    assert world.traces.counts().stored == 1
    entry = world.security.audit.entries[-1]
    assert entry.action == "traces.deleted"
    assert entry.actor == world.security.identity.current()
    with pytest.raises(TraceNotFoundError):
        world.traces.delete_trace(trace.id)


def test_the_time_limits_of_the_workspace(world: World) -> None:
    take(
        world.traces,
        request("r1"),
        request("r2", "Two"),
        request("r3", "Three", at=START + timedelta(days=1)),
    )
    keeper = world.traces.keeper
    moment = START + timedelta(days=1, hours=1)  # the second day is not over then
    assert not list(keeper.older_than(DataKind.TRACE, moment, project_id=None))
    [item] = keeper.older_than(DataKind.TRACE, moment, project_id=PROJECT)
    assert item.name == "2 traces of 2026-11-02"
    assert keeper.left_of(item) == ["2 of its traces in Agent traces."]
    keeper.delete(item)
    assert not keeper.left_of(item)
    keeper.delete(item)  # again, after it was interrupted
    assert world.traces.counts(TraceFilter(project_id=PROJECT)).stored == 1
    late = moment + timedelta(days=5)
    assert [i.id for i in keeper.older_than(DataKind.TRACE, late, project_id=PROJECT)] == [
        f"{PROJECT}/2026-11-03"
    ]


def test_a_project_goes_with_everything(world: World) -> None:
    world.add_agent("agent-9", "project-9")
    world.switch_on("agent-9")
    take(world.traces, request("r1"), request("r2", consent=None))
    take(world.traces, request("r3", agent_id="agent-9", project_id="project-9"))
    mine = world.traces.of_a_project
    assert [(it.kind, it.count) for it in mine.project_holdings(PROJECT)] == [
        ("traces of agents", 1)
    ]
    assert not mine.project_blockers(PROJECT, "delete")  # type: ignore[arg-type]
    mine.delete_project(PROJECT)
    assert not mine.project_holdings(PROJECT)
    with world.database.read_session() as session:
        for table in Base.metadata.sorted_tables:
            left = {row.project_id for row in session.execute(table.select())}
            assert left <= {"project-9"}, table.name
    assert world.traces.counts().stored == 1
    mine.delete_project(PROJECT)
    assert world.actions().count("traces.project_data_deleted") == 1


# What a person chooses


@pytest.mark.parametrize(
    ("choice", "words"),
    [
        (CaptureChoice(is_on=True, needs_yes=False), "Write down why everybody"),
        (CaptureChoice(is_on=True, needs_yes=False, reason="  \n "), "Write down why everybody"),
        (CaptureChoice(is_on=True, keep_days=0), "from 1 to 3,650"),
        (CaptureChoice(is_on=True, keep_days=4000), "from 1 to 3,650"),
        (CaptureChoice(is_on=True, reason="x" * 301), "at most 300"),
    ],
)
def test_a_choice_that_cannot_be(world: World, choice: CaptureChoice, words: str) -> None:
    with pytest.raises(TracesError, match=words):
        world.traces.change_capture(AGENT, choice)


def test_an_agent_that_is_not_there(world: World) -> None:
    with pytest.raises(TracesError, match="not there"):
        world.traces.change_capture("nobody", CaptureChoice(is_on=True))


def test_only_for_this_company_counts_for_old_traces_too(world: World) -> None:
    world.switch_on(AGENT, local_only=False)
    take(world.traces, request("r1"))
    assert not world.traces.list_traces().items[0].local_only
    world.switch_on(AGENT)
    assert world.traces.list_traces().items[0].local_only
    with world.database.read_session() as session:
        assert session.query(TraceRow).count() == 1
