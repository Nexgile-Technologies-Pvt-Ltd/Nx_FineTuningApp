"""Whether a distillation was worth it. ALL SCORES HERE ARE MADE UP.

The calculations by hand are in the comments, so that somebody can follow them without the app.
"""

from __future__ import annotations

import json
import math
import os
import random
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import (
    Difference,
    EvaluationRun,
    Interval,
    PairedComparison,
    RunComparison,
    RunState,
    SliceResult,
    Subject,
)
from nx_engine.modules.distill.closed import Closed, gap_closed
from nx_engine.modules.distill.gap import score_of
from nx_engine.modules.distill.general import DistilColumnState, TestUsed
from nx_engine.modules.distill.report import (
    DistilLoss,
    DistilReport,
    DistilRole,
    DistilVerdict,
    Entry,
    Pairs,
    report_of,
)
from nx_engine.modules.distill.tests.test_gap import score

UNTUNED, ORDINARY = DistilRole.UNTUNED, DistilRole.ORDINARY
STUDENT, TEACHER = DistilRole.STUDENT, DistilRole.TEACHER
NAMES = {
    UNTUNED: "Small model",
    ORDINARY: "Ordinary fine-tune",
    STUDENT: "Distilled student",
    TEACHER: "Large model",
}

type Results = Sequence[bool]
"""Whether each case passed, in the same order for all four."""


def passes(*parts: tuple[int, bool]) -> list[bool]:
    return [passed for count, passed in parts for _ in range(count)]


def pair(ours: Results, theirs: Results) -> PairedComparison:
    """As `evaluation` compares, with a plain rule for "clearly": twice the standard error."""
    cases = len(ours)
    fixed = sum(a and not b for a, b in zip(ours, theirs, strict=True))
    broken = sum(b and not a for a, b in zip(ours, theirs, strict=True))
    change = (fixed - broken) / cases
    error = math.sqrt((fixed + broken) / cases - change**2 + 1e-9) / math.sqrt(cases)
    if abs(change) > 2 * error:
        difference = Difference.BETTER if change > 0 else Difference.WORSE
    elif 2 * error > 0.10:
        difference = Difference.NOT_ENOUGH_CASES
    else:
        difference = Difference.NO_CLEAR_DIFFERENCE
    return PairedComparison(
        difference=difference,
        cases=cases,
        fixed=fixed,
        broken=broken,
        both_passed=sum(a and b for a, b in zip(ours, theirs, strict=True)),
        both_failed=sum(not a and not b for a, b in zip(ours, theirs, strict=True)),
        change=change,
        interval=Interval(
            low=change - 2 * error, high=change + 2 * error, confidence=0.95, method="Sample"
        ),
        detail="Sample.",
    )


def entry(role: DistilRole, parts: Mapping[str, Results], *, errors: int = 0) -> Entry:
    every = [passed for part in parts.values() for passed in part]
    run = EvaluationRun(
        id=f"sample-{role}",
        line_id="sample-line",
        test_set_id="sample-test-set",
        test_set_version=3,
        subject=Subject.stock_model(NAMES[role]),
        state=RunState.SUCCEEDED,
        included_blind=False,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        score=score(sum(every), len(every), errors=errors),
        slices=tuple(
            SliceResult(name=name, score=score(sum(part), len(part)), enough_cases=True)
            for name, part in parts.items()
        ),
    )
    return Entry(
        role=role, name=NAMES[role], state=DistilColumnState.DONE, run=run, test_run_id=run.id
    )


def report(
    results: Mapping[DistilRole, Results | Mapping[str, Results]],
    *,
    missing: Sequence[Entry] = (),
    errors: Mapping[DistilRole, int] | None = None,
) -> DistilReport:
    parts = {
        role: found if isinstance(found, Mapping) else {"Everything": found}
        for role, found in results.items()
    }

    def compared(ours: DistilRole, theirs: DistilRole) -> RunComparison:
        def every(role: DistilRole) -> list[bool]:
            return [passed for part in parts[role].values() for passed in part]

        return RunComparison(
            overall=pair(every(ours), every(theirs)),
            slices={name: pair(part, parts[theirs][name]) for name, part in parts[ours].items()},
        )

    entries = {
        role: entry(role, found, errors=(errors or {}).get(role, 0))
        for role, found in parts.items()
    } | {one.role: one for one in missing}
    others = [role for role in parts if role is not STUDENT]
    return report_of(
        [entries[role] for role in DistilRole],
        Pairs(
            student={role: compared(STUDENT, role) for role in others} if STUDENT in parts else {},
            teacher=compared(TEACHER, UNTUNED),
        ),
        TestUsed(id="sample-test-set", name="Sample: Claims", version=3),
    )


