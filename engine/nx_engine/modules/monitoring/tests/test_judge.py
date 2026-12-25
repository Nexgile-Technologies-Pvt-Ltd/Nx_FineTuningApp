"""What a result says about a model. Pure calculation."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nx_engine.contracts.evaluation import EvaluationRun, Rule, RuleResult, RuleStatus, Subject
from nx_engine.contracts.monitoring import CheckState, PartResult, StartKind, Trend
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, make_score
from nx_engine.modules.monitoring.judge import StartValue, compare, judge, limits, results_of

from .support import Exam, Part


def part(passed: int, cases: int, name: str | None = None) -> PartResult:
    return PartResult(
        name=name, cases=cases, passed=passed, errors=0, rate=passed / cases, low=None, high=None
    )


def run_with(*parts: Part) -> tuple[Exam, EvaluationRun]:
    exam = Exam()
    exam.results["v"] = parts
    run = exam.run(CLAIMS_TEST_SET_ID, Subject.version("v"), ask_again=True)
    return exam, exam.finish(run.id)


@pytest.mark.parametrize(
    ("passed", "cases", "low", "high"),
    [(81, 263, 0.2553, 0.3662), (15, 148, 0.0624, 0.1605), (0, 20, 0.0, 0.1611)],
)
def test_wilson_s_interval(passed: int, cases: int, low: float, high: float) -> None:
    """Examples of table I in Newcombe, "Two-sided confidence intervals for the single
    proportion", https://scispace.com/pdf/two-sided-confidence-intervals-for-the-single-proportion-3bv9l3o9do.pdf"""
    assert limits(passed, cases) == pytest.approx((low, high), abs=0.0001)


def test_the_interval_of_a_difference() -> None:
    """Examples of Newcombe's paper (see ``judge.compare``), as the tests of another program quote
    them: https://rdrr.io/github/m-Py/propint/src/tests/testthat/test_Two_Independent_Props_CI.R"""
    found = compare(part(56, 70), part(48, 80))
    assert (found.change_low, found.change_high) == pytest.approx((0.0524, 0.3339), abs=0.0001)
    assert found.trend is Trend.BETTER
    found = compare(part(9, 10), part(3, 10))
    assert (found.change_low, found.change_high) == pytest.approx((0.1705, 0.8090), abs=0.0001)
    assert compare(part(48, 80), part(56, 70)).trend is Trend.WORSE


@pytest.mark.parametrize("cases", [1, 5, 30, 1000])
def test_the_same_result_is_never_a_change(cases: int) -> None:
    for passed in {0, cases // 2, cases}:
        found = compare(part(passed, cases), part(passed, cases))
        assert found.trend is Trend.NO_CLEAR_CHANGE
        assert found.change_low is not None and found.change_high is not None
        assert found.change_low <= 0 <= found.change_high


def test_blind_cases_are_left_out_of_the_whole_result() -> None:
    _, run = run_with(Part("Motor", 90))
    run = replace(run, score=make_score(170, 200), blind_score=make_score(80, 100))
    whole = results_of(run)[0]
    assert (whole.passed, whole.cases) == (90, 100)


def test_a_part_that_is_new_has_no_change() -> None:
    exam, run = run_with(Part("Motor", 90), Part("Glass", 90))
    start = StartValue(kind=StartKind.RELEASE, run_id="r", parts=(part(90, 100, "Motor"),))
    verdict = judge(run, exam.assess(run.id), start)
    assert [it.change is None for it in verdict.parts] == [True, False, True]


def test_a_limit_that_only_errors_broke_says_nothing_about_the_model() -> None:
    exam, run = run_with(Part("Motor", 75, errors=8), Part("Travel", 95))
    verdict = judge(run, exam.assess(run.id), None)
    assert verdict.state is CheckState.NOT_RUN
    assert "8 of 200 cases ended in an error" in (verdict.reason or "")


def test_answers_of_an_earlier_test_are_no_check_of_what_runs_now() -> None:
    exam, run = run_with(Part("Motor", 90))
    verdict = judge(replace(run, answers_reused=100), exam.assess(run.id), None)
    assert verdict.state is CheckState.NOT_RUN
    assert "100 of the answers came from an earlier test" in (verdict.reason or "")


def test_a_few_errors_are_named_and_do_not_stop_a_good_result() -> None:
    exam, run = run_with(Part("Motor", 90, errors=2), Part("Travel", 95))
    verdict = judge(run, exam.assess(run.id), None)
    assert verdict.state is CheckState.FINE
    assert "2 cases ended in an error and count as not right." in verdict.notes


def test_more_than_a_tenth_with_errors_is_no_result() -> None:
    exam, run = run_with(Part("Motor", 85, errors=11))
    assert judge(run, exam.assess(run.id), None).state is CheckState.NOT_RUN


def test_the_blind_cases_and_rules_that_were_not_measured_give_no_alert() -> None:
    exam, run = run_with(Part("Motor", 90))
    exam.more_rules = (
        RuleResult(rule=Rule.BLIND_SET, status=RuleStatus.FAILED, title="Blind", detail="None."),
        RuleResult(rule=Rule.COST, status=RuleStatus.NOT_MEASURED, title="Cost", detail="None."),
    )
    assert judge(run, exam.assess(run.id), None).state is CheckState.FINE


def test_a_critical_case_that_fails_is_worse() -> None:
    exam, run = run_with(Part("Motor", 90))
    exam.more_rules = (
        RuleResult(
            rule=Rule.CRITICAL_CASES,
            status=RuleStatus.FAILED,
            title="No critical case fails",
            detail="1 of 8 critical cases failed.",
            unit="cases",
        ),
    )
    verdict = judge(replace(run, critical_failures=1), exam.assess(run.id), None)
    assert verdict.state is CheckState.WORSE
    assert [it.detail for it in verdict.findings] == ["1 of 8 critical cases failed."]


def test_a_result_without_limits_says_that_no_limit_was_checked() -> None:
    _, run = run_with(Part("Motor", 90))
    verdict = judge(run, None, None)
    assert verdict.state is CheckState.FINE
    assert "No limit of the policy was checked." in verdict.notes
