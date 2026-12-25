"""What the app says about general skills and about a repair. ALL SCORES HERE ARE MADE UP.

`test_repair.py` has the whole path. These tests have only the comparison, one for each verdict.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import (
    EvaluationRun,
    ReferenceKind,
    ReferenceResult,
    RunComparison,
    RunState,
    SliceResult,
    Subject,
)
from nx_engine.modules.distill.general import (
    NOTHING_CHOSEN,
    DistilColumnState,
    DistilGeneral,
    DistilRepairReport,
    DistilRepairVerdict,
    DistilRules,
    DistilWhen,
    TestUsed,
    general_of,
    not_there,
    repair_report_of,
)
from nx_engine.modules.distill.tests.test_gap import score
from nx_engine.modules.distill.tests.test_report import Results, pair, passes

BEFORE, DISTILLED, REPAIRED = (
    DistilWhen.BEFORE_TUNING,
    DistilWhen.DISTILLED,
    DistilWhen.REPAIRED,
)
TASK = TestUsed(id="sample-test-set", name="Sample: Claims", version=3)
SKILLS = TestUsed(id="sample-general-set", name="General skills", version=1)

type Parts = Mapping[str, Results]


def of_100(**passed: int) -> Parts:
    return {name: passes((count, True), (100 - count, False)) for name, count in passed.items()}


def every(parts: Parts) -> list[bool]:
    return [passed for part in parts.values() for passed in part]


def compared(ours: Parts, theirs: Parts) -> RunComparison:
    return RunComparison(
        overall=pair(every(ours), every(theirs)),
        slices={name: pair(part, theirs[name]) for name, part in ours.items()},
    )


def a_run(
    test: TestUsed, when: DistilWhen, parts: Parts, base: Parts | None = None, *, errors: int = 0
) -> EvaluationRun:
    """With `base`, the run also asked the model from before tuning, as a test of general skills
    does."""
    all_of_it = every(parts)
    return EvaluationRun(
        id=f"{test.id}-{when.value}",
        line_id="sample-line",
        test_set_id=test.id,
        test_set_version=test.version,
        subject=Subject.stock_model("Sample student"),
        state=RunState.SUCCEEDED,
        included_blind=False,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        score=score(sum(all_of_it), len(all_of_it), errors=errors),
        slices=tuple(
            SliceResult(
                name=name,
                score=score(sum(part), len(part)),
                enough_cases=True,
                against_base=None if base is None else pair(part, base[name]),
            )
            for name, part in parts.items()
        ),
        against_base=None
        if base is None
        else ReferenceResult(
            reference=ReferenceKind.BASE,
            available=True,
            reference_score=score(sum(every(base)), len(every(base))),
            comparison=pair(all_of_it, every(base)),
        ),
    )


def general(before: Parts, distilled: Parts, repaired: Parts | None = None) -> DistilGeneral:
    if repaired is None:
        return general_of(SKILLS, a_run(SKILLS, DISTILLED, distilled, before))
    return general_of(
        SKILLS,
        a_run(SKILLS, DISTILLED, distilled, before),
        a_run(SKILLS, REPAIRED, repaired, before),
        compared(repaired, distilled),
    )


SKILLS_BEFORE = of_100(Instructions=90, Language=88, Reasoning=70)
SKILLS_DROPPED = of_100(Instructions=60, Language=86, Reasoning=40)
SKILLS_BACK = of_100(Instructions=89, Language=88, Reasoning=68)
UNTUNED = of_100(Motor=40, Travel=60)
STUDENT = of_100(Motor=98, Travel=90)


def rules(passed: bool, summary: str = "Every rule is passed.") -> DistilRules:
    return DistilRules(passed=passed, summary=summary)


def repair(
    *,
    student: Parts = STUDENT,
    repaired: Parts | None = STUDENT,
    skills: DistilGeneral | None = None,
    rules_after: DistilRules | None = None,
    rules_before: DistilRules | None = None,
    errors: int = 0,
) -> DistilRepairReport:
    runs = {
        BEFORE: a_run(TASK, BEFORE, UNTUNED),
        DISTILLED: a_run(TASK, DISTILLED, student),
    }
    since = {DISTILLED: compared(student, UNTUNED)}
    said = {DISTILLED: rules_before or rules(True)}
    did = None
    if repaired is not None:
        runs[REPAIRED] = a_run(TASK, REPAIRED, repaired, errors=errors)
        since[REPAIRED] = compared(repaired, UNTUNED)
        said[REPAIRED] = rules_after or rules(True)
        did = compared(repaired, student)
    return repair_report_of(
        TASK,
        first_run_id="01900000-0000-7000-8000-0000000000d1",
        versions={DISTILLED: "sample-version-1"}
        | ({} if repaired is None else {REPAIRED: "sample-version-2"}),
        test_run_ids={when: run.id for when, run in runs.items()},
        runs=runs,
        since_tuning=since,
        repair_did=did,
        general=skills or general(SKILLS_BEFORE, SKILLS_DROPPED, SKILLS_BACK),
        rules=said,
        happens_now="The repaired student is tested on its task now.",
    )


# --- general skills ------------------------------------------------------------------------------


def test_a_drop_names_the_skills_and_both_numbers() -> None:
    found = general(SKILLS_BEFORE, SKILLS_DROPPED)
    # (90 + 88 + 70) / 300 = 82.7%, and (60 + 86 + 40) / 300 = 62%.
    assert found.headline == "General skills dropped from 82.7% to 62%."
    assert (found.is_lost, found.lost) == (True, ["Instructions", "Reasoning"])
    assert found.whole is not None
    assert (found.whole.scores[BEFORE].passed, found.whole.scores[DISTILLED].passed) == (248, 186)
    assert [one.scores[BEFORE].passed for one in found.skills] == [90, 88, 70]
    assert found.notes == []


def test_one_skill_can_drop_while_all_together_do_not() -> None:
    before = of_100(Instructions=60, Language=60, Reasoning=60)
    found = general(before, of_100(Instructions=75, Language=75, Reasoning=35))
    assert found.headline == (
        "General skills dropped in “Reasoning”. All together went from 60% to 61.7%."
    )
    assert (found.is_lost, found.lost) == (True, ["Reasoning"])


def test_a_model_that_was_weak_before_is_compared_with_itself() -> None:
    before = of_100(Instructions=70, Language=65, Reasoning=20)
    found = general(before, before)
    assert (found.is_lost, found.lost) == (False, [])
    assert found.headline.startswith("No clear drop in general skills: from 51.7% to 51.7%.")
    assert found.notes == [
        "The model was weak before any tuning in “Reasoning” (20%). The comparison starts from "
        "there, so only a change since then counts."
    ]


def test_without_the_model_from_before_there_is_no_claim() -> None:
    found = general_of(SKILLS, a_run(SKILLS, DISTILLED, SKILLS_DROPPED))
    assert (found.state, found.whole, found.is_lost) == (DistilColumnState.NOT_DONE, None, False)
    assert found.headline == "The model before tuning has no result."


# --- the verdict about a repair ------------------------------------------------------------------


def test_won_back() -> None:
    found = repair()
    assert found.verdict is DistilRepairVerdict.WON_BACK
    assert found.detail == (
        "On its task it passed 100 of 200 test cases (50%) before any tuning, 188 of 200 test "
        "cases (94%) after the distillation, 188 of 200 test cases (94%) after the repair. In "
        "general skills it passed 248 of 300 test cases (82.7%) before any tuning, 186 of 300 "
        "test cases (62%) after the distillation, 245 of 300 test cases (81.7%) after the repair."
    )


def test_a_part_is_won_back() -> None:
    skills = general(
        SKILLS_BEFORE, SKILLS_DROPPED, of_100(Instructions=89, Language=88, Reasoning=45)
    )
    found = repair(skills=skills)
    assert found.verdict is DistilRepairVerdict.PARTLY_WON_BACK
    assert found.general.lost == ["Reasoning"]


def test_the_task_got_worse_although_skills_came_back() -> None:
    found = repair(repaired=of_100(Motor=80, Travel=80))
    assert found.verdict is DistilRepairVerdict.TASK_WORSE
    assert found.headline == (
        "The repair cost the student a part of its task. It won back general skills, and it went "
        "from 94% to 80% there."
    )
    # Both are shown, and a person decides.
    assert set(found.versions) == {DISTILLED, REPAIRED}
    assert NOTHING_CHOSEN in found.next_step


def test_the_rules_of_the_line_come_before_everything_else() -> None:
    """Also when nothing got clearly worse: the task's own gate has to be passed again."""
    found = repair(rules_after=rules(False, "Sample: “Travel” does not reach its floor."))
    assert found.verdict is DistilRepairVerdict.RULES_NOT_PASSED
    assert found.detail.startswith("Sample: “Travel” does not reach its floor.")
    before_too = repair(rules_after=rules(False, "Sample."), rules_before=rules(False, "Sample."))
    assert "Before the repair it did not pass them either." in before_too.detail


