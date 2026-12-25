"""Each case is used once: for training or for testing (TRC-6). ALL DATA IS MADE UP."""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select

from nx_engine.contracts.traces import (
    CaseSide,
    CaseTakenError,
    Delivery,
    TraceFilter,
    TraceNotFoundError,
    TracesError,
    Withdrawal,
)
from nx_engine.modules.traces.alike import (
    are_copies,
    mark,
    prompts_of_requests,
    texts_to_compare,
)
from nx_engine.modules.traces.cases import CaseNotFoundError, CaseUsedError, NotComparedError
from nx_engine.modules.traces.models import (
    Base,
    ConversationRow,
    SaidRow,
    TextBandRow,
    TextRow,
    TraceRow,
)
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    CAR,
    MINUTE,
    PROJECT,
    ROOF,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.standins import World

FREE, TRAINING, TESTING, KEPT_OUT = CaseSide


@pytest.fixture
def world() -> World:
    return World.with_agents()


def ask(world: World, name: str, *said: str, at: int = 0, talk: str | None = None) -> str:
    """Stores a request of a talk, with everything that was said before. Gives its trace."""
    messages: list[Mapping[str, str]] = []
    for text in said:
        messages += [{"role": "user", "content": text}, {"role": "assistant", "content": "Yes."}]
    take(
        world.traces,
        request(
            name,
            request={"model": "auto", "messages": messages[:-1]},
            conversation_digest=talk or name,
            at=START + at * MINUTE,
        ),
    )
    newest = world.traces.list_traces().items
    return next(it.id for it in newest if it.at == START + at * MINUTE)


def side_of(world: World, trace_id: str) -> CaseSide:
    return world.traces.get_trace(trace_id).side


def case_of(world: World, trace_id: str) -> str:
    return world.traces.get_trace(trace_id).conversation_id


def rows(world: World, table: type[Base]) -> int:
    with world.ports.read_session() as session:
        return len(session.scalars(select(table)).all())


# What is a near copy


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (ROOF, f"  {ROOF.upper()}!! ", True),
        (ROOF, f"Please tell me: {ROOF}", False),
        (
            "My roof was damaged by a storm last night. What does the insurance pay for it?",
            "Hi! My roof was damaged by a storm last night. What does the insurance pay for it?",
            True,
        ),
        (
            "Which papers do I need when I want to report a water damage claim today?",
            "Which papers do I need when I want to report a fire damage claim today?",
            False,
        ),
        (
            "What is the limit of my contract for damage of more than 1,000 euros in a year?",
            "What is the limit of my contract for damage of more than 5,000 euros in a year?",
            False,
        ),
        (
            "雨漏りで天井が壊れた場合、保険はいくら支払いますか。教えてください",
            "雨漏りで天井が壊れた場合、保険はいくら支払いますか。教えてくださいね。",
            True,
        ),
        ("", "", True),
    ],
)
def test_near_copies(first: str, second: str, expected: bool) -> None:
    a, b = mark(PROJECT, first), mark(PROJECT, second)
    assert are_copies(a, b) is are_copies(b, a) is expected
    if expected:
        assert set(a.bands()) & set(b.bands()), "the database finds the pair"


def test_what_of_a_talk_is_compared() -> None:
    assert texts_to_compare([]) == []
    assert texts_to_compare(["Hello"]) == ["Hello"]
    assert texts_to_compare(["Hello", "Hello\nThanks"]) == ["Hello\nThanks"]
    assert texts_to_compare(["Hello", f"Hello\n{ROOF}", f"Hello\n{ROOF}\nThanks"]) == [
        f"Hello\n{ROOF}",
        f"Hello\n{ROOF}\nThanks",
    ], "a short beginning says nothing"
    many = [f"{ROOF} {'word ' * number}" for number in range(40)]
    assert texts_to_compare(many) == [*many[:12], many[-1]]


def test_an_agent_that_sends_only_the_newest_message() -> None:
    assert prompts_of_requests([["One"], ["Two"], ["Three"]]) == [
        "One",
        "One\nTwo",
        "One\nTwo\nThree",
    ]
    assert prompts_of_requests([["One"], ["One", "Two"], ["One", "Two", "Three"]]) == [
        "One",
        "One\nTwo",
        "One\nTwo\nThree",
    ]


