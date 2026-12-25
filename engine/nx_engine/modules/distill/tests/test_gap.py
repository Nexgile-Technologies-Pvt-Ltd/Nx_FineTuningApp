"""What the test of the teacher and the untuned student means. ALL SCORES HERE ARE MADE UP."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nx_engine.contracts.distill import DistilTestOutcome
from nx_engine.contracts.evaluation import (
    Assessment,
    Difference,
    EvaluationRun,
    GateStatus,
    Interval,
    PairedComparison,
    Rule,
    RuleResult,
    RuleStatus,
    RunState,
    Score,
    SliceResult,
    Subject,
)
from nx_engine.contracts.fit import FitAnswer
from nx_engine.modules.distill.gap import (
    CategoryFinding,
    DistilTestResult,
    Side,
    decide,
    score_of,
    unpaired,
    wilson,
)

Counts = Mapping[str, tuple[int, int]]
"""The name of a category, how many cases passed, and how many there are."""


def score(passed: int, cases: int, *, errors: int = 0) -> Score:
    lowest, _ = wilson(passed, cases, 1.645)
    return Score(
        cases=cases,
        passed=passed,
        failed=cases - passed - errors,
        errors=errors,
        rate=passed / cases,
        interval=None,
        failure_limit=1 - lowest,
    )


def side(name: str, parts: Counts | tuple[int, int], *, errors: int = 0) -> Side:
    if isinstance(parts, tuple):
        parts = {"Everything": parts}
    passed, cases = (sum(part[place] for part in parts.values()) for place in (0, 1))
    return Side(
        name=name,
        run=EvaluationRun(
            id=f"sample-{name}",
            line_id="sample-line",
            test_set_id="sample-test-set",
            test_set_version=1,
            subject=Subject.stock_model(name),
            state=RunState.SUCCEEDED,
            included_blind=False,
            created_at=datetime(2026, 12, 1, tzinfo=UTC),
            score=score(passed, cases, errors=errors),
            slices=tuple(
                SliceResult(name=part, score=score(*counts), enough_cases=counts[1] >= 30)
                for part, counts in parts.items()
            ),
        ),
    )


def verdict(
    teacher: Counts | tuple[int, int],
    student: Counts | tuple[int, int],
    *,
    minimum: float = 5,
    prompts: Mapping[str, int] | None = None,
    **more: object,
) -> DistilTestResult:
    return decide(
        side("Teacher", teacher),
        side("Student", student),
        minimum_points=minimum,
        prompt_categories=prompts or {},
        **more,  # type: ignore[arg-type]
    )


def test_a_teacher_that_is_clearly_better_passes() -> None:
    found = verdict((180, 200), (110, 200))
    assert found.outcome is DistilTestOutcome.PASSED
    assert found.detail == (
        "Teacher passed 180 of 200 test cases (90%), and the untuned Student passed 110 of 200 "
        "test cases (55%). The gap is 35 points, and with 95% confidence it lies between 26.6 and "
        "42.7 points. This run asks for at least 5 points."
    )
    assert (found.verdict, found.offer, found.more_cases) == (None, [], None)


def test_a_gap_that_is_too_small_stops_with_both_scores_and_a_next_step() -> None:
    """With 1,000 cases the interval is narrow enough to say it."""
    found = verdict((815, 1000), (795, 1000))
    assert found.outcome is DistilTestOutcome.GAP_TOO_SMALL
    for part in ("815 of 1,000", "795 of 1,000", "The gap is 2 points", "at least 5 points"):
        assert part in found.detail
    assert "better teacher" in found.next_step


def test_the_minimum_can_be_changed() -> None:
    teacher, student = (820, 1000), (760, 1000)
    assert verdict(teacher, student, minimum=5).outcome is DistilTestOutcome.PASSED
    assert verdict(teacher, student, minimum=9).outcome is DistilTestOutcome.GAP_TOO_SMALL
    assert verdict(teacher, student, minimum=0).outcome is DistilTestOutcome.PASSED
    assert verdict(student, student, minimum=0).outcome is not DistilTestOutcome.PASSED


def test_a_student_that_passes_the_rules_is_used_as_it_is() -> None:
    """The verdict of the fit check for this is "use a smaller stock model", and it holds although
    the teacher is better by more than the minimum."""
    found = verdict((400, 400), (360, 400))
    assert found.outcome is DistilTestOutcome.STUDENT_GOOD_ENOUGH
    assert found.verdict is FitAnswer.USE_SMALLER_MODEL
    assert found.headline.startswith("Use a smaller stock model")
    assert found.gap.points == 10


def test_a_teacher_that_fails_the_test_is_refused() -> None:
    found = verdict((140, 200), (60, 200))
    assert found.outcome is DistilTestOutcome.TEACHER_FAILS
    assert not found.outcome.can_be_overruled
    assert "fails the test itself" in found.headline
    assert "70%" in found.detail
    assert "30%" in found.detail


def test_a_small_test_set_says_not_enough_cases_and_how_many_more() -> None:
    found = verdict((18, 20), (15, 20))
    assert found.outcome is DistilTestOutcome.NOT_ENOUGH_CASES
    assert "not enough cases" in found.headline
    assert found.more_cases is not None
    assert f"Add about {found.more_cases:,} cases" in found.next_step
    # With so many more cases of the same kind, the answer is clear.
    times = (20 + found.more_cases) // 20 + 1
    assert verdict((18 * times, 20 * times), (15 * times, 20 * times)).outcome is (
        DistilTestOutcome.PASSED
    )


def test_seven_of_eight_do_not_make_a_teacher_that_fails() -> None:
    """One mistake in five cases is 80%, and three in ten are 70%. That can be bad luck."""
    assert verdict((7, 10), (2, 10)).outcome is DistilTestOutcome.PASSED
    assert verdict((21, 30), (6, 30)).outcome is DistilTestOutcome.TEACHER_FAILS


def test_too_many_errors_mean_that_the_test_says_nothing() -> None:
    found = decide(
        side("Teacher", (150, 200), errors=30),
        side("Student", (110, 200)),
        minimum_points=5,
        prompt_categories={},
    )
    assert found.outcome is DistilTestOutcome.INCOMPLETE
    assert "30 of 200 answers of Teacher" in found.headline
    assert not found.outcome.can_be_overruled


TEACHER = {"Motor": (285, 300), "Travel": (255, 300), "Home": (24, 25)}
STUDENT = {"Motor": (180, 300), "Travel": (252, 300), "Home": (20, 25)}


def test_a_teacher_that_is_better_in_some_categories_only() -> None:
    """The offer has the categories that the prompts have too, whatever their case is."""
    found = verdict(
        {**TEACHER, "Travel": (252, 300)},
        {**STUDENT, "Travel": (285, 300)},
        prompts={"motor ": 90, "Travel": 60},
    )
    assert found.outcome is DistilTestOutcome.SOME_CATEGORIES
    assert found.headline.endswith("clearly worse in “Travel”.")
    assert found.offer == ["Motor"]
    assert "“Motor” only" in found.next_step
    assert [(one.name, one.finding, one.prompts) for one in found.categories] == [
        ("Motor", CategoryFinding.BETTER, 90),
        ("Home", CategoryFinding.TOO_FEW_CASES, 0),
        ("Travel", CategoryFinding.WORSE, 60),
    ]


def test_a_small_gap_over_all_can_hide_a_category_that_is_worth_it() -> None:
    parts = {"Travel": (660, 800), "Motor": (190, 200)}
    before = {"Travel": (660, 800), "Motor": (110, 200)}
    found = verdict(parts, before, minimum=10, prompts={"Motor": 80, "Travel": 80})
    assert found.outcome is DistilTestOutcome.GAP_TOO_SMALL
    assert found.offer == ["Motor"]

    without = verdict(parts, before, minimum=10, prompts={"Travel": 80})
    assert without.offer == []
    assert "no prompt of this run has that category" in without.next_step


def test_a_worse_category_without_prompts_stops_nothing() -> None:
    found = verdict(
        {**TEACHER, "Travel": (252, 300)},
        {**STUDENT, "Travel": (285, 300)},
        prompts={"Motor": 90},
    )
    assert found.outcome is DistilTestOutcome.PASSED
    assert found.offer == []


def test_a_category_below_the_floor_is_said_and_not_offered() -> None:
    found = verdict(
        {"Motor": (290, 300), "Travel": (180, 300)},
        {"Motor": (180, 300), "Travel": (60, 300)},
        prompts={"Motor": 90, "Travel": 90},
    )
    assert found.outcome is DistilTestOutcome.TEACHER_FAILS, "78% over all"
    assert {one.name: one.finding for one in found.categories} == {
        "Travel": CategoryFinding.TEACHER_FAILS,
        "Motor": CategoryFinding.BETTER,
    }
    assert "“Travel”" in found.notes[0]


def test_the_rules_of_the_model_line_count_when_they_are_known() -> None:
    """This line asks for 95% in “Motor” and leaves “Travel” out."""

    def rules(status: GateStatus) -> Assessment:
        return Assessment(
            run_id="sample",
            status=status,
            summary="Sample",
            policy_version=2,
            rules=(
                RuleResult(
                    rule=Rule.SLICE_FLOOR,
                    status=RuleStatus.FAILED,
                    title="Sample",
                    detail="Sample",
                    limit=0.95,
                    slice="Motor",
                ),
                RuleResult(
                    rule=Rule.SLICE_FLOOR,
                    status=RuleStatus.SKIPPED,
                    title="Sample",
                    detail="Sample",
                    slice="Travel",
                ),
            ),
        )

    parts = {"Motor": (270, 300), "Travel": (60, 100)}
    teacher = replace(side("Teacher", parts), assessment=rules(GateStatus.NOT_PASSED))
    student = replace(
        side("Student", {"Motor": (200, 300), "Travel": (60, 100)}),
        assessment=rules(GateStatus.NOT_PASSED),
    )
    found = decide(teacher, student, minimum_points=5, prompt_categories={})
    assert found.outcome is DistilTestOutcome.TEACHER_FAILS

    student = replace(student, assessment=rules(GateStatus.PASSED))
    found = decide(teacher, student, minimum_points=5, prompt_categories={})
    assert found.outcome is DistilTestOutcome.STUDENT_GOOD_ENOUGH


def test_a_comparison_case_by_case_takes_the_place_of_the_two_scores() -> None:
    """42 cases, all of them for the teacher: clear in pairs, and not clear from the scores."""
    pairs = PairedComparison(
        difference=Difference.BETTER,
        cases=500,
        fixed=42,
        broken=8,
        both_passed=375,
        both_failed=75,
        change=0.068,
        interval=Interval(low=0.041, high=0.096, confidence=0.95, method="Tango"),
        detail="Sample",
    )
    found = verdict((417, 500), (383, 500), minimum=6.8, compared=pairs)
    assert (found.outcome, found.paired) == (DistilTestOutcome.PASSED, True)
    assert (found.gap.low, found.gap.high) == (4.1, 9.6)
    assert not verdict((417, 500), (383, 500)).paired


def test_the_interval_of_two_shares_is_the_published_one() -> None:
    """Table II, method 10, of Newcombe (1998): 56/70 - 48/80 and 9/10 - 3/10."""
    for counts, limits in (
        (((56, 70), (48, 80)), (0.0524, 0.3339)),
        (((9, 10), (3, 10)), (0.1705, 0.8090)),
    ):
        found = unpaired(*[score_of(score(*one)) for one in counts])
        assert (round(found.low, 4), round(found.high, 4)) == limits


@pytest.mark.parametrize(("passed", "cases"), [(0, 10), (10, 10), (0, 0)])
def test_the_ends_of_the_scale(passed: int, cases: int) -> None:
    low, high = wilson(passed, cases, 1.96)
    assert 0 <= low < high <= 1
    assert wilson(0, 10, 1.96)[0] == 0


def test_the_screens_are_tested_with_one_result_of_each_kind() -> None:
    """`fixtures/distill/test-results.json`: what this module says about seven made-up tests."""
    worse_in_travel = (
        {**TEACHER, "Travel": (252, 300)},
        {**STUDENT, "Travel": (285, 300)},
    )
    found = [
        verdict((180, 200), (110, 200)),
        verdict((815, 1000), (795, 1000)),
        verdict((18, 20), (15, 20)),
        verdict((400, 400), (360, 400)),
        verdict((140, 200), (60, 200)),
        verdict(*worse_in_travel, prompts={"Motor": 90, "Travel": 60}),
        decide(
            side("Teacher", (150, 200), errors=30),
            side("Student", (110, 200)),
            minimum_points=5,
            prompt_categories={},
        ),
    ]
    assert {one.outcome for one in found} == set(DistilTestOutcome)
    text = json.dumps(
        {one.outcome.value: one.model_dump(mode="json") for one in found},
        indent=2,
        ensure_ascii=False,
    )
    path = Path(__file__).parents[5] / "fixtures" / "distill" / "test-results.json"
    if os.environ.get("NX_UPDATE_FIXTURES"):
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text + "\n", f"see {path.parent / 'README.md'}"