# 200 cases. The untuned student passes the first 100, the student the first 164 and the teacher
# the first 180. So the gap is 80 cases, and 64 of them are closed: 64 / 80 = 80%.
BEFORE = passes((100, True), (100, False))
AFTER = passes((164, True), (36, False))
BEST = passes((180, True), (20, False))
ORDINARY_140 = passes((140, True), (60, False))


# --- the ratio ----------------------------------------------------------------------


def test_the_share_matches_a_calculation_by_hand() -> None:
    found = gap_closed(pair(AFTER, BEFORE), pair(BEST, BEFORE), pair(AFTER, BEST))
    assert found is not None
    assert found.share == pytest.approx(64 / 80)
    # Fieller by hand, with half a case added to each of the four counts of a pair (n = 202):
    #   gain  m1 = 64/202 = 0.316832   v1 = (65/202 - m1^2) / 202 = 0.00109608
    #   gap   m2 = 80/202 = 0.396040   v2 = (81/202 - m2^2) / 202 = 0.00120863
    #   rest  m3 = -16/202 = -0.079208 v3 = (17/202 - m3^2) / 202 = 0.00038556
    #   c = (v1 + v2 - v3) / 2 = 0.00095958   z^2 = 3.841459
    #   a = m2^2 - z^2 v2 = 0.152204  b = m1 m2 - z^2 c = 0.121792  d = m1^2 - z^2 v1 = 0.096172
    #   (b +- sqrt(b^2 - a d)) / a = 0.70833 and 0.89204
    assert found.low == pytest.approx(0.70833, abs=1e-5)
    assert found.high == pytest.approx(0.89204, abs=1e-5)


def test_the_report_shows_the_share_with_its_interval() -> None:
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: AFTER, TEACHER: BEST})
    assert found.is_final
    assert found.verdict is DistilVerdict.GAP_CLOSED
    assert found.headline == "The student closed 80% of the gap to Large model."
    assert found.detail == (
        "With 95% confidence, the true share is between 71% and 89%. It passed 164 of 200 test "
        "cases (82%), and before the training 100 of 200 test cases (50%). That is 32 points "
        "more, and with 95% confidence the true difference is between 25.4 and 38.6 points."
    )
    assert found.closed is not None
    assert (found.closed.percent, found.closed.low, found.closed.high) == (80.0, 70.8, 89.2)
    assert found.why_no_ratio is None
    assert found.notes == []
    assert [column.role for column in found.columns] == list(DistilRole)
    ordinary = found.columns[1]
    assert ordinary.score == score_of(score(140, 200))
    assert ordinary.student_is is Difference.BETTER
    assert ordinary.student_lead is not None
    assert ordinary.student_lead.points == 12
    assert found.columns[2].student_is is None  # not against itself


def test_a_gap_that_nobody_can_rule_out_to_be_zero_has_no_share() -> None:
    """4 cases of 200 more: chance can do that."""
    teacher = passes((104, True), (96, False))
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: AFTER, TEACHER: teacher})
    assert found.closed is None
    assert found.why_no_ratio is not None
    assert "too close to zero" in found.why_no_ratio
    assert found.verdict is DistilVerdict.BETTER
    assert found.headline == "The student got better."
    assert "%" not in found.headline


def test_no_share_when_the_teacher_did_worse() -> None:
    teacher = passes((60, True), (140, False))
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: AFTER, TEACHER: teacher})
    assert found.closed is None
    assert found.why_no_ratio is not None
    assert "did worse than the untuned student" in found.why_no_ratio


def test_a_test_in_which_nothing_varies_is_not_certain() -> None:
    """The teacher passes everything, the untuned student nothing, the student everything."""
    everything, nothing = [True] * 40, [False] * 40
    found = gap_closed(
        pair(everything, nothing), pair(everything, nothing), pair(everything, everything)
    )
    assert found is not None
    assert found.share == 1
    assert found.low < 0.96 < 1.04 < found.high


def test_the_interval_holds_the_true_share_about_as_often_as_it_says() -> None:
    """2,000 made-up tests with 300 cases each. The true share is 0.24 / 0.40 = 60%. An interval
    of 95% should miss it in about 5% of them."""
    rng = random.Random(20261225)
    # untuned, student, teacher -> how often it happens
    kinds = {
        (True, True, True): 0.42,
        (True, False, True): 0.05,
        (True, True, False): 0.02,
        (True, False, False): 0.01,
        (False, True, True): 0.28,
        (False, False, True): 0.15,
        (False, True, False): 0.02,
        (False, False, False): 0.05,
    }
    rate = [sum(p for kind, p in kinds.items() if kind[who]) for who in range(3)]
    true_share = (rate[1] - rate[0]) / (rate[2] - rate[0])
    assert true_share == pytest.approx(0.6)
    missed = 0
    tests = 2000
    for _ in range(tests):
        cases = rng.choices(list(kinds), weights=list(kinds.values()), k=300)
        untuned, student, teacher = zip(*cases, strict=True)
        found = gap_closed(pair(student, untuned), pair(teacher, untuned), pair(student, teacher))
        assert found is not None
        missed += not found.low <= true_share <= found.high
    assert 0.03 < missed / tests < 0.07


