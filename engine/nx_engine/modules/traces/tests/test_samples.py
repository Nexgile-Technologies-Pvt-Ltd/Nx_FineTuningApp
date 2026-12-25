"""Filters, views and samples that can be made again (TRC-2). ALL DATA IS MADE UP."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts.traces import (
    AnswerState,
    CaseSide,
    Origin,
    TraceFilter,
    TracesError,
)
from nx_engine.modules.traces.filters import (
    ViewChoice,
    ViewNameError,
    ViewNotFoundError,
    filter_from,
    filter_to,
)
from nx_engine.modules.traces.models import SampleRow
from nx_engine.modules.traces.samples import (
    BalanceBy,
    NothingToSampleError,
    SampleNotFoundError,
    SampleWish,
    even_shares,
    in_words,
    picked_of,
)
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    MINUTE,
    OPEN_AGENT,
    PROJECT,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.standins import World

WORDS = [
    "roof",
    "storm",
    "water",
    "cellar",
    "window",
    "garage",
    "bicycle",
    "policy",
    "contract",
    "damage",
    "photo",
    "repair",
]


@pytest.fixture
def world() -> World:
    return World.with_agents()


def question(number: int) -> str:
    """Another question for each number, because its own words are in it."""
    some = " ".join(WORDS[(number + step) % len(WORDS)] for step in (0, number // 12 + 1, 5))
    return f"What do I have to do about the {some} of house number {number}?"


def fill(world: World, count: int, start: int = 0, **changes: Any) -> None:
    take(
        world.traces,
        *(
            request(f"r{number}", question(number), at=START + number * MINUTE, **changes)
            for number in range(start, start + count)
        ),
    )
    world.time = max(world.time, START + (start + count) * MINUTE)


def make(world: World, size: int, **wish: Any) -> SampleRow:
    where = wish.pop("where", TraceFilter())
    return world.traces.samples.make(PROJECT, SampleWish(where=where, size=size, **wish))


def questions(world: World, row: SampleRow) -> list[str]:
    return [world.traces.get_trace(trace_id).question for _, trace_id in picked_of(row)]


# Samples


def test_the_same_filter_seed_and_data_give_the_same_sample(world: World) -> None:
    fill(world, 40)
    first = make(world, 10, seed=7)
    assert len({case_id for case_id, _ in picked_of(first)}) == 10
    for _ in range(3):
        assert make(world, 10, seed=7).picked == first.picked
    assert make(world, 10, seed=8).picked != first.picked
    assert make(world, 5, seed=7).picked == first.picked[:5], "a smaller one is a part of it"
    by_chance = make(world, 10)
    assert make(world, 10, seed=by_chance.seed).picked == by_chance.picked
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.details) == (
        "traces.sample_made",
        {"case_count": 10, "available_count": 40, "seed": by_chance.seed},
    )


def test_a_sample_has_free_cases_only(world: World) -> None:
    fill(world, 12)
    first = make(world, 4, seed=1)
    ids = [case_id for case_id, _ in picked_of(first)]
    world.traces.cases.assign(PROJECT, ids, CaseSide.TESTING)
    rest = make(world, 100, seed=1)
    assert rest.available == 8
    assert not set(ids) & {case_id for case_id, _ in picked_of(rest)}
    others = [case_id for case_id, _ in picked_of(rest)]
    world.traces.cases.assign(PROJECT, others, CaseSide.TRAINING)
    with pytest.raises(NothingToSampleError):
        make(world, 1)


def test_near_copies_count_once(world: World) -> None:
    fill(world, 3)
    again = question(0)
    take(
        world.traces,
        *(
            request(f"again-{n}", again + "!" * n, at=START + timedelta(hours=1, minutes=n))
            for n in range(5)
        ),
    )
    world.time = START + timedelta(hours=2)
    row = make(world, 10, seed=3)
    assert (len(row.picked), row.available, row.copies) == (3, 3, 5)


def test_a_talk_is_one_case_and_shows_what_fitted(world: World) -> None:
    said = [question(1), "And then?", "Thanks"]
    for number, answer in enumerate(["Good.", None, "Fine."]):
        messages = [{"role": "user", "content": text} for text in said[: number + 1]]
        take(
            world.traces,
            request(
                f"r{number}",
                answer=answer,
                request={"model": "auto", "messages": messages},
                conversation_digest="talk",
                at=START + number * MINUTE,
            ),
        )
    failed = TraceFilter(states=frozenset({AnswerState.FAILED}))
    assert questions(world, make(world, 10, where=failed)) == ["And then?"]
    assert questions(world, make(world, 10)) == ["Thanks"], "the last one speaks for the talk"


def test_a_balanced_sample_says_what_it_did(world: World) -> None:
    fill(world, 60)
    fill(world, 4, 60, agent_id=OPEN_AGENT)
    names = {AGENT: "Claims", OPEN_AGENT: "Contracts"}
    row = make(world, 20, balance_by=BalanceBy.AGENT, seed=1)
    assert [(part["value"], part["available"], part["taken"]) for part in row.parts] == [
        (AGENT, 60, 16),
        (OPEN_AGENT, 4, 4),
    ]
    assert in_words(row, names) == (
        "“Claims” has 94% of the free cases, and 80% of the sample. All cases were taken of "
        "“Contracts” (4), because there are no more."
    )
    row = make(world, 6, balance_by=BalanceBy.AGENT, seed=1)
    assert [part["taken"] for part in row.parts] == [3, 3]
    assert in_words(row, names) == ("“Claims” has 94% of the free cases, and 50% of the sample.")
    assert in_words(make(world, 20, seed=1), names) is None


@pytest.mark.parametrize("by", list(BalanceBy))
def test_every_kind_of_balance(world: World, by: BalanceBy) -> None:
    fill(world, 8, model="model-a", version_id="version-1", task="claims")
    fill(world, 2, 8, agent_id=OPEN_AGENT, answer=None)
    row = make(world, 4, balance_by=by)
    assert sorted(part["taken"] for part in row.parts) == [2, 2]


@pytest.mark.parametrize(
    ("available", "size", "expected"),
    [
        ({"a": 100, "b": 100}, 10, {"a": 5, "b": 5}),
        ({"a": 100, "b": 2, "c": 1}, 10, {"a": 7, "b": 2, "c": 1}),
        ({"a": 100, "b": 100, "c": 100}, 10, {"a": 3, "b": 3, "c": 4}),
        ({"a": 3, "b": 2}, 100, {"a": 3, "b": 2}),
        ({"a": 5, "b": 5, "c": 5}, 1, {"a": 0, "b": 0, "c": 1}),
    ],
)
def test_even_shares(available: dict[str, int], size: int, expected: dict[str, int]) -> None:
    assert even_shares(available, size) == expected


def test_a_sample_keeps_what_it_was_made_with(world: World) -> None:
    fill(world, 5)
    where = TraceFilter(agent_id=AGENT, since=START + MINUTE, origins=frozenset({Origin.GATEWAY}))
    row = world.traces.samples.row(make(world, 3, where=where, seed=11).id)
    assert row.wanted == {
        "agent_id": AGENT,
        "since": "2026-11-02T09:01:00+00:00",
        "origins": ["gateway"],
        "sides": ["free"],
    }
    assert row.available == 4
    with pytest.raises(SampleNotFoundError):
        world.traces.samples.row("not-there")
    for size in (0, 5_001):
        with pytest.raises(TracesError, match="from 1 to 5,000"):
            make(world, size)
    assert [it.id for it in world.traces.samples.rows(PROJECT)] == [row.id]


# Filters and views


def test_filters_by_agent_model_version_time_and_outcome(world: World) -> None:
    fill(world, 2, model="model-a", version_id="version-1")
    fill(world, 2, 2, agent_id=OPEN_AGENT, model="model-b", answer=None)

    def found(**where: Any) -> int:
        return len(world.traces.list_traces(TraceFilter(project_id=PROJECT, **where)).items)

    assert found() == 4
    assert found(agent_id=AGENT) == found(model="model-a") == found(version_id="version-1") == 2
    assert found(states=frozenset({AnswerState.FAILED})) == 2
    assert found(since=START + 3 * MINUTE) == found(until=START + MINUTE) == 1
    assert found(sides=frozenset({CaseSide.FREE})) == 4
    assert found(sides=frozenset({CaseSide.TESTING})) == 0
    assert found(model="model-b", states=frozenset({AnswerState.COMPLETE})) == 0


def test_a_filter_comes_back_as_it_was() -> None:
    where = TraceFilter(
        agent_id="a",
        model="m",
        version_id="v",
        since=START,
        until=START + MINUTE,
        states=frozenset({AnswerState.FAILED, AnswerState.CUT_OFF}),
        sides=frozenset({CaseSide.FREE}),
    )
    assert filter_from(filter_to(where)) == where
    assert filter_to(TraceFilter(project_id="p")) == {}


def test_views(world: World) -> None:
    views = world.traces.views
    failed = TraceFilter(states=frozenset({AnswerState.FAILED}))
    row = views.save(PROJECT, ViewChoice(name="  Failed   last week ", where=failed, last_days=7))
    assert (row.name, row.made_by) == ("Failed last week", world.security.identity.current().name)
    where = views.filter_of(row)
    assert (where.since, where.states) == (world.time - timedelta(days=7), failed.states)
    assert where.project_id == PROJECT

    again = views.save(PROJECT, ViewChoice(name="failed last week", where=TraceFilter()))
    assert again.id == row.id
    assert [it.wanted for it in views.rows(PROJECT)] == [{}]
    assert views.rows("project-2") == []
    for name in ("", " ", "x" * 101):
        with pytest.raises(ViewNameError):
            views.save(PROJECT, ViewChoice(name=name))
    with pytest.raises(TracesError):
        views.save(PROJECT, ViewChoice(name="Days", last_days=0))
    views.delete(row.id)
    with pytest.raises(ViewNotFoundError):
        views.delete(row.id)
    assert world.actions()[-3:] == ["traces.view_saved", "traces.view_saved", "traces.view_deleted"]
