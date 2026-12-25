"""The simple rules for two answers that say the same."""

from __future__ import annotations

import pytest
from nx_engine.contracts.datasets import Message, ToolCall
from nx_engine.modules.datasets.answers import length_of, only_adds, text_of, why_same


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        ("The limit is 30 days.", "The limit is 30 days. "),
        ("The limit is 30 days.", "- the **LIMIT** is\n- 30 days"),
        ("# Limit\nIt is 1,000 euros.", "Limit: it is 1.000 Euros"),
        ("1. Sign it.\n2. Send it.", "Sign it. Send it."),
        ("It takes ten days.\n\nIt takes ten days.", "It takes ten days."),
        ("領収書は三十日以内に提出します。", "領収書は、三十日以内に提出します"),
        ("| Step | Who |\n|---|---|\n| Sign | Kim |", "Step: who. Sign: Kim."),
    ],
)
def test_another_layout_and_repetitions_teach_nothing(better: str, worse: str) -> None:
    assert why_same(better, worse) is not None
    assert why_same(worse, better) is not None


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        ("The limit is 30 days.", "The limit is 40 days."),
        ("Pay first, then sign.", "Sign first, then pay."),
        ("Fill in the form, then sign it.", "Fill in the form."),
        # A sign can be the whole difference.
        ("Claims > 5,000 euros need two signatures.", "Claims < 5,000 euros need two signatures."),
        ("The limit is 5 €.", "The limit is 5 $."),
        ("Store it at -5 degrees.", "Store it at 5 degrees."),
        ("It costs 5%.", "It costs 5."),
        # The number at the start of a line is a date, and no list.
        ("5. December is the last day.", "6. December is the last day."),
        # A short step that has to be done twice.
        ("Press A. Press B. Press A.", "Press A. Press B."),
        ("```\nx[0] = y\n```", "```\nx(0) = y\n```"),
        ("👍", "👎"),
    ],
)
def test_a_difference_in_meaning_is_never_called_the_same(better: str, worse: str) -> None:
    assert why_same(better, worse) is None
    assert why_same(worse, better) is None


def test_an_answer_that_only_adds_words_is_seen() -> None:
    short = "Staff book trains in second class."
    assert only_adds(f"Good question. {short} Ask again at any time.", short)
    assert only_adds("Call us.", "Call us, and then sign it.")
    assert not only_adds("Staff book trains in first class.", short)


def test_the_length_does_not_count_spaces_and_the_text_has_the_calls_of_tools() -> None:
    assert length_of("a b\n\nc") == 3
    call = ToolCall(id="1", name="look_up", arguments='{"claim": 7}')
    answer = (Message(role="assistant", content="Wait.", tool_calls=(call,)),)
    assert text_of(answer) == 'Wait.\nlook_up {"claim": 7}'
