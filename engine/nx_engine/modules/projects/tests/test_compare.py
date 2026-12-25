"""Precisions beside each other (VIS-4), and a student with its teacher (VIS-12)."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.distill import Distillation, DistilState, ExpertRows
from nx_engine.contracts.evaluation import RunState, TestSetKind
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.training import ValidationEvent
from nx_engine.core import registry
from nx_engine.fakes.distill import sample_distil_spec
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, SMALL_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.modules.projects.compare.teachers import SAME_TOKENS

from .compared import BITS_4, BITS_8, BITS_16, DENTAL, GLASS, SCORES, ComparedLine
from .support import check_sample, real_with_sample_data


@pytest.fixture
def line() -> ComparedLine:
    return ComparedLine()


@pytest.fixture
def screen(client: TestClient, line: ComparedLine) -> Iterator[TestClient]:
    real_with_sample_data()
    registry.get(Projects).register(line.builds)
    line.provide()
    yield client


def precisions(screen: TestClient, **query: Any) -> dict[str, Any]:
    answer = screen.get(f"/api/v1/projects/lines/{CLAIMS_LINE_ID}/precisions", params=query)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def teachers(screen: TestClient, **query: Any) -> dict[str, Any]:
    address = f"/api/v1/projects/lines/{CLAIMS_LINE_ID}/student-and-teacher"
    answer = screen.get(address, params=query)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def by_bits(found: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {build["bits"]: build for build in found["builds"]}


# --- Precisions -----------------------------------------------------------------------------------


def test_builds_stand_beside_the_original_with_memory_speed_and_scores(
    screen: TestClient, line: ComparedLine
) -> None:
    line.test_all_builds()
    found = precisions(screen)
    assert [(it["bits"], it["is_original"]) for it in found["builds"]] == [
        (16, True),
        (8, False),
        (4, False),
    ]
    four = by_bits(found)[4]
    assert four["memory_bytes"] == "5200000000"
    assert four["speed"]["tokens_per_second"] == 71.0
    dental = next(it for it in four["slices"] if it["name"] == DENTAL)
    assert dental["score"]["passed"] == 40
    assert dental["change"] == pytest.approx(-14 / 60)
    assert dental["difference"] == "worse"
    assert by_bits(found)[16]["slices"][0]["change"] is None
    assert found["test"]["id"] == CLAIMS_TEST_SET_ID


def test_a_build_with_another_version_of_the_test_set_is_refused(
    screen: TestClient, line: ComparedLine
) -> None:
    line.test_all_builds()
    line.evaluation.runs = {
        key: run for key, run in line.evaluation.runs.items() if run.subject.version_id != BITS_8
    }
    version = line.evaluation.test_sets[CLAIMS_TEST_SET_ID].version
    line.evaluation.tested(
        BITS_8, SCORES[BITS_8], test_set_version=version + 1, included_blind=False
    )
    eight = by_bits(precisions(screen))[8]
    assert eight["state"] == "other_test"
    assert eight["score"] is None
    assert eight["slices"] == []
    assert f"version {version + 1} of" in eight["reason"]
    assert f"version {version} of" in eight["reason"]
    assert "without the blind part" in eight["reason"]


def test_a_build_without_a_test_keeps_its_place(screen: TestClient, line: ComparedLine) -> None:
    line.evaluation.tested(BITS_16, SCORES[BITS_16])
    line.evaluation.tested(
        BITS_4, SCORES[BITS_4], state=RunState.RUNNING, score=None, slices=(), cases_done=12
    )
    found = by_bits(precisions(screen))
    assert (found[8]["state"], found[8]["reason"]) == ("not_tested", "It has not been tested.")
    assert found[8]["memory_bytes"] == "8700000000"
    assert found[4]["state"] == "testing"
    assert "12 of 272" in found[4]["reason"]


def test_a_failed_test_says_why_and_an_older_good_one_counts(
    screen: TestClient, line: ComparedLine
) -> None:
    line.evaluation.tested(BITS_16, SCORES[BITS_16])
    failed: dict[str, Any] = {"state": RunState.FAILED, "score": None, "slices": ()}
    line.evaluation.tested(BITS_8, SCORES[BITS_8], failure_reason="The GPU was full.", **failed)
    line.evaluation.tested(BITS_4, SCORES[BITS_4])
    line.evaluation.tested(BITS_4, SCORES[BITS_4], failure_reason="The GPU was full.", **failed)
    found = by_bits(precisions(screen))
    assert (found[8]["state"], found[8]["reason"]) == ("failed", "The GPU was full.")
    assert found[4]["state"] == "tested"


def test_the_cases_of_the_newest_test_of_the_original_count(
    screen: TestClient, line: ComparedLine
) -> None:
    line.test_all_builds()
    version = line.evaluation.test_sets[CLAIMS_TEST_SET_ID].version
    line.evaluation.tested(BITS_16, SCORES[BITS_16], test_set_version=version + 1)
    found = precisions(screen)
    assert found["test"]["version"] == version + 1
    assert [it["state"] for it in found["builds"]] == ["tested", "other_test", "other_test"]


def test_without_a_test_of_the_original_there_is_no_change(
    screen: TestClient, line: ComparedLine
) -> None:
    line.evaluation.tested(BITS_8, SCORES[BITS_8])
    line.evaluation.tested(BITS_4, SCORES[BITS_4])
    found = by_bits(precisions(screen))
    assert found[16]["state"] == "not_tested"
    assert found[4]["score"]["passed"] == sum(SCORES[BITS_4].values())
    assert found[4]["change"] is None
    assert all(it["change"] is None for it in found[4]["slices"])


def test_tests_about_safety_say_nothing_about_right_answers(
    screen: TestClient, line: ComparedLine
) -> None:
    sets = line.evaluation.test_sets
    sets[SMALL_TEST_SET_ID] = replace(sets[SMALL_TEST_SET_ID], kind=TestSetKind.SAFETY)
    line.evaluation.tested(BITS_16, SCORES[BITS_16], test_set_id=SMALL_TEST_SET_ID)
    found = precisions(screen)
    assert found["test"] is None
    assert {it["state"] for it in found["builds"]} == {"not_tested"}


def test_a_link_can_name_a_smaller_build(screen: TestClient, line: ComparedLine) -> None:
    assert precisions(screen, version_id=BITS_4)["version_id"] == BITS_16
    unknown = "01900000-0000-7000-8000-00000000ffff"
    answer = screen.get(
        f"/api/v1/projects/lines/{CLAIMS_LINE_ID}/precisions", params={"version_id": unknown}
    )
    assert answer.status_code == 404
    assert answer.json()["code"] == "projects.build_not_found"


def test_a_deleted_version_keeps_its_place(screen: TestClient, line: ComparedLine) -> None:
    gone = "01900000-0000-7000-8000-00000000ffff"
    line.builds.change(8, version_id=gone)
    assert by_bits(precisions(screen))[8]["name"] == "a deleted version"


def test_no_build_and_no_module_that_makes_them(client: TestClient, line: ComparedLine) -> None:
    real_with_sample_data()
    line.provide()
    assert "does not make smaller builds" in precisions(client)["nothing"]["reason"]
    line.builds.all = line.builds.all[:1]
    registry.get(Projects).register(line.builds)
    assert "has a smaller build" in precisions(client)["nothing"]["reason"]


# --- A student and its teacher --------------------------------------------------------------------


def test_agreement_by_category_and_the_cases_where_only_one_is_right(
    screen: TestClient, line: ComparedLine
) -> None:
    run = line.distilled()
    found = teachers(screen)
    assert (found["teacher"], found["student"]) == ("Sample Teacher 70B", "v3")
    # The charts go into the evidence pack of this version.
    assert found["student_version_id"] == run.version_id is not None
    assert found["overall"] == {
        "cases": 272,
        "both_right": 202,
        "both_wrong": 38,
        "only_student": 9,
        "only_teacher": 23,
    }
    dental = next(it for it in found["slices"] if it["name"] == DENTAL)
    assert (dental["both_wrong"], dental["only_student"]) == (22, 2)
    assert next(it for it in found["slices"] if it["name"] == GLASS)["enough_cases"] is False
    for part in found["slices"]:
        four = ("both_right", "both_wrong", "only_student", "only_teacher")
        assert sum(part[name] for name in four) == part["cases"]


def test_agreement_by_step_comes_from_answers_that_were_held_back(
    screen: TestClient, line: ComparedLine
) -> None:
    run = line.distilled()
    checks = [
        event
        for event in line.training.written[str(run.training_run_id)]
        if isinstance(event, ValidationEvent)
    ]
    found = teachers(screen)
    assert [it["step"] for it in found["steps"]] == [it.step for it in checks]
    first = checks[0].loss
    assert first is not None
    assert found["steps"][0]["likelihood"] == pytest.approx(math.exp(-first))
    assert sum(it["is_result"] for it in found["steps"]) == 1
    assert found["held_back_rows"] > 0
    assert found["has_expert_rows"] is False


def test_a_teacher_without_token_scores_is_compared_by_its_written_answers_only(
    screen: TestClient, line: ComparedLine
) -> None:
    line.distilled()
    found = teachers(screen)
    assert found["has_token_scores"] is False
    assert found["token_steps"] == []
    assert found["steps"]


def test_token_scores_are_shown_when_the_training_reports_them(
    screen: TestClient, line: ComparedLine
) -> None:
    written = line.training.written
    run_id = str(line.distilled().training_run_id)
    written[run_id] = [
        event.model_copy(update={SAME_TOKENS: 0.75})
        if isinstance(event, ValidationEvent)
        else event
        for event in written[run_id]
    ]
    found = teachers(screen)
    assert found["has_token_scores"] is True
    assert {it["same"] for it in found["token_steps"]} == {0.75}


def test_a_teacher_that_scored_each_word_has_no_likelihood_of_its_answers(
    screen: TestClient, line: ComparedLine
) -> None:
    """It wrote no answers, and the loss of such a training is the distance of the two models."""
    spec = sample_distil_spec()
    scored = {**spec.distillation.model_dump(), "method": "on_policy", "on_policy": {}}
    scored |= {"temperature": 1.0, "show_passages": False}
    spec = replace(spec, distillation=Distillation.model_validate(scored))
    run_id = str(line.distilled(spec=spec).training_run_id)
    found = teachers(screen)
    assert (found["steps"], found["token_steps"]) == ([], [])
    assert "against questions that it did not learn from" in found["no_steps"]["reason"]

    events = line.training.written[run_id]
    line.training.written[run_id] = [
        event.model_copy(update={SAME_TOKENS: 0.5}) if isinstance(event, ValidationEvent) else event
        for event in events
    ]
    found = teachers(screen)
    assert (found["steps"], found["no_steps"]) == ([], None)
    assert sum(it["is_result"] for it in found["token_steps"]) == 1


def test_a_step_that_came_twice_counts_once_and_a_broken_loss_is_left_out(
    screen: TestClient, line: ComparedLine
) -> None:
    run = line.distilled()
    events = line.training.written[str(run.training_run_id)]
    checks = [event for event in events if isinstance(event, ValidationEvent)]
    again = checks[0].model_copy(update={"seq": events[-1].seq + 1, "loss": 0.5})
    broken = checks[1].model_copy(
        update={"seq": events[-1].seq + 2, "loss": None, "not_finite": ("loss",)}
    )
    events += [again, broken]
    steps = {it["step"]: it["likelihood"] for it in teachers(screen)["steps"]}
    assert steps[again.step] == pytest.approx(math.exp(-0.5))
    assert broken.step not in steps
    assert len(steps) == len(checks) - 1


def test_answers_of_people_are_named(screen: TestClient, line: ComparedLine) -> None:
    experts = ExpertRows(version_id="sample", digest="sha256:" + "a" * 64)
    line.distilled(spec=sample_distil_spec(experts=experts))
    assert teachers(screen)["has_expert_rows"] is True


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"final_test_id": None}, "has not been tested after its training"),
        ({"final_test_id": None, "state": DistilState.RUNNING}, "is tested after its training"),
        ({"teacher_test_id": None}, "no finished test of the teacher"),
        ({"teacher_test_id": "deleted"}, "no finished test of the teacher"),
    ],
)
def test_what_is_missing_is_said(
    screen: TestClient, line: ComparedLine, changes: dict[str, Any], words: str
) -> None:
    run = line.distilled(**changes)
    found = teachers(screen, run_id=run.id)
    assert words in found["no_cases"]["reason"]
    assert found["overall"] is None
    assert found["steps"], "the curve does not need the tests"


def test_two_versions_of_the_test_set_are_not_compared(
    screen: TestClient, line: ComparedLine
) -> None:
    other = line.evaluation.tested("teacher", SCORES[BITS_16], test_set_version=9)
    line.distilled(teacher_test_id=other.id)
    found = teachers(screen)
    assert found["overall"] is None
    assert "same version of the test set" in found["no_cases"]["next_step"]


def test_a_student_that_is_not_trained_yet(screen: TestClient, line: ComparedLine) -> None:
    line.distilled(training_run_id=None, final_test_id=None, state=DistilState.RUNNING)
    assert teachers(screen)["no_steps"]["reason"] == "The student is not trained yet."


def test_a_training_without_held_back_answers(screen: TestClient, line: ComparedLine) -> None:
    run = line.distilled()
    line.training.written[str(run.training_run_id)] = [
        it
        for it in line.training.written[str(run.training_run_id)]
        if not isinstance(it, ValidationEvent)
    ]
    found = teachers(screen)
    assert found["steps"] == []
    assert "did not learn from" in found["no_steps"]["reason"]


def test_a_line_without_a_distillation(screen: TestClient) -> None:
    found = teachers(screen)
    assert found["run_id"] is None
    assert "learned from a teacher" in found["no_cases"]["reason"]


def test_the_newest_tested_distillation_comes_first_and_each_can_be_chosen(
    screen: TestClient, line: ComparedLine
) -> None:
    done = line.distilled()
    new = line.distilled(final_test_id=None, state=DistilState.RUNNING)
    found = teachers(screen)
    assert found["run_id"] == done.id
    assert [it["id"] for it in found["runs"]] == [new.id, done.id]
    assert teachers(screen, run_id=new.id)["run_id"] == new.id


def test_a_distillation_of_another_line_is_not_shown(
    screen: TestClient, line: ComparedLine
) -> None:
    run = line.distilled()
    address = f"/api/v1/projects/lines/{FRAUD_LINE_ID}/student-and-teacher"
    assert screen.get(address, params={"run_id": run.id}).status_code == 404


# --- The files for the screen ---------------------------------------------------------------------


def test_the_samples_of_the_screen_are_what_the_engine_answers(
    screen: TestClient, line: ComparedLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tests of the screen use these files. `NX_WRITE_SAMPLES=1` writes them again."""
    monkeypatch.setattr(type(registry.current()), "source", lambda *_: "fake")
    line.test_all_builds()
    before = precisions(screen)
    line.distilled()
    found = {"precisions": before, "student-and-teacher": teachers(screen)}
    for name, value in found.items():
        check_sample(name, value)