# One side for a whole talk and its copies


def test_a_long_talk_has_one_side(world: World) -> None:
    """The good and the bad turns of a talk are never split."""
    first = ask(world, "r1", ROOF, talk="talk")
    second = ask(world, "r2", ROOF, "And the gutter?", talk="talk", at=1)
    world.traces.use_for([second], TRAINING, used_by="dataset 1")
    third = ask(world, "r3", ROOF, "And the gutter?", "And the garage?", talk="talk", at=2)
    assert [side_of(world, it) for it in (first, second, third)] == [TRAINING] * 3
    with pytest.raises(CaseTakenError):
        world.traces.use_for([third], TESTING, used_by="test set 1")


def test_copies_that_come_later_follow_the_first(world: World) -> None:
    roof, car = ask(world, "r1", ROOF), ask(world, "r2", CAR, at=1)
    world.traces.use_for([roof], TESTING, used_by="test set 1")
    world.traces.use_for([car], TRAINING, used_by="dataset 1")
    ask(world, "r3", f"Hello! {ROOF}", talk="later", at=2)
    later = ask(world, "r4", f"Hello! {ROOF}", "Thanks", talk="later", at=3)
    assert side_of(world, later) is FREE, "it was not compared yet"
    with pytest.raises(CaseTakenError):
        world.traces.use_for([later], TRAINING, used_by="dataset 1")
    assert side_of(world, later) is TESTING
    assert world.actions()[-1] == "traces.cases_followed"
    group = world.traces.cases.group_of(case_of(world, later))
    assert (group.row.side_by, group.row.used_at, group.copies) == (None, None, 1)
    assert group.is_used, "the first of them was used"


def test_a_greeting_ties_nothing(world: World) -> None:
    hello = ask(world, "r1", "Hello")
    roof = ask(world, "r2", "Hello", ROOF, at=1)
    car = ask(world, "r3", "Hello", CAR, at=2)
    again = ask(world, "r4", "hello!", at=3)
    world.traces.use_for([roof], TESTING, used_by="test set 1")
    world.traces.use_for([car], TRAINING, used_by="dataset 1")
    assert (side_of(world, hello), side_of(world, again)) == (FREE, FREE)
    world.traces.use_for([hello], TRAINING, used_by="dataset 1")
    assert side_of(world, again) is TRAINING


def test_a_talk_that_grows_into_another_question(world: World) -> None:
    """It was compared as "Hello" first, and was a copy of every other "Hello"."""
    ask(world, "r1", "Hello", talk="one")
    other = ask(world, "r2", "Hello", talk="two", at=1)
    world.traces.cases.compare_new()
    ask(world, "r3", "Hello", ROOF, talk="one", at=2)
    world.traces.use_for([other], TESTING, used_by="test set 1")
    assert world.traces.cases.numbers(PROJECT).here == {FREE: 1, TESTING: 1}


def test_a_talk_that_is_like_both_sides_is_kept_out(world: World) -> None:
    roof, car = ask(world, "r1", ROOF), ask(world, "r2", CAR, at=1)
    world.traces.use_for([roof], TESTING, used_by="test set 1")
    world.traces.use_for([car], TRAINING, used_by="dataset 1")
    # Somebody edits the question, and sends both in one talk.
    both = ask(world, "r3", ROOF, talk="both", at=2)
    ask(world, "r4", CAR, talk="both", at=3)
    take(
        world.traces,
        request(
            "r5",
            request={"messages": _history(CAR, "Thanks")},
            conversation_digest="both",
            at=START + 4 * MINUTE,
        ),
    )
    for side in (TRAINING, TESTING):
        with pytest.raises(CaseTakenError):
            world.traces.use_for([both], side, used_by="either")
    assert side_of(world, both) is KEPT_OUT
    with pytest.raises(CaseUsedError):
        world.traces.cases.change(PROJECT, case_of(world, both), TRAINING, "I want it.")
    assert (side_of(world, roof), side_of(world, car)) == (TESTING, TRAINING)


