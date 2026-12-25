"""Which answers of two teachers do not go together (DST-13). ALL TEXTS HERE ARE MADE UP."""

from __future__ import annotations

import time

import pytest

from nx_engine.modules.distill.contradictions import (
    MOST,
    Contradiction,
    Said,
    alike,
    contradictions,
    differ,
)


def said(place: int, teacher: str, prompt: str, answer: str, sample: int = 0) -> Said:
    return Said(place=place, sample=sample, teacher_id=teacher, prompt=prompt, answer=answer)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("The check takes 10 days.", "The check takes 15 days.", True),
        ("Yes, it is covered.", "No, it is not covered.", True),
        ("Ja, das ist versichert.", "Nein, das ist nicht versichert.", True),
        ("Approve", "Reject", True),
        ("The excess is 1,000.50 euros.", "The excess is 1,000.50 euros.", False),
        ("The excess is 1,000.50 euros.", "The excess is 1,000.55 euros.", True),
        ("It takes 10 days.", "It takes 10 days, and 2 more in winter.", False),
        ("Send the form by post.", "The form has to be sent by post, says the guide.", False),
        ("approve.", "Approve", False),
        ("", "Reject", False),
    ],
)
def test_what_the_rules_see(first: str, second: str, expected: bool) -> None:
    assert differ(first, second) is expected
    assert differ(second, first) is expected


def test_only_two_teachers_and_nearly_the_same_prompt() -> None:
    motor = "How many days does the check of a car claim take?"
    pairs = [
        said(0, "one", motor, "It takes 10 days."),
        said(1, "one", motor + " Please?", "It takes 12 days."),
        said(2, "two", "How many days does a check of a car claim take?", "It takes 15 days."),
        said(3, "two", "Who signs the letter about a boat?", "Reject"),
    ]
    found, count = contradictions(pairs)
    assert count == 2, "the first two are from the same teacher"
    assert found == [
        Contradiction(first=(0, 0), second=(2, 0)),
        Contradiction(first=(1, 0), second=(2, 0)),
    ]


def test_another_number_in_the_prompt_is_another_question() -> None:
    pairs = [
        said(0, "one", "How long does a claim of kind 1 take?", "It takes 10 days."),
        said(1, "two", "How long does a claim of kind 2 take?", "It takes 15 days."),
    ]
    assert contradictions(pairs) == ([], 0)


def test_all_are_counted_and_the_first_are_kept() -> None:
    pairs = [said(n, "one", f"What is rule {n} about?", "It is about 1 thing.") for n in range(150)]
    pairs += [
        said(200 + n, "two", f"What is rule {n} about?", "It is about 2 things.")
        for n in range(150)
    ]
    found, count = contradictions(pairs)
    assert (len(found), count) == (MOST, 150)


@pytest.mark.parametrize("same_words", [True, False])
def test_many_prompts_take_seconds(same_words: bool) -> None:
    """From one template, and with different words. The limit leaves room for a slow computer."""
    names = [f"name{n}" if same_words else f"a{n % 97} b{n % 89} c{n % 83}" for n in range(5000)]
    pairs = [
        said(n, "one" if n % 2 else "two", f"Is the claim of {name} covered by the rules?", "Yes.")
        for n, name in enumerate(names)
    ]
    start = time.monotonic()
    for _ in alike(pairs):
        pass
    assert time.monotonic() - start < 20