@pytest.mark.parametrize("cases", [0, 1, 5])
def test_very_few_cases_give_no_share(cases: int) -> None:
    empty = PairedComparison(
        difference=Difference.NOT_ENOUGH_CASES,
        cases=0,
        fixed=0,
        broken=0,
        both_passed=0,
        both_failed=0,
        change=None,
        interval=None,
        detail="Sample.",
    )
    good, bad = [True] * cases, [False] * cases
    better = pair(good, bad) if cases else empty
    same = pair(good, good) if cases else empty
    found = gap_closed(better, better, same)
    assert found is None or (isinstance(found, Closed) and found.high - found.low > 0.3)


# --- the headline ---------------------------------------------------------------------


def test_the_student_got_worse_comes_first() -> None:
    """Also when an ordinary fine-tune is better, and when a share could be calculated."""
    worse = passes((70, True), (130, False))
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: worse, TEACHER: BEST})
    assert found.verdict is DistilVerdict.STUDENT_WORSE
    assert found.headline == "The student got worse."
    assert "That is 15 points less" in found.detail
    assert found.next_step.startswith("Do not release it.")
    assert found.closed is not None
    assert found.closed.percent == -37.5  # -30 of 80 cases


def test_an_ordinary_fine_tune_was_better() -> None:
    ordinary = passes((190, True), (10, False))
    found = report({UNTUNED: BEFORE, ORDINARY: ordinary, STUDENT: AFTER, TEACHER: BEST})
    assert found.verdict is DistilVerdict.ORDINARY_BETTER
    assert found.headline == "An ordinary fine-tune was better, and it needs no teacher."
    assert "190 of 200" in found.detail
    assert "164 of 200" in found.detail


def test_an_ordinary_fine_tune_was_as_good() -> None:
    ordinary = passes((162, True), (38, False))
    found = report({UNTUNED: BEFORE, ORDINARY: ordinary, STUDENT: AFTER, TEACHER: BEST})
    assert found.verdict is DistilVerdict.ORDINARY_AS_GOOD
    assert found.headline == "An ordinary fine-tune was as good, and it needs no teacher."
    assert "1 point more" in found.detail
    assert found.next_step.startswith("Prefer the ordinary fine-tune")


def test_a_small_test_does_not_say_as_good() -> None:
    """With 40 cases nobody can tell the two apart, and that is not the same as "as good"."""

    def small(passed: int) -> Results:
        return passes((passed, True), (40 - passed, False))

    # Three cases differ in one direction and three in the other.
    ordinary = [*small(30)[:27], False, False, False, True, True, True, *small(30)[33:]]
    found = report({UNTUNED: small(8), ORDINARY: ordinary, STUDENT: small(30), TEACHER: small(36)})
    assert found.columns[1].student_is is Difference.NOT_ENOUGH_CASES
    assert found.verdict is DistilVerdict.GAP_CLOSED
    assert any("may be as good" in note for note in found.notes)


def test_the_student_did_not_get_better() -> None:
    found = report({UNTUNED: BEFORE, ORDINARY: BEFORE, STUDENT: BEFORE, TEACHER: BEST})
    assert found.verdict is DistilVerdict.NOT_BETTER
    assert found.headline == "The student did not get better."
    assert "There is no difference" in found.detail
    assert found.closed is not None
    assert found.closed.percent == 0


def test_better_than_the_teacher_shows_more_than_100_percent_and_a_hint() -> None:
    student = passes((190, True), (10, False))
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: student, TEACHER: BEST})
    assert found.verdict is DistilVerdict.BETTER_THAN_TEACHER
    assert found.closed is not None
    assert found.closed.percent == 112.5  # 90 of 80 cases
    assert found.headline == (
        "The student passed more cases than its teacher: 112% of the gap is closed."
    )
    assert "Check the test" in found.next_step


def test_too_many_errors_say_nothing() -> None:
    found = report(
        {UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: AFTER, TEACHER: BEST},
        errors={TEACHER: 15},
    )
    assert found.verdict is DistilVerdict.INCOMPLETE
    assert "15 of 200 answers of Large model ended in an error" in found.detail


