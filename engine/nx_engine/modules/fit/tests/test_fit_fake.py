from __future__ import annotations

import pytest

from nx_engine.contracts.fit import Fit, RunBlockedError, RunKind, Verdict
from nx_engine.fakes.fit import BLOCKED_LINE_ID, NEW_LINE_ID, OVERRULED_LINE_ID, FakeFit


def test_the_stand_in_offers_the_whole_contract() -> None:
    assert isinstance(FakeFit(), Fit)
    assert FakeFit().is_sample_data


def test_the_stand_in_remembers_who_asked_for_a_check() -> None:
    fit = FakeFit()
    assert fit.check_again("any-line", because="A base model passes.") is None
    fit.new_answer = fit.latest_verdict("any-line")
    assert fit.check_again("any-line", because="Another one passes.") is fit.new_answer
    assert [why for _, why in fit.checked_again] == ["A base model passes.", "Another one passes."]


def test_five_of_the_seven_verdicts_are_a_no() -> None:
    assert len(Verdict) == 7
    assert sum(verdict.is_no for verdict in Verdict) == 5


def test_a_line_with_a_yes_may_start() -> None:
    decision = FakeFit().may_start("any-line", RunKind.TUNE)
    assert decision.require() is decision


@pytest.mark.parametrize("line_id", [BLOCKED_LINE_ID, NEW_LINE_ID])
def test_a_blocked_line_says_why_and_what_next(line_id: str) -> None:
    with pytest.raises(RunBlockedError) as blocked:
        FakeFit().may_start(line_id, RunKind.TUNE).require()
    assert blocked.value.detail and blocked.value.next_step


def test_an_override_lets_the_run_start_and_is_named() -> None:
    decision = FakeFit().may_start(OVERRULED_LINE_ID, RunKind.DISTIL)
    assert decision.allowed
    assert decision.override_id == "sample-override"
    assert FakeFit().overrides(OVERRULED_LINE_ID)


def test_a_no_names_the_rule_the_number_and_the_next_step() -> None:
    verdict = FakeFit().latest_verdict(BLOCKED_LINE_ID)
    assert verdict is not None and verdict.is_no
    assert verdict.decided_by.value in verdict.decided_by.detail  # type: ignore[operator]
    assert verdict.next_step.text