@pytest.mark.parametrize("is_deleted", [False, True])
def test_a_used_talk_that_gets_like_the_other_side(world: World, is_deleted: bool) -> None:
    """What it was used for stays taken, and nothing more of it can be used."""
    roof = ask(world, "r1", ROOF, talk="roof")
    car = ask(world, "r2", CAR, at=1)
    world.traces.use_for([roof], TRAINING, used_by="dataset 1")
    world.traces.use_for([car], TESTING, used_by="test set 1")
    grown = {"model": "auto", "messages": _history(CAR, "Thanks")}
    take(
        world.traces,
        request("r3", request=grown, conversation_digest="roof", at=START + 2 * MINUTE),
    )
    for side in (TRAINING, TESTING):
        with pytest.raises(CaseTakenError):
            world.traces.use_for([roof], side, used_by="either")
    row = world.traces.cases.group_of(case_of(world, roof)).row
    assert (row.side, row.used_for) == (KEPT_OUT, TRAINING)
    if is_deleted:
        withdrawal = Withdrawal(agent_id=AGENT, project_id=PROJECT, conversation_digest="roof")
        world.traces.take(Delivery(withdrawals=[withdrawal]))
    again = ask(world, "r6", ROOF, at=5)
    with pytest.raises(CaseTakenError):
        world.traces.use_for([again], TESTING, used_by="test set 1")


def _history(*said: str) -> list[dict[str, str]]:
    messages = []
    for text in said:
        messages += [{"role": "user", "content": text}, {"role": "assistant", "content": "Yes."}]
    return messages[:-1]


def test_copies_in_another_project_are_other_cases(world: World) -> None:
    world.add_agent("agent-3", "project-2")
    world.switch_on("agent-3", needs_yes=False, reason="A test team that agreed. Made up.")
    here = ask(world, "r1", ROOF)
    take(
        world.traces,
        request("r2", ROOF, agent_id="agent-3", project_id="project-2", at=START + MINUTE),
    )
    there = world.traces.list_traces(TraceFilter(project_id="project-2")).items[0].id
    world.traces.use_for([here], TESTING, used_by="test set 1")
    world.traces.use_for([there], TRAINING, used_by="dataset 1")
    with pytest.raises(CaseNotFoundError):
        world.traces.cases.assign(PROJECT, [case_of(world, there)], TESTING)


# People decide


def test_a_person_gives_cases_a_side(world: World) -> None:
    roof, again, car = (
        ask(world, "r1", ROOF),
        ask(world, "r2", ROOF.lower(), at=1),
        ask(world, "r3", CAR, at=2),
    )
    cases = world.traces.cases
    done = cases.assign(PROJECT, [case_of(world, roof)], TESTING)
    assert (done.assigned, done.copies, done.already, done.taken) == (1, 1, 0, 0)
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.details["near_copy_count"]) == ("traces.cases_assigned", 1)
    done = cases.assign(PROJECT, [case_of(world, it) for it in (roof, again, car)], TRAINING)
    assert (done.assigned, done.copies, done.already, done.taken) == (1, 0, 0, 2)
    assert [side_of(world, it) for it in (roof, again, car)] == [TESTING, TESTING, TRAINING]
    assert cases.numbers(PROJECT).by_agent == {AGENT: {TESTING: 2, TRAINING: 1}}
    with pytest.raises(CaseNotFoundError):
        cases.assign(PROJECT, ["not-there"], TRAINING)


