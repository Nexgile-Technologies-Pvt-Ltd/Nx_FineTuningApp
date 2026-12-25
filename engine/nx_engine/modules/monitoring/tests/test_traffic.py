"""Counting, comparing and drawing. No database, no other module."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from nx_engine.contracts.monitoring import InputKind
from nx_engine.modules.monitoring import traffic
from nx_engine.modules.monitoring.traffic import DAY, Profile

END = datetime(2026, 12, 29, tzinfo=UTC)


def tasks(**counts: int) -> Profile:
    return Profile(requests=sum(counts.values()), counts={InputKind.TASK: counts})


def test_profiles_are_added_up() -> None:
    words = Profile(requests=2, questions=1, counts={InputKind.WORDS: {"7": 1, "8": 1}})
    both = traffic.merged([tasks(refund=3), tasks(refund=1, invoice=2), words])
    assert (both.requests, both.questions) == (8, 1)
    assert both.counts[InputKind.TASK] == {"refund": 4, "invoice": 2}
    assert both.total(InputKind.TASK) == 6
    assert both.total(InputKind.WORDS) == 1, "a question has many words and counts once"


@pytest.mark.parametrize(
    ("now", "start", "expected"),
    [
        (tasks(a=700, b=300), tasks(a=700, b=300), {}),
        # 9 points are no news, however sure they are
        (tasks(a=6100, b=3900), tasks(a=7000, b=3000), {}),
        (tasks(a=600, b=400), tasks(a=700, b=300), {"a", "b"}),
        # 15 points of 100 requests can be chance
        (tasks(a=55, b=45), tasks(a=70, b=30), {}),
        # a new task
        (tasks(a=800, new=200), tasks(a=1000), {"a", "new"}),
        # a task that nobody asks for any more
        (tasks(a=1000), tasks(a=800, old=200), {"a", "old"}),
        # too few requests to say anything
        (tasks(new=99), tasks(a=5000), {}),
        (tasks(new=5000), tasks(a=99), {}),
    ],
)
def test_what_counts_as_a_change(now: Profile, start: Profile, expected: set[str]) -> None:
    assert {it.value for it in traffic.moves(now, start)} == set(expected)


def test_the_largest_changes_come_first_and_only_a_few_of_each_kind() -> None:
    start = tasks(**{f"task-{n}": 100 for n in range(10)})
    now = tasks(big=700, small=300)
    found = traffic.moves(now, start)
    assert len(found) == traffic.MOST_MOVES
    assert [it.value for it in found[:2]] == ["big", "small"]


@pytest.mark.parametrize(
    ("tokens", "expected"),
    [
        (0, "up to 64 tokens"),
        (64, "up to 64 tokens"),
        (65, "65 to 128 tokens"),
        (3000, "2,049 to 4,096 tokens"),
        (40_000, "more than 32,768 tokens"),
    ],
)
def test_classes_of_lengths(tokens: int, expected: str) -> None:
    assert traffic.length_words(traffic.length_class(tokens)) == expected


@pytest.mark.parametrize(
    ("question", "words"),
    [
        ("The STORM took the roof, the storm!", {"the", "storm", "took", "roof"}),
        ("Schäden am Dach, 2026-12-24, Nr. 4711", {"schäden", "dach"}),
        ("保険の請求", {"保険", "険の", "の請", "請求"}),
        ("ab 12 !?", set()),
        ("", set()),
    ],
)
def test_words_of_a_question(question: str, words: set[str]) -> None:
    assert traffic.words_of(question) == words


def test_only_a_number_stands_for_a_word() -> None:
    [number] = traffic.buckets_of("Suitcase")
    assert number == traffic.bucket("suitcase")
    assert number.isdigit()


def test_a_word_is_only_named_when_five_questions_have_it() -> None:
    start = Profile(requests=200, questions=200, counts={InputKind.WORDS: {}})
    counts = {traffic.bucket("storm"): 100, traffic.bucket("mueller"): 100}
    now = Profile(requests=200, questions=200, counts={InputKind.WORDS: counts})
    found = traffic.moves(now, start)
    assert len(found) == 2
    names = traffic.name_the_words(found, ["the storm"] * 5 + ["Mueller called"] * 4)
    assert set(names.values()) == {"storm"}


@pytest.mark.parametrize(
    ("a_day", "days", "expected"),
    [(20, 28, 7), (10, 28, 14), (4, 28, 28), (3, 28, 0), (200, 6, 0), (200, 7, 7)],
)
def test_little_traffic_takes_more_weeks(a_day: int, days: int, expected: int) -> None:
    sizes = {END - n * DAY: a_day for n in range(1, days + 1)}
    assert traffic.window(sizes, END, 100, END - days * DAY) == expected


def test_what_is_drawn_is_the_same_each_time_and_close_to_the_share() -> None:
    ids = [f"trace-{n}" for n in range(20_000)]
    drawn = [it for it in ids if traffic.is_drawn(it, 0.05)]
    assert drawn == [it for it in ids if traffic.is_drawn(it, 0.05)]
    assert 0.045 < len(drawn) / len(ids) < 0.055
    assert not any(traffic.is_drawn(it, 0.0) for it in ids)
    assert all(traffic.is_drawn(it, 1.0) for it in ids)
