"""Feedback by the API and its review (TRC-5). ALL DATA IS MADE UP."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from nx_engine.contracts.traces import Opinion, TraceFilter
from nx_engine.modules.traces import feedback as feedback_module
from nx_engine.modules.traces.better import BetterState, BetterWriter
from nx_engine.modules.traces.cleaning import CleanUpNotReadyError, TextNotStoredError
from nx_engine.modules.traces.feedback import (
    A_MINUTE,
    MOST_IN_A_DAY,
    SAME_FROM,
    SAME_FROM_KEY,
    FeedbackNotStoredError,
    NewFeedback,
    NoTraceForFeedbackError,
    SenderNotFoundError,
    Taken,
    TooMuchFeedbackError,
    UnusualFeedback,
)
from nx_engine.modules.traces.models import Base, BetterRow, FeedbackRow, SenderRow, TraceRow
from nx_engine.modules.traces.tests.contract_checks import (
    PROJECT,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.standins import World

KEY = "key-1"


@pytest.fixture
def world() -> World:
    return World.with_agents()


def store(world: World, count: int) -> list[str]:
    """That many traces, and their IDs in the order in which they came."""
    for start in range(0, count, 100):
        take(
            world.traces,
            *(
                request(f"r{n}", f"Question {n}", at=START + timedelta(milliseconds=n))
                for n in range(start, min(start + 100, count))
            ),
        )
    with world.ports.read_session() as session:
        return list(session.scalars(select(TraceRow.id).order_by(TraceRow.at)))


def give(world: World, trace_id: str, by: str = "anna", key: str = KEY, **what: Any) -> Taken:
    if not what:
        what = {"score": 1.0}
    return world.traces.feedback.give(NewFeedback(trace_id=trace_id, given_by=by, **what), key)


def opinion(world: World, trace_id: str) -> Opinion | None:
    return world.traces.get_trace(trace_id).opinion


def rows(world: World, table: type[Base]) -> Sequence[Any]:
    with world.ports.read_session() as session:
        return session.scalars(select(table)).all()


def to_review(world: World) -> list[tuple[str, int, bool]]:
    found, _ = world.traces.better.to_review(PROJECT)
    assert world.traces.better.count_to_review(PROJECT) == len(found)
    return [(it.trace.id, it.waiting, it.is_mixed) for it in found]


# To which answer it belongs


def test_it_belongs_to_the_exact_answer_model_and_policy(world: World) -> None:
    take(
        world.traces,
        request("at-the-gateway", version_id="version-7", policy_version_id="policy-3"),
        request("another", "Another one", version_id="version-8", policy_version_id="policy-4"),
    )
    new = NewFeedback(request_id="at-the-gateway", given_by="anna", score=0.2)
    taken = world.traces.feedback.give(new, KEY)
    trace = taken.trace
    assert (trace.version_id, trace.policy_version_id) == ("version-7", "policy-3")
    assert taken.row.trace_id == trace.id
    assert give(world, trace.id).row.id == taken.row.id, "by the ID of the trace as well"
    assert world.actions().count("traces.feedback_given") == 2


def test_no_stored_answer(world: World) -> None:
    [trace_id] = store(world, 1)
    world.traces.delete_trace(trace_id)
    for new in (
        NewFeedback(trace_id=trace_id, given_by="anna", score=1),
        NewFeedback(request_id="r0", given_by="anna", score=1),
        NewFeedback(request_id="never-seen", given_by="anna", score=1),
    ):
        with pytest.raises(NoTraceForFeedbackError) as error:
            world.traces.feedback.give(new, KEY)
        assert (error.value.code, error.value.status) == ("traces.no_trace_for_feedback", 404)
        assert "again in a minute" in error.value.next_step
    assert not rows(world, FeedbackRow)


def test_a_trace_whose_time_is_over_takes_none(world: World) -> None:
    [trace_id] = store(world, 1)
    world.time += timedelta(days=400)
    with pytest.raises(NoTraceForFeedbackError):
        give(world, trace_id)


@pytest.mark.parametrize(
    ("what", "says"),
    [
        ({"trace_id": "a", "request_id": "b", "score": 1.0}, "one stored answer"),
        ({"score": 1.0}, "one stored answer"),
        ({"trace_id": "a"}, "says nothing"),
        ({"trace_id": "a", "better_answer": "  "}, "says nothing"),
        ({"trace_id": "a", "score": 1.5}, "between 0 and 1"),
        ({"trace_id": "a", "score": float("nan")}, "between 0 and 1"),
        ({"trace_id": "a", "score": 1.0, "given_by": "  "}, "Nobody knows"),
    ],
)
def test_feedback_that_says_nothing(world: World, what: dict[str, Any], says: str) -> None:
    with pytest.raises(FeedbackNotStoredError, match=says):
        world.traces.feedback.give(NewFeedback(**{"given_by": "anna", **what}), KEY)


# What people think


def test_opposite_feedback_is_kept_and_goes_to_review(world: World) -> None:
    [first, second] = store(world, 2)
    give(world, first, "anna", score=1.0)
    assert opinion(world, first) is Opinion.GOOD
    assert to_review(world) == []
    give(world, first, "bert", score=0.0)
    assert opinion(world, first) is Opinion.MIXED
    assert {(it.name, it.row.score) for it in world.traces.feedback.of_trace(first)} == {
        ("anna", 1.0),
        ("bert", 0.0),
    }
    assert to_review(world) == [(first, 0, True)]
    assert opinion(world, second) is None

    world.traces.feedback.settle(first, is_good=False)
    assert opinion(world, first) is Opinion.BAD
    assert to_review(world) == []
    give(world, first, "carl", score=1.0)
    assert opinion(world, first) is Opinion.BAD, "a person has decided"
    world.traces.feedback.settle(first, is_good=None)
    assert opinion(world, first) is Opinion.MIXED
    assert world.actions().count("traces.opinion_changed") == 2


def test_a_middle_score_says_neither(world: World) -> None:
    [trace_id] = store(world, 1)
    give(world, trace_id, "anna", score=0.5)
    assert opinion(world, trace_id) is None
    give(world, trace_id, "bert", score=0.4)
    assert opinion(world, trace_id) is Opinion.BAD


def test_the_same_person_changes_the_feedback(world: World) -> None:
    [trace_id] = store(world, 1)
    give(world, trace_id, "Anna", score=1.0)
    give(world, trace_id, " anna ", score=0.0)
    [said] = world.traces.feedback.of_trace(trace_id)
    assert (said.name, said.row.score, said.counts) == ("Anna", 0.0, True)
    assert opinion(world, trace_id) is Opinion.BAD
    give(world, trace_id, "anna", better_answer="Better.")
    assert opinion(world, trace_id) is None, "the score was taken back"


def test_two_calls_of_one_person_at_the_same_time(world: World) -> None:
    [trace_id] = store(world, 1)
    with ThreadPoolExecutor(8) as threads:
        list(threads.map(lambda n: give(world, trace_id, score=n / 8), range(8)))
    assert len(rows(world, FeedbackRow)) == 1


def test_the_filter_finds_bad_answers(world: World) -> None:
    [first, second, _] = store(world, 3)
    give(world, first, score=0.0)
    give(world, second, score=1.0)
    bad = world.traces.list_traces(TraceFilter(opinions=frozenset({Opinion.BAD}))).items
    assert [it.id for it in bad] == [first]


# Better answers that come with it


def test_a_corrected_answer_waits_beside_the_first_one(world: World) -> None:
    [trace_id] = store(world, 1)
    before = world.traces.get_trace(trace_id)
    taken = give(world, trace_id, score=0.0, better_answer="  The claim form only. ")
    [better] = world.traces.better.of_trace(trace_id)
    assert (better.id, better.text) == (taken.better_id, "The claim form only.")
    assert (better.state, better.writer) == (BetterState.WAITING, BetterWriter.FEEDBACK)
    assert better.written_by == "anna"
    assert to_review(world) == [(trace_id, 1, False)]
    after = world.traces.get_trace(trace_id)
    assert (after.answer, after.messages) == (before.answer, before.messages)


def test_the_newest_correction_of_a_person_counts(world: World) -> None:
    [trace_id] = store(world, 1)
    for text in ("One", "Two", "Two"):
        give(world, trace_id, better_answer=text)
    [better] = world.traces.better.of_trace(trace_id)
    assert better.text == "Two"
    world.traces.better.decide(better.id, BetterState.REJECTED)
    give(world, trace_id, better_answer="Two")
    assert len(world.traces.better.of_trace(trace_id)) == 1, "nobody has to decide it again"
    give(world, trace_id, better_answer="Three")
    assert [(it.text, it.state) for it in world.traces.better.of_trace(trace_id)] == [
        ("Three", BetterState.WAITING),
        ("Two", BetterState.REJECTED),
    ]


# Personal data


def test_personal_data_in_feedback_is_removed(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    [trace_id] = store(world, 1)
    mail = "ada.sample@example.com"
    taken = give(
        world, trace_id, mail, score=0.0, better_answer=f"Write to {mail} or +49 170 1234567."
    )
    [better] = world.traces.better.of_trace(trace_id)
    assert better.text == "Write to [EMAIL] or [PHONE]."
    assert better.written_by.startswith("Person ")
    assert taken.row.giver != mail
    assert give(world, trace_id, mail.upper()).row.id == taken.row.id, "still the same person"

    written = b"".join(path.read_bytes() for path in world.folder.rglob("*") if path.is_file())
    stored = [
        vars(row) for table in (FeedbackRow, BetterRow, SenderRow) for row in rows(world, table)
    ]
    places = (world.security.audit.entries, caplog.text, world.published, stored, written)
    for place in map(str, places):
        assert mail not in place.lower()
        assert "1234567" not in place


def test_nothing_is_stored_when_the_clean_up_does_not_work(world: World) -> None:
    [trace_id] = store(world, 1)
    world.cleaner.trouble = "It is not here."
    with pytest.raises(CleanUpNotReadyError):
        give(world, trace_id, better_answer="Better.")
    world.cleaner.trouble = None
    world.cleaner.hold_for = ("health",)
    with pytest.raises(TextNotStoredError, match="hold back"):
        give(world, trace_id, better_answer="Better.")
    assert not rows(world, FeedbackRow)
    assert not rows(world, BetterRow)


def test_everything_goes_with_the_trace(world: World) -> None:
    [first, second] = store(world, 2)
    give(world, first, "anna", score=0.0, better_answer="Better.")
    give(world, second, "bert")
    world.traces.delete_trace(first)
    assert [it.trace_id for it in rows(world, FeedbackRow)] == [second]
    assert not rows(world, BetterRow)
    assert {it.name for it in rows(world, SenderRow) if not it.is_key} == {"bert"}
    world.traces.forgetting.delete_project(PROJECT)
    for table in (FeedbackRow, BetterRow, SenderRow):
        assert not rows(world, table), table.__name__


# False scores


@pytest.fixture
def no_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(feedback_module, "A_MINUTE", 1_000_000)


def test_the_limit_of_a_key(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    [trace_id] = store(world, 1)
    for number in range(A_MINUTE):
        give(world, trace_id, score=number % 2)
    with pytest.raises(TooMuchFeedbackError) as error:
        give(world, trace_id)
    assert (error.value.status, error.value.wait_seconds) == (429, 1)
    give(world, trace_id, key="another key")
    clock[0] += 1
    give(world, trace_id)
    clock[0] += 3600
    for _ in range(A_MINUTE):
        give(world, trace_id)
    with pytest.raises(TooMuchFeedbackError):
        give(world, trace_id)


@pytest.mark.usefixtures("no_limit")
def test_one_person_who_always_says_the_same(world: World) -> None:
    traces = store(world, SAME_FROM + 1)
    give(world, traces[0], "bert", score=1.0)
    for trace_id in traces[: SAME_FROM - 1]:
        assert give(world, trace_id, "troll", score=0.0).unusual is None
    assert opinion(world, traces[0]) is Opinion.MIXED
    assert opinion(world, traces[1]) is Opinion.BAD

    assert give(world, traces[SAME_FROM - 1], "troll", score=0.0).unusual == "all_the_same"
    assert opinion(world, traces[0]) is Opinion.GOOD, "only that of the other person counts"
    assert opinion(world, traces[1]) is None
    [said] = world.traces.feedback.of_trace(traces[1])
    assert (said.name, said.row.score, said.counts) == ("troll", 0.0, False), "it is kept"
    [sender] = world.traces.feedback.unusual(PROJECT)
    assert (sender.row.name, sender.scores, sender.row.counts) == ("troll", SAME_FROM, None)
    assert world.actions().count("traces.feedback_unusual") == 1

    give(world, traces[-1], "troll", better_answer="Nonsense.")
    assert to_review(world) == [], "a flood of new answers fills no list either"

    world.traces.feedback.decide(PROJECT, sender.row.digest, counts=True)
    assert opinion(world, traces[1]) is Opinion.BAD
    assert to_review(world) == [(traces[-1], 1, False), (traces[0], 0, True)]
    assert give(world, traces[2], "troll", score=0.0).unusual is None
    world.traces.feedback.decide(PROJECT, sender.row.digest, counts=False)
    assert opinion(world, traces[1]) is None
    assert give(world, traces[2], "troll", score=0.0).unusual is UnusualFeedback.ALL_THE_SAME


@pytest.mark.usefixtures("no_limit")
def test_one_person_who_says_too_much(world: World) -> None:
    traces = store(world, MOST_IN_A_DAY + 1)
    for number, trace_id in enumerate(traces[:-1]):
        assert give(world, trace_id, "troll", score=number % 2).unusual is None
    assert give(world, traces[-1], "troll", score=1.0).unusual is UnusualFeedback.TOO_MANY


@pytest.mark.usefixtures("no_limit")
def test_the_day_after_is_another_day(world: World) -> None:
    traces = store(world, SAME_FROM)
    for trace_id in traces[:-1]:
        give(world, trace_id, score=0.0)
    world.time += timedelta(days=1, minutes=1)
    assert give(world, traces[-1], score=0.0).unusual is None


@pytest.mark.usefixtures("no_limit")
def test_a_key_that_invents_people(world: World) -> None:
    traces = store(world, 50)
    for number in range(SAME_FROM_KEY - 1):
        assert give(world, traces[number % 50], f"p{number}", score=0.0).unusual is None
    assert give(world, traces[0], "last", score=0.0).unusual is UnusualFeedback.ALL_THE_SAME
    assert {opinion(world, trace_id) for trace_id in traces} == {None}
    assert give(world, traces[0], "honest", key="another key", score=1.0).unusual is None
    assert opinion(world, traces[0]) is Opinion.GOOD
    [sender] = world.traces.feedback.unusual(PROJECT)
    assert sender.row.is_key
    assert sender.row.name.startswith("Key ")


def test_only_unusual_senders_are_decided_about(world: World) -> None:
    [trace_id] = store(world, 1)
    taken = give(world, trace_id)
    with pytest.raises(SenderNotFoundError):
        world.traces.feedback.decide(PROJECT, taken.row.giver, counts=False)


def test_the_sender_belongs_to_one_project(world: World) -> None:
    world.add_agent("elsewhere", "another-project")
    world.switch_on("elsewhere")
    take(
        world.traces, request("a"), request("b", agent_id="elsewhere", project_id="another-project")
    )
    with world.ports.read_session() as session:
        both = session.scalars(select(TraceRow.id)).all()
    first, second = (give(world, trace_id).row for trace_id in both)
    assert first.giver != second.giver
    assert first.key != second.key