def test_a_side_changes_only_before_it_was_used(world: World) -> None:
    roof, again = ask(world, "r1", ROOF), ask(world, "r2", ROOF.lower(), at=1)
    cases, case_id = world.traces.cases, case_of(world, roof)
    cases.assign(PROJECT, [case_id], TESTING)
    with pytest.raises(TracesError, match="no reason"):
        cases.change(PROJECT, case_id, TRAINING, "  ")
    assert cases.change(PROJECT, case_id, TRAINING, "Testing has enough of them.") == 2
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.details["old_side"], entry.details["new_side"]) == (
        "traces.case_changed",
        "testing",
        "training",
    )
    assert entry.details["reason"] == "Testing has enough of them."
    assert (side_of(world, roof), side_of(world, again)) == (TRAINING, TRAINING)
    assert cases.change(PROJECT, case_id, FREE, "A mistake.") == 2
    assert cases.change(PROJECT, case_id, FREE, "A mistake.") == 0

    world.traces.use_for([again], TRAINING, used_by="dataset 1")
    for side in (TESTING, FREE):
        with pytest.raises(CaseUsedError, match="near copy"):
            cases.change(PROJECT, case_id, side, "Another try.")
    assert cases.numbers(PROJECT).used == {TRAINING: 1}


def test_two_at_the_same_time_get_one_side(world: World) -> None:
    traces = [ask(world, f"r{at}", ROOF + "!" * at, at=at) for at in range(8)]

    def use(place: int) -> CaseSide | None:
        side = TRAINING if place % 2 else TESTING
        try:
            world.traces.use_for([traces[place]], side, used_by="something")
        except CaseTakenError:
            return None
        return side

    with ThreadPoolExecutor(8) as pool:
        won = list(pool.map(use, range(8)))
    assert len({side for side in won if side is not None}) == 1
    assert won.count(None) == 4


# Traces go


def test_the_side_stays_without_the_text(world: World) -> None:
    user = "user-1"
    take(world.traces, request("r1", ROOF, user_digest=user, conversation_digest="talk"))
    [trace] = world.traces.list_traces().items
    world.traces.use_for([trace.id], TESTING, used_by="test set 1")
    world.traces.take(
        Delivery(withdrawals=[Withdrawal(agent_id=AGENT, project_id=PROJECT, user_digest=user)])
    )
    assert rows(world, TraceRow) == 0
    numbers = world.traces.cases.numbers(PROJECT)
    assert (numbers.here, numbers.gone, numbers.used) == ({}, {TESTING: 1}, {TESTING: 1})
    with world.ports.read_session() as session:
        for table in (ConversationRow, SaidRow, TextRow, TextBandRow):
            for row in session.execute(select(table.__table__)):
                assert "roof" not in str(row).casefold()
    again = ask(world, "r2", ROOF, at=1)
    with pytest.raises(CaseTakenError):
        world.traces.use_for([again], TRAINING, used_by="dataset 1")


def test_nothing_stays_of_a_free_case(world: World) -> None:
    kept, gone = ask(world, "r1", ROOF), ask(world, "r2", f"Hello! {ROOF}", at=1)
    world.traces.cases.compare_new()
    assert (rows(world, SaidRow), rows(world, TextRow), rows(world, TextBandRow)) == (2, 2, 32)
    world.traces.delete_trace(gone)
    assert (rows(world, SaidRow), rows(world, TextRow), rows(world, TextBandRow)) == (1, 1, 16)
    world.traces.delete_trace(kept)
    for table in (ConversationRow, SaidRow, TextRow, TextBandRow):
        assert rows(world, table) == 0