def test_too_many_errors_say_nothing_about_a_repair() -> None:
    assert repair(errors=15).verdict is DistilRepairVerdict.INCOMPLETE


@pytest.mark.parametrize(
    "skills", [SKILLS_DROPPED, of_100(Instructions=50, Language=80, Reasoning=30)]
)
def test_nothing_is_won_back(skills: Parts) -> None:
    found = repair(skills=general(SKILLS_BEFORE, SKILLS_DROPPED, skills))
    assert found.verdict is DistilRepairVerdict.NOT_WON_BACK


def test_nothing_is_said_while_a_repair_is_under_way() -> None:
    found = under_way()
    assert (found.is_final, found.verdict) == (False, None)
    assert found.headline == "The repaired student is tested on its task now."
    assert set(found.task.scores) == {BEFORE, DISTILLED}


def under_way() -> DistilRepairReport:
    reason = "The repaired student is tested on its task now."
    skills = general(SKILLS_BEFORE, SKILLS_DROPPED).model_copy(
        update={"state": DistilColumnState.WORKING, "reason": reason}
    )
    return repair(repaired=None, skills=skills)


# --- the screen ----------------------------------------------------------------------------------


def test_the_screen_shows_what_the_engine_says_about_general_skills() -> None:
    """One made-up repair for each verdict, and what the report of a distillation can say."""
    partly = of_100(Instructions=89, Language=88, Reasoning=45)
    weak = of_100(Instructions=70, Language=65, Reasoning=20)
    repairs = {
        one.verdict.value if one.verdict else "under_way": one
        for one in (
            repair(),
            repair(skills=general(SKILLS_BEFORE, SKILLS_DROPPED, partly)),
            repair(repaired=of_100(Motor=80, Travel=80)),
            repair(rules_after=rules(False, "Sample: “Travel” does not reach its floor.")),
            repair(errors=15),
            repair(skills=general(SKILLS_BEFORE, SKILLS_DROPPED, SKILLS_DROPPED)),
            under_way(),
        )
    }
    assert set(repairs) == {*(one.value for one in DistilRepairVerdict), "under_way"}
    distillations = {
        "dropped": general(SKILLS_BEFORE, SKILLS_DROPPED),
        "kept": general(weak, weak),
        "under_way": not_there(
            DistilColumnState.WORKING, "General skills are tested now.", test=SKILLS
        ),
        "not_done": not_there(
            DistilColumnState.NOT_DONE,
            "Sample: the model from before the tuning does not answer.",
            "Start its model server, then test general skills under Evaluation.",
            test=SKILLS,
        ),
    }
    text = json.dumps(
        {
            part: {name: one.model_dump(mode="json") for name, one in found.items()}
            for part, found in (("general", distillations), ("repairs", repairs))
        },
        indent=2,
        ensure_ascii=False,
    )
    path = Path(__file__).parents[5] / "fixtures" / "distill" / "general-skills.json"
    if os.environ.get("NX_UPDATE_FIXTURES"):
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text + "\n", f"see {path.parent / 'README.md'}"
