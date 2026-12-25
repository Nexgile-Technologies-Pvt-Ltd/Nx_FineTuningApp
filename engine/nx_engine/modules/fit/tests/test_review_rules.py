"""Was an answer right? The rules, the cases and the report, without a workspace (#68).

`fixtures/fit/reviews.json` has made-up cases with the results that a person worked out.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.fit import Verdict
from nx_engine.core.types import Money
from nx_engine.modules.fit.review.cases import CHECK_AFTER, Given, cases_of
from nx_engine.modules.fit.review.report import report
from nx_engine.modules.fit.review.rules import (
    FitReviewBound,
    FitReviewExpected,
    FitReviewGroup,
    FitReviewMeasured,
    FitReviewOutcome,
    FitReviewTest,
    group_of,
    judge,
)

FIXTURE = json.loads(
    (Path(__file__).parents[5] / "fixtures" / "fit" / "reviews.json").read_text("utf-8")
)
CASES: dict[str, dict[str, Any]] = FIXTURE["cases"]
START = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


def a_test(found: list[Any] | None) -> FitReviewTest | None:
    if found is None:
        return None
    passed, cases, passes = found
    return FitReviewTest(label="Sample", passed=passed, cases=cases, passes=passes, at=START)


def judged(case: dict[str, Any]) -> tuple[str, str]:
    saving, limit = case.get("saving"), case.get("break_even")
    found = judge(
        Verdict(case["answer"]),
        FitReviewExpected(
            quality="Sample",
            volume=None,
            break_even=limit if isinstance(limit, int) else None,
            has_break_even=limit is not None,
            saving=None,
            saving_note="Sample",
        ),
        FitReviewMeasured(
            until=START,
            tuned=a_test(case.get("tuned")),
            option=a_test(case.get("option")),
            volume=case.get("volume"),
            volume_note="Sample: no volume was measured.",
            saving=None
            if saving is None
            else Money(amount_micros=round(float(saving) * 100) * 10_000, currency="USD"),
            bound=FitReviewBound(case.get("bound", "exact")),
            saving_months=[],
            saving_note="Sample: no saving was measured.",
            stopped=None,
        ),
    )
    return found.outcome.value, found.reason


@pytest.mark.parametrize("name", CASES)
def test_each_case_ends_as_the_person_said_and_gives_its_reason(name: str) -> None:
    outcome, reason = judged(CASES[name])
    assert (outcome, reason.endswith(".")) == (CASES[name]["outcome"], True)
    assert CASES[name]["says"] in reason, reason


def test_every_answer_has_a_case_and_can_be_left_open() -> None:
    assert {case["answer"] for case in CASES.values()} == {one.value for one in Verdict}
    nothing = {one.value: judged({"answer": one.value})[0] for one in Verdict}
    assert set(nothing.values()) == {"cannot_be_judged"}


def test_the_report_of_the_made_up_project_is_the_one_by_hand() -> None:
    done = [
        (
            one["rules"],
            FitReviewGroup(one["group"]),
            FitReviewOutcome(judged(CASES[one["case"]])[0]),
        )
        for one in FIXTURE["project"]
        for _ in range(one["times"])
    ]
    found = report(done, ["2", "2", "3"], "3")
    assert [(one.rules_version, one.is_current, one.waiting) for one in found] == [
        ("3", True, 1), ("2", False, 2), ("1", False, 0),
    ]  # fmt: skip
    assert found[0].groups == []
    by_hand = {
        version: {
            one.group.value: one.model_dump(exclude={"group"}, mode="json") for one in rules.groups
        }
        for version, rules in ((one.rules_version, one) for one in found[1:])
    }
    assert by_hand == FIXTURE["report_by_hand"]


@pytest.mark.parametrize(("right", "wrong", "percent"), [(9, 0, None), (9, 1, 90), (2, 13, 13)])
def test_a_percentage_needs_ten_cases_that_were_judged(
    right: int, wrong: int, percent: int | None
) -> None:
    kept = FitReviewGroup.KEPT
    done = [("2", kept, FitReviewOutcome.RIGHT)] * right
    done += [("2", kept, FitReviewOutcome.WRONG)] * wrong
    done += [("2", kept, FitReviewOutcome.CANNOT_BE_JUDGED)] * 20
    [[counts]] = [one.groups for one in report(done, [], "2")]
    assert (counts.percent, counts.cannot_be_judged) == (percent, 20)


def test_an_answer_that_was_overruled_stays_with_those_when_the_line_was_stopped() -> None:
    assert group_of(overruled=True, stopped=True) is FitReviewGroup.OVERRULED
    assert group_of(overruled=False, stopped=True) is FitReviewGroup.STOPPED_EARLY
    assert group_of(overruled=False, stopped=False) is FitReviewGroup.KEPT


# --- which answers are one case


def given(day: int, verdict: Verdict = Verdict.FINE_TUNE, rules: str = "2") -> Given:
    return Given(
        id=f"sample-{day}",
        line_id="sample-line",
        verdict=verdict,
        decided_at=START + timedelta(days=day),
        rules_version=rules,
        headline="Sample",
    )


def test_the_same_answer_again_is_one_case_until_its_check_date() -> None:
    first, second = cases_of([given(0), given(0), given(89), given(90)])
    assert first.verdict_ids == ("sample-0", "sample-0", "sample-89")
    assert (first.until, first.replaced_by) == (START + CHECK_AFTER, None)
    assert second.verdict_ids == ("sample-90",)


def test_another_answer_or_other_rules_end_a_case_early() -> None:
    first, second, third = cases_of(
        [given(0), given(20, Verdict.NO_PAYBACK), given(30, Verdict.NO_PAYBACK, rules="3")]
    )
    assert first.until == START + timedelta(days=20)
    assert first.replaced_by == second.first and second.until == START + timedelta(days=30)
    assert third.until == START + timedelta(days=120)


def test_an_answer_after_the_check_date_does_not_end_the_case_before_it() -> None:
    first, second = cases_of([given(0), given(200, Verdict.NOT_YET)])
    assert first.replaced_by is None and first.until == START + CHECK_AFTER
    assert second.verdict_ids == ("sample-200",)