def test_nobody_waits_for_a_large_import(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    roof = ask(world, "r1", ROOF)
    monkeypatch.setattr("nx_engine.modules.traces.cases.MOST_TO_WAIT_FOR", 0)
    with pytest.raises(NotComparedError, match="1 new case"):
        world.traces.cases.assign(PROJECT, [case_of(world, roof)], TESTING)
    assert world.traces.cases.compare_new() == 1
    assert world.traces.cases.assign(PROJECT, [case_of(world, roof)], TESTING).assigned == 1


def test_a_deleted_project_leaves_nothing(world: World) -> None:
    world.traces.use_for([ask(world, "r1", ROOF)], TESTING, used_by="test set 1")
    world.traces.of_a_project.delete_project(PROJECT)
    for table in (ConversationRow, SaidRow, TextRow, TextBandRow):
        assert rows(world, table) == 0


def test_a_trace_that_is_gone_cannot_be_used(world: World) -> None:
    trace = ask(world, "r1", ROOF)
    world.time += timedelta(days=60)
    with pytest.raises(TraceNotFoundError):
        world.traces.use_for([trace], TRAINING, used_by="dataset 1")


# Every way to use a case twice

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
#: Asking and using come often, because only they can go wrong together.
KINDS = ["ask"] * 4 + ["use"] * 4 + ["ask_on"] * 2 + ["assign", "change", "delete", "withdraw"]
type Talk = list[tuple[str, ...]]
"""What the user had said at each request."""


def _same(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    """Judged by the words, and not by the code that is tested."""
    if len(first) != len(second):
        return False
    a, b = (set(" ".join(it).casefold().replace("!", "").split()) for it in (first, second))
    return a <= b or b <= a


class Chance:
    """Asks, uses, changes and deletes by chance, with a few questions and near copies of them."""

    def __init__(self, world: World, seed: int) -> None:
        self.world = world
        self.random = random.Random(seed)
        self.questions = [
            " ".join(["Please explain what I have to do about my", *some, "today", f"{seed}"])
            for some in (self.random.sample(WORDS, 5) for _ in range(3))
        ]
        self.seed = seed
        self.at = 0
        self.talks: dict[str, Talk] = {}
        self.talk_of: dict[str, str] = {}
        self.used: dict[CaseSide, list[tuple[str, ...]]] = {TRAINING: [], TESTING: []}
        self.done: list[str] = []

    def step(self) -> None:
        kind, side = self.random.choice(KINDS), self.random.choice([TRAINING, TESTING])
        there = [it for it in self.talk_of if self._is_there(it)]
        if kind == "ask" or not there:
            self.at += 1
            self.ask(f"talk-{self.seed}-{self.at}", self.random.random() < 0.8)
            return
        trace_id = self.random.choice(there)
        talk = self.talk_of[trace_id]
        cases = self.world.traces.cases
        self.done.append(f"{kind} {talk} {side}")
        if kind == "ask_on":
            self.ask(talk, self.random.random() < 0.8)
        elif kind == "use":
            if self._works(self.world.traces.use_for, [trace_id], side, used_by="something"):
                self.used[side] += self.talks[talk]
        elif kind == "assign":
            self._works(cases.assign, PROJECT, [case_of(self.world, trace_id)], side)
        elif kind == "change":
            self._works(cases.change, PROJECT, case_of(self.world, trace_id), side, "Made up.")
        elif kind == "delete":
            self.world.traces.delete_trace(trace_id)
        else:
            who = Withdrawal(agent_id=AGENT, project_id=PROJECT, conversation_digest=talk)
            self.world.traces.take(Delivery(withdrawals=[who]))

    def ask(self, talk: str, with_history: bool) -> None:
        before = self.talks.get(talk, [()])[-1]
        hello = "Hello! " if self.random.random() < 0.3 else ""
        text = f"{hello}{self.random.choice(self.questions)}{'!' * self.random.randrange(3)}"
        said = (*before, text)
        # With a pause of a day before the next sequence, so that no two times are the same.
        self.at += 1
        at = self.seed * 60 + self.at
        name = f"r-{self.seed}-{self.at}"
        trace_id = ask(self.world, name, *(said if with_history else said[-1:]), at=at, talk=talk)
        self.talks.setdefault(talk, []).append(said)
        self.talk_of[trace_id] = talk
        self.done.append(f"ask {talk} {said}")

    def _is_there(self, trace_id: str) -> bool:
        try:
            self.world.traces.get_trace(trace_id)
        except TraceNotFoundError:
            return False
        return True

    @staticmethod
    def _works(action: Callable[..., object], *arguments: object, **more: object) -> bool:
        try:
            action(*arguments, **more)
        except TracesError:
            return False
        return True


def test_no_way_leads_to_both_sides(world: World) -> None:
    both_sides = 0
    for seed in range(60):
        chance = Chance(world, seed)
        for _ in range(14):
            chance.step()
        training, testing = chance.used[TRAINING], chance.used[TESTING]
        both_sides += bool(training and testing)
        twice = [(a, b) for a in training for b in testing if _same(a, b)]
        assert not twice, (seed, twice, chance.done)
    assert both_sides > 15, "otherwise this says little"