# --- the four columns -------------------------------------------------------------------


def test_no_ordinary_fine_tune_is_possible() -> None:
    why = Entry(
        role=ORDINARY,
        name=NAMES[ORDINARY],
        state=DistilColumnState.NOT_POSSIBLE,
        reason="There are no answers that people wrote.",
        next_step="Add a dataset with such answers.",
    )
    found = report({UNTUNED: BEFORE, STUDENT: AFTER, TEACHER: BEST}, missing=[why])
    column = found.columns[1]
    assert column.state is DistilColumnState.NOT_POSSIBLE
    assert column.reason == "There are no answers that people wrote."
    assert (column.score, column.student_is, column.student_lead) == (None, None, None)
    assert found.verdict is DistilVerdict.GAP_CLOSED
    assert any("nobody knows whether the same was possible" in note for note in found.notes)


def test_nothing_is_said_while_a_test_is_under_way() -> None:
    waits = Entry(role=STUDENT, name=NAMES[STUDENT], reason="The student is tested now.")
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, TEACHER: BEST}, missing=[waits])
    assert not found.is_final
    assert found.verdict is None
    assert found.headline == "The student is tested now."
    assert (found.closed, found.why_no_ratio, found.categories) == (None, None, [])


# --- categories -------------------------------------------------------------------------


def test_the_worst_categories_come_first() -> None:
    half = passes((50, True), (50, False))
    good, best = passes((80, True), (20, False)), passes((95, True), (5, False))
    worse = passes((20, True), (80, False))
    found = report(
        {
            UNTUNED: {"Fine": half, "Worse": half, "Same": good, "Behind": half, "Ordinary": half},
            ORDINARY: {"Fine": half, "Worse": half, "Same": good, "Behind": half, "Ordinary": best},
            STUDENT: {"Fine": good, "Worse": worse, "Same": good, "Behind": good, "Ordinary": good},
            TEACHER: {"Fine": good, "Worse": best, "Same": good, "Behind": best, "Ordinary": best},
        }
    )
    assert [(one.name, one.loss, one.behind) for one in found.categories] == [
        ("Worse", DistilLoss.WORSE_THAN_BEFORE, 75.0),
        ("Ordinary", DistilLoss.ORDINARY_BETTER, 15.0),
        ("Behind", DistilLoss.BEHIND_TEACHER, 15.0),
        ("Same", DistilLoss.NOTHING_CLEAR, 0.0),
        ("Fine", DistilLoss.BETTER, 0.0),
    ]
    assert found.categories[0].scores[TEACHER].passed == 95


def test_one_category_is_the_whole_test_again() -> None:
    found = report({UNTUNED: BEFORE, ORDINARY: ORDINARY_140, STUDENT: AFTER, TEACHER: BEST})
    assert found.categories == []


# --- the screen -------------------------------------------------------------------------


def test_the_screen_shows_what_the_engine_says() -> None:
    """One made-up report for each verdict, and one of a run that is still under way."""

    def two(motor: int, travel: int) -> dict[str, Results]:
        return {
            name: passes((passed, True), (100 - passed, False))
            for name, passed in (("Motor", motor), ("Travel", travel))
        }

    before, ordinary, student, best = two(40, 60), two(66, 74), two(98, 66), two(90, 90)
    waits = Entry(
        role=ORDINARY,
        name=NAMES[ORDINARY],
        reason="The ordinary fine-tune is trained now.",
        rows=40,
    )
    every = {UNTUNED: before, ORDINARY: ordinary, STUDENT: student, TEACHER: best}
    found = {
        one.verdict.value if one.verdict else "under_way": one
        for one in (
            report(every),
            report(every | {STUDENT: two(20, 50)}),
            report(every | {ORDINARY: two(98, 92), STUDENT: two(80, 84)}),
            report(every | {STUDENT: before, ORDINARY: before}),
            report(every | {ORDINARY: two(98, 65)}),
            report(every | {STUDENT: two(98, 92)}),
            report(every | {TEACHER: two(41, 60)}),
            report(every, errors={TEACHER: 15}),
            report({UNTUNED: before, STUDENT: student, TEACHER: best}, missing=[waits]),
        )
    }
    assert set(found) == {*(one.value for one in DistilVerdict), "under_way"}
    text = json.dumps(
        {name: one.model_dump(mode="json") for name, one in found.items()},
        indent=2,
        ensure_ascii=False,
    )
    path = Path(__file__).parents[5] / "fixtures" / "distill" / "reports.json"
    if os.environ.get("NX_UPDATE_FIXTURES"):
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text + "\n", f"see {path.parent / 'README.md'}"
