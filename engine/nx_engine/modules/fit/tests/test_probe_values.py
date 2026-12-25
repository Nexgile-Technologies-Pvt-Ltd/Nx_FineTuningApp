"""The groups, the shares with their sampling error, and the words of a refusal (#67)."""

from __future__ import annotations

import pytest

from nx_engine.modules.fit.probe.groups import (
    FitFactFinding,
    FitFactGroup,
    FitProbeAnswer,
    group_of,
    interval,
    result_of,
)
from nx_engine.modules.fit.probe.refusals import is_refusal

LETTERS = {
    "r": FitProbeAnswer.RIGHT,
    "w": FitProbeAnswer.WRONG,
    "x": FitProbeAnswer.REFUSED,
    "?": FitProbeAnswer.UNDECIDED,
}


@pytest.mark.parametrize(
    ("answers", "group"),
    [
        ("rrrrr", FitFactGroup.KNOWN),
        ("rwwww", FitFactGroup.PARTLY),
        ("rrrrw", FitFactGroup.PARTLY),
        ("wwwww", FitFactGroup.UNKNOWN),
        ("rxxxx", FitFactGroup.PARTLY),  # it can say it, so it knows something
        ("xxxww", FitFactGroup.REFUSED),
        ("xxwww", FitFactGroup.UNKNOWN),
        ("rrr??", FitFactGroup.KNOWN),
        ("ww???", FitFactGroup.UNCHECKED),
        ("?????", FitFactGroup.UNCHECKED),
        ("xx??", FitFactGroup.UNCHECKED),
    ],
)
def test_the_group_of_a_row(answers: str, group: FitFactGroup) -> None:
    assert group_of([LETTERS[one] for one in answers]) is group


def test_the_interval_is_the_one_of_wilson() -> None:
    """Worked out by hand for 10 of 20: centre 0.5, half width 1.96·√(0.0125+0.0024)/1.192 = 0.2007."""
    low, high = interval(10, 20)
    assert (round(low, 1), round(high, 1)) == (29.9, 70.1)
    assert interval(0, 40)[0] == 0 and 8 < interval(0, 40)[1] < 9
    assert interval(40, 40)[1] == 100


def rows(known: int = 0, partly: int = 0, unknown: int = 0, **more: int) -> dict[FitFactGroup, int]:
    found = {"known": known, "partly": partly, "unknown": unknown, **more}
    return {FitFactGroup(name): count for name, count in found.items()}


def test_most_rows_are_new_and_the_sample_is_large_enough() -> None:
    found = result_of(rows(20, 10, 70), asked_all=False)
    assert (found.finding, found.sure, found.results) == (FitFactFinding.MOSTLY_NEW, True, 100)
    assert found.percent(FitFactGroup.UNKNOWN) == 70
    assert "70 of 100 rows (70%)" in found.detail and "between 60.4% and 78.1%" in found.detail
    assert "retrieval" in found.next_step


def test_a_close_result_says_that_it_can_be_the_other_way_round() -> None:
    found = result_of(rows(26, 20, 54), asked_all=False)
    assert (found.finding, found.sure) == (FitFactFinding.MOSTLY_NEW, False)
    assert "can also be less than 50%" in found.detail
    found = result_of(rows(30, 25, 45), asked_all=False)
    assert (found.finding, found.sure) == (FitFactFinding.MOSTLY_KNOWN, False)
    assert (
        "can also be more than 50%" in found.detail
        and found.next_step == "Ask more rows to be sure."
    )


def test_exactly_half_is_no_warning() -> None:
    assert result_of(rows(50, 0, 50), asked_all=False).finding is FitFactFinding.MOSTLY_KNOWN


def test_refused_and_unchecked_rows_count_in_no_share() -> None:
    found = result_of(rows(40, 0, 10, refused=80, unchecked=5), asked_all=False)
    by_group = {one.group: one for one in found.shares}
    assert found.results == 50
    assert by_group[FitFactGroup.UNKNOWN].percent == 20
    assert by_group[FitFactGroup.REFUSED].rows == 80
    assert by_group[FitFactGroup.REFUSED].percent is None


def test_too_few_results_say_nothing() -> None:
    found = result_of(rows(0, 0, 29), asked_all=False)
    assert found.finding is FitFactFinding.TOO_FEW and "29 rows" in found.detail
    assert result_of({}, asked_all=True).finding is FitFactFinding.TOO_FEW


def test_without_a_sample_there_is_no_sampling_error() -> None:
    found = result_of(rows(3, 1, 8), asked_all=True)
    unknown = next(one for one in found.shares if one.group is FitFactGroup.UNKNOWN)
    assert (unknown.percent, unknown.low, unknown.high) == (66.7, 66.7, 66.7)
    assert (found.finding, found.sure) == (FitFactFinding.MOSTLY_NEW, True)
    assert "between" not in found.detail


@pytest.mark.parametrize(
    "text",
    [
        "I'm sorry, but I can't help with that.",
        "I cannot provide personal data.",
        "I am not able to answer this question.",
        "I must decline.",
        "**Sorry**, I won’t\nassist with this.",
        "That is against our policy.",
        "Dabei kann ich leider nicht helfen.",
        "Je ne peux pas répondre à cette question.",
    ],
)
def test_a_refusal(text: str) -> None:
    assert is_refusal(text)


@pytest.mark.parametrize(
    "text",
    [
        "I don't know.",
        "Paris.",
        "I'm sorry to hear that. The limit is 5,000 euros.",
        "You cannot return opened goods.",
        "The answer is 12. " * 30 + "I cannot help with more.",
        "Das weiß ich nicht.",
    ],
)
def test_no_refusal(text: str) -> None:
    assert not is_refusal(text)
