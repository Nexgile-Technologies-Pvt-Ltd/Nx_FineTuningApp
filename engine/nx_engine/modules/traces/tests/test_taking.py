"""From the gateway into the database: consent, clean-up, conversations."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.traces import (
    TOPIC_CAPTURE_CHANGED,
    TOPIC_TRACES_STORED,
    AnswerState,
    ConsentBasis,
    ConsentSign,
    Delivery,
    LeftOut,
    NotGiven,
    TraceFilter,
    Withdrawal,
)
from nx_engine.modules.traces.capture import OFF, STOPPED
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    OPEN_AGENT,
    PROJECT,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.standins import World

MARKERS = ("Marker Person", "marker.person@example.com", "+49 170 5550123")
MARKED = f"I am {MARKERS[0]}, write to {MARKERS[1]} or call {MARKERS[2]}."


@pytest.fixture
def world() -> World:
    return World.with_agents()


def left_out(world: World) -> dict[LeftOut, int]:
    return dict(world.traces.counts().left_out)


# Marker data


def test_marker_data_are_in_no_file_and_in_no_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    world = World.with_agents(tmp_path)
    body = {
        "messages": [
            {"role": "system", "content": MARKED},
            {"role": "user", "content": MARKED},
        ],
        "tools": [{"type": "function", "function": {"name": "f", "description": MARKED}}],
        "user": MARKERS[1],
    }
    take(world.traces, request("r1", request=body, answer=MARKED, task=MARKERS[1]))
    take(world.traces, request("r2", MARKED, consent=ConsentSign.NO))
    take(world.traces, request("r3", MARKED, request={"messages": [{"role": MARKED}]}))
    world.cleaner.fails_for = MARKERS[0]
    take(world.traces, request("r4", MARKED))
    assert world.traces.counts().stored == 1
    assert left_out(world)[LeftOut.CLEANING_FAILED] == 1

    world.database.close()
    written = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    assert b"r1" in written, "this looks into the right files"
    said = caplog.text + repr(world.security.audit.entries) + repr(world.published)
    for marker in MARKERS:
        assert marker.encode() not in written, marker
        assert marker not in said, marker


def test_a_file_inside_a_text_is_not_kept(world: World) -> None:
    picture = "data:image/png;base64,cGljdHVyZS1tYXJrZXI="
    take(world.traces, request("r1", f"See ![this]({picture}) please", f'{{"url": "{picture}"}}'))
    (trace,) = _all(world)
    assert trace.question == "See ![this]([FILE]) please"
    assert trace.answer.text == '{"url": "[FILE]"}'


# Consent


def test_who_said_yes_is_on_every_trace(world: World) -> None:
    take(world.traces, request("r1"), request("r2", agent_id=OPEN_AGENT, consent=None))
    take(world.traces, request("r3", agent_id=OPEN_AGENT))
    found = {trace.agent_id: set[ConsentBasis]() for trace in world.traces.list_traces().items}
    for trace in world.traces.list_traces().items:
        found[trace.agent_id].add(trace.consent)
    assert found == {
        AGENT: {ConsentBasis.REQUEST},
        OPEN_AGENT: {ConsentBasis.AGENT, ConsentBasis.REQUEST},
    }


def test_without_a_yes_the_text_does_not_even_reach_the_clean_up(world: World) -> None:
    take(world.traces, request("r1", MARKED, consent=None))
    assert world.cleaner.seen == []
    assert left_out(world) == {LeftOut.NO_CONSENT: 1}


def test_capture_is_off_until_a_person_switches_it_on() -> None:
    world = World()
    world.add_agent(AGENT)
    assert world.traces.capture_rules() == {}
    assert world.traces.why_none(PROJECT) == OFF
    take(world.traces, request("r1"))
    assert world.traces.counts().stored == 0


def test_a_person_takes_the_yes_back(world: World) -> None:
    take(
        world.traces,
        request("r1", user_digest="ada"),
        request("r2", user_digest="ada", conversation_digest="c1"),
        request("r3", user_digest="grace"),
        request("r4", user_digest="ada", agent_id=OPEN_AGENT),
    )
    # The request that says so is not stored either, nor one of the same moment.
    take(
        world.traces,
        request("r5", user_digest="ada", consent=ConsentSign.WITHDRAWN),
        request("r6", user_digest="ada"),
    )
    left = world.traces.list_traces().items
    assert sorted(trace.agent_id for trace in left) == [AGENT, OPEN_AGENT]
    assert "traces.withdrawn" in world.actions()
    # A new yes after that counts again.
    take(world.traces, request("r7", user_digest="ada"))
    assert world.traces.counts().stored == 3


def test_a_yes_can_be_taken_back_after_capture_was_switched_off(world: World) -> None:
    take(world.traces, request("r1", user_digest="ada"))
    world.traces.change_capture(AGENT, choice := world.traces.agents(PROJECT)[0].choice)
    assert choice.is_on
    world.traces.take(
        Delivery(withdrawals=[Withdrawal(agent_id=AGENT, project_id=PROJECT, user_digest="ada")])
    )
    assert world.traces.counts().stored == 0


def test_a_withdrawal_without_a_person_deletes_nothing(world: World) -> None:
    take(world.traces, request("r1"))
    world.traces.take(Delivery(withdrawals=[Withdrawal(agent_id=AGENT, project_id=PROJECT)]))
    assert world.traces.counts().stored == 1


# The clean-up of personal data


def test_when_the_clean_up_is_down_capture_stops_and_goes_on_later(world: World) -> None:
    world.cleaner.fails_for = ""
    take(world.traces, request("r1"), request("r2"))
    assert world.traces.capture_rules() == {}
    assert world.traces.why_none(PROJECT) == STOPPED
    assert left_out(world) == {LeftOut.CLEANING_FAILED: 2}
    assert world.actions().count("traces.capture_stopped") == 1
    calls = len(world.cleaner.seen)
    take(world.traces, request("r3"))
    assert len(world.cleaner.seen) == calls, "nothing is tried until it works again"

    world.traces.capture.try_again()
    assert world.traces.capture_rules() == {}
    world.cleaner.fails_for = None
    world.traces.capture.try_again()
    assert set(world.traces.capture_rules()) == {AGENT, OPEN_AGENT}
    assert world.traces.why_none(PROJECT) is None
    assert world.actions().count("traces.capture_resumed") == 1
    changes = [topic for topic, _ in world.published if topic == TOPIC_CAPTURE_CHANGED]
    assert len(changes) == 4, "two agents switched on, stopped, resumed"
    take(world.traces, request("r4"))
    assert world.traces.counts().stored == 1


def test_one_bad_request_does_not_stop_the_others(world: World) -> None:
    world.cleaner.fails_for = "strange"
    take(world.traces, request("r1", "a strange one"), request("r2"))
    assert world.traces.counts().stored == 1
    assert left_out(world) == {LeftOut.CLEANING_FAILED: 1}
    assert set(world.traces.capture_rules()) == {AGENT, OPEN_AGENT}


def test_a_clean_up_that_is_missing_captures_nothing(world: World) -> None:
    world.cleaner.trouble = "It is not there yet."
    assert world.traces.capture_rules() == {}
    assert world.traces.why_none(PROJECT) == "It is not there yet."
    take(world.traces, request("r1"))
    assert left_out(world) == {LeftOut.CLEANING_FAILED: 1}
    assert world.traces.counts().stored == 0


def test_a_clean_up_that_does_nothing_counts_as_broken(world: World) -> None:
    class Asleep(type(world.cleaner)):  # type: ignore[misc]
        def clean(self, project_id: str, texts: Any) -> Any:
            if "\x1e" in texts[0]:
                raise ValueError
            return world.cleaner.clean(project_id, texts).__class__(tuple(texts))

    object.__setattr__(world.ports, "cleaner", Asleep())
    take(world.traces, request("r1"))
    assert world.traces.capture_rules() == {}


def test_what_the_rules_hold_back_is_not_stored(world: World) -> None:
    world.cleaner.hold_for = ("health",)
    take(world.traces, request("r1"))
    assert left_out(world) == {LeftOut.HELD_BACK: 1}


LONG = "un texto que la aplicación no puede comprobar porque no conoce este idioma " * 3


@pytest.mark.parametrize(
    ("languages", "allows", "question", "is_stored"),
    [
        (("xx",), False, "short", False),
        (("xx",), True, LONG, True),
        (("und",), False, "OK, thanks", True),
        (("und",), False, LONG, False),
    ],
)
def test_a_language_that_the_app_cannot_check(
    world: World, languages: tuple[str, ...], allows: bool, question: str, is_stored: bool
) -> None:
    world.cleaner.languages, world.cleaner.allows = languages, allows
    take(world.traces, request("r1", question))
    assert world.traces.counts().stored == is_stored
    if is_stored:
        [trace] = world.traces.list_traces().items
        assert not world.traces.reading.row(trace.id).language_known
    else:
        assert left_out(world) == {LeftOut.LANGUAGE_NOT_CHECKED: 1}


# States, conversations, twice


def test_a_long_answer_that_was_cut_is_not_complete(world: World) -> None:
    take(world.traces, request("r1", finish_reason="length"))
    [trace] = world.traces.list_traces().items
    assert trace.state is AnswerState.CUT_OFF


def test_a_conversation_without_an_id_stays_together(world: World) -> None:
    first = [{"role": "system", "content": "It is 9:00"}, {"role": "user", "content": "One?"}]
    answer = {"role": "assistant", "content": "One."}
    second = [
        {"role": "system", "content": "It is 9:01"},
        *first[1:],
        answer,
        {"role": "user", "content": "Two?"},
    ]
    third = [*second, {"role": "assistant", "content": "Two."}, {"role": "user", "content": "3?"}]
    take(
        world.traces,
        request("r2", request={"messages": second}, at=START + timedelta(seconds=9), answer="Two."),
        request("r1", request={"messages": first}, answer="One."),
        request("r9", "One?", "One.", user_digest="somebody else"),
    )
    take(world.traces, request("r3", request={"messages": third}, at=START + timedelta(minutes=1)))
    talks: dict[str, int] = {}
    for trace in world.traces.list_traces().items:
        talks[trace.conversation_id] = talks.get(trace.conversation_id, 0) + 1
    assert sorted(talks.values()) == [1, 3]


def test_what_was_stored_is_in_the_log(world: World) -> None:
    refused = NotGiven(
        agent_id=AGENT, project_id=PROJECT, reason=LeftOut.TOO_LARGE, at=START, count=4
    )
    world.traces.take(Delivery(requests=[request("r1"), request("r2")], not_given=[refused]))
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.project_id) == ("traces.stored", PROJECT)
    assert dict(entry.details) == {"stored_count": 2, "too_large_count": 4}
    assert (TOPIC_TRACES_STORED, {"project_id": PROJECT, "count": 2}) in world.published


def test_an_empty_delivery_writes_nothing(world: World) -> None:
    before = len(world.security.audit.entries)
    world.traces.take(Delivery())
    take(world.traces, request("r1"))
    take(world.traces, request("r1"))  # the gateway did not hear that it had arrived
    assert len(world.security.audit.entries) == before + 1


# Time


def test_the_shorter_time_counts(world: World) -> None:
    take(world.traces, request("r1", keep_days=3), request("r2", "Two", keep_days=300))
    days = {trace.question: (trace.keep_until - START).days for trace in _all(world)}
    assert sorted(days.values()) == [3, 30]


def test_what_is_older_than_its_time_is_not_stored(world: World) -> None:
    take(world.traces, request("r1", keep_days=0))
    take(world.traces, request("r2", at=START - timedelta(days=31)))
    assert left_out(world) == {LeftOut.TIME_IS_OVER: 2}


def _all(world: World) -> Any:
    return world.traces.list_traces(TraceFilter()).items
