"""General skills after a distillation, and winning them back (DST-12).
ALL SCORES, ROWS AND MODELS HERE ARE MADE UP."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest
import yaml

from nx_engine.contracts.datasets import RowOrigin, Split
from nx_engine.contracts.distill import load_distil_file, ordinary_run_of
from nx_engine.contracts.evaluation import EvaluationRun, GateStatus, Subject, TestSetKind
from nx_engine.contracts.registry import Health, Version
from nx_engine.contracts.training import RunFileError
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill.prompts import GENERAL_PROMPTS
from nx_engine.modules.distill.service import service

from .conftest import Bench, Make, codes
from .stand_ins import version_of
from .test_comparison import _run_with, report_of, train, until_trained
from .test_own_teacher import with_adapters

__all__ = ["with_adapters"]  # every run here gets an adapter


class Skills:
    """What the tests of general skills give, for each version: before tuning and after."""

    def __init__(self, bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
        self._of: dict[str, tuple[int, int]] = {}
        self._bench = bench
        self._finish = bench.evaluation._finished
        monkeypatch.setattr(bench.evaluation, "_finished", self._finished)

    def give(self, version_id: str, *, before: int, after: int) -> None:
        """So many of 300."""
        self._of[version_id] = (before, after)

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        evaluation = self._bench.evaluation
        skills = self._of.get(run.subject.version_id or "")
        if evaluation.test_sets[run.test_set_id].kind is not TestSetKind.GENERAL or skills is None:
            return self._finish(run)
        its_task = evaluation._scripted.get(run.subject.version_id or "")
        evaluation.set_result(
            run.subject.version_id or "", passed=skills[1], cases=300, before=skills[0]
        )
        done = self._finish(run)
        if its_task is not None:
            evaluation._scripted[run.subject.version_id or ""] = its_task
        return done


@pytest.fixture
def skills(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> Skills:
    return Skills(bench, monkeypatch)


def student_of(bench: Bench, skills: Skills, choices: dict[str, Any], **result: int) -> Version:
    """A distillation up to its end. Its student passes `task` of 200 cases, and general skills go
    from `before` to `after`, of 300."""
    run = bench.start(choices)
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    return end_of_training(bench, skills, now["training_run_id"], **result)


def end_of_training(
    bench: Bench, skills: Skills, training_run_id: str, *, task: int, before: int, after: int
) -> Version:
    bench.training._worked[training_run_id] = 1e9
    version = bench.versions.register(version_of(bench.training.get_run(training_run_id)))
    bench.score(version.id, task)
    skills.give(version.id, before=before, after=after)
    service().flow.advance(_run_with(training_run_id))
    return version


def first_run_of(version: Version) -> dict[str, Any]:
    row = next(one for one in service().rows(CLAIMS_LINE_ID) if one.version_id == version.id)
    return {"id": row.id}


def repair_choices(bench: Bench, first: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """What the screen makes of the offer."""
    offer = bench.get(f"/runs/{first['id']}/repair")
    assert offer["problem"] is None, offer["problem"]
    prompts = bench.post("/prompt-sets/general", {"line_id": CLAIMS_LINE_ID})
    return {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "repairs_run_id": offer["first_run_id"],
        "teacher_id": offer["teacher_id"],
        "student_id": offer["teacher_id"],
        "prompt_set_id": prompts["id"],
        "expert_version_id": offer["expert_version_id"],
        "every_expert_row": True,
        "budget": {"amount": "25.00", "currency": "USD"},
    } | changes


# --- before and after a distillation --------------------------------------------------------------


def test_the_report_shows_general_skills_before_and_after(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    version = student_of(bench, skills, choices(), task=164, before=210, after=150)
    run = first_run_of(version)
    view = report_of(bench, run)
    general = view["general"]
    assert general["state"] == "done"
    assert general["headline"] == "General skills dropped from 70% to 50%."
    assert general["whole"]["scores"]["before_tuning"]["passed"] == 210
    assert general["whole"]["scores"]["distilled"]["passed"] == 150
    assert [one["name"] for one in general["skills"]] == [
        "Following instructions",
        "Language",
        "Simple reasoning",
    ]
    assert general["is_lost"] is True
    assert view["can_repair"] is True
    assert view["report"]["general"] == general, "the report keeps it"
    assert bench.get(f"/runs/{run['id']}")["state"] == "succeeded"


def test_skills_that_were_weak_before_are_not_lost(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    """The comparison begins where the model was, and not at a fixed floor."""
    version = student_of(bench, skills, choices(), task=164, before=60, after=60)
    general = report_of(bench, first_run_of(version))["general"]
    assert general["headline"].startswith("No clear drop in general skills: from 20% to 20%.")
    assert (general["is_lost"], general["lost"]) == (False, [])
    (note,) = general["notes"]
    assert "was weak before any tuning in “Following instructions” (20%)" in note
    assert "only a change since then counts" in note


def test_nobody_has_to_test_general_skills(bench: Bench, choices: Make, skills: Skills) -> None:
    body = choices(test_general_skills=False)
    assert "general_skills" not in bench.plan(body)["run_file"], "older files keep their digest"
    version = student_of(bench, skills, body, task=164, before=210, after=150)
    run = first_run_of(version)
    view = report_of(bench, run)
    assert (view["general"], view["can_repair"]) == (None, False)
    assert bench.get(f"/runs/{run['id']}/repair")["problem"]["code"] == (
        "distill.repair_needs_general_test"
    )

    # Somebody tests it later under Evaluation, and then the report knows it.
    test_set = bench.evaluation.add_general_set(CLAIMS_LINE_ID)
    bench.evaluation.run(test_set.id, Subject.version(version.id))
    view = report_of(bench, run)
    assert view["general"]["headline"] == "General skills dropped from 70% to 50%."
    assert view["can_repair"] is True


def test_a_general_test_that_fails_does_not_stop_the_report(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    run = until_trained(bench, choices())
    bench.evaluation.finish_at_once = False
    train(bench, run["training_run_id"], 164)
    now = bench.row(run["id"])
    bench.evaluation.finish(now.final_test_id or "")
    service().flow.advance(run["id"])
    now = bench.row(run["id"])
    assert (now.state, now.general_test_id is None) == ("running", False)
    bench.evaluation.finish(now.general_test_id or "", failure_reason="Sample: no memory.")
    service().flow.advance(run["id"])
    assert bench.get(f"/runs/{run['id']}")["state"] == "succeeded"
    view = report_of(bench, run)
    assert view["report"]["is_final"] is True
    assert view["general"]["state"] == "not_done"
    assert "did not finish. Sample: no memory." in view["general"]["reason"]
    assert "distill.general_test_left_out" in bench.security.audit.actions()


# --- the repair -----------------------------------------------------------------------------------


def lost(bench: Bench, skills: Skills, choices: Make) -> dict[str, Any]:
    return first_run_of(student_of(bench, skills, choices(), task=196, before=210, after=150))


def test_a_repair_goes_on_from_the_student_with_its_base_model_as_teacher(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = lost(bench, skills, choices)
    before = bench.row(first["id"])
    plan = bench.plan(repair_choices(bench, first))
    assert plan["can_start"], plan["problems"]
    spec = load_distil_file(plan["run_file"])
    choice = spec.distillation
    old = bench.training.get_run(before.training_run_id or "")
    assert (choice.teacher.id, spec.run.base_model.id) == (OPEN_STUDENT_ID, OPEN_STUDENT_ID)
    assert spec.run.start_from is not None
    assert spec.run.start_from.run_id == old.id
    assert spec.run.adapter == old.spec.adapter, "an adapter keeps its shape"
    assert choice.repairs is not None
    assert (choice.repairs.run_id, choice.repairs.version_id) == (first["id"], before.version_id)
    assert choice.general_skills is True
    assert choice.checks.longer_than_experts is None
    assert ordinary_run_of(spec) is None
    assert not [it for it in plan["warnings"] if "same model" in it]

    run = bench.start(repair_choices(bench, first))
    assert run["step"] == "answers", "both models have been tested in the first distillation"
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    # The rows: general answers of the base model, and those of the task as they were.
    rows = list(bench.datasets.iter_rows(now["dataset_version_id"], split=Split.TRAIN))
    of_the_task = list(bench.datasets.iter_rows(before.dataset_version_id or "", split=Split.TRAIN))
    teachers = Counter(row.teacher.model_id for row in rows if row.teacher)
    assert teachers[OPEN_TEACHER_ID] == len(of_the_task) > 0
    assert teachers[OPEN_STUDENT_ID] > 200
    assert {row.origin for row in rows} == {RowOrigin.TEACHER}, "nobody says that experts wrote it"


def repaired(
    bench: Bench, skills: Skills, first: dict[str, Any], **result: int
) -> tuple[dict[str, Any], Version]:
    run = bench.start(repair_choices(bench, first))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    version = end_of_training(bench, skills, now["training_run_id"], before=210, **result)
    return run, version


def test_the_report_shows_before_after_and_after_the_repair(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = lost(bench, skills, choices)
    run, version = repaired(bench, skills, first, task=196, after=205)
    view = report_of(bench, run)
    assert (view["report"], view["general"]) == (None, None)
    report = view["repair"]
    assert (report["is_final"], report["verdict"]) == (True, "won_back")
    whole = report["general"]["whole"]["scores"]
    assert {when: score["passed"] for when, score in whole.items()} == {
        "before_tuning": 210,
        "distilled": 150,
        "repaired": 205,
    }
    assert {when: score["passed"] for when, score in report["task"]["scores"].items()} == {
        "before_tuning": 110,
        "distilled": 196,
        "repaired": 196,
    }
    old = bench.row(first["id"]).version_id
    assert report["versions"] == {"distilled": old, "repaired": version.id}
    assert "Nothing was chosen for you" in report["next_step"]
    assert bench.versions.get(old or "").status == bench.versions.get(version.id).status
    # The first distillation says that there was one.
    (link,) = report_of(bench, first)["repairs"]
    assert (link["id"], link["headline"]) == (run["id"], report["headline"])
    last = bench.projects.entries[-1].event
    assert (last.outcome, last.run_id) == ("succeeded", run["id"])
    assert view["teacher_cost"]["test"]["entries"] == 0, "the first distillation paid that test"


def test_a_repair_that_harms_the_task_shows_both(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = lost(bench, skills, choices)
    run, _ = repaired(bench, skills, first, task=178, after=205)
    report = report_of(bench, run)["repair"]
    assert report["verdict"] == "task_worse"
    assert "cost the student a part of its task" in report["headline"]
    assert "from 98% to 89%" in report["headline"]
    assert "178 of 200 test cases (89%) after the repair" in report["detail"]
    assert "205 of 300 test cases (68.3%) after the repair" in report["detail"]
    assert "Nothing was chosen for you" in report["next_step"]
    assert bench.projects.entries[-1].event.outcome == "info"


def test_the_repaired_student_has_to_pass_the_rules_of_its_line_again(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = lost(bench, skills, choices)
    run, version = repaired(bench, skills, first, task=120, after=205)
    report = report_of(bench, run)["repair"]
    assert report["rules"]["distilled"]["passed"] is True
    assert report["rules"]["repaired"]["passed"] is False
    assert report["verdict"] == "rules_not_passed"
    assert "does not pass the rules of this model line" in report["headline"]
    # A gate that the first version has passed says nothing about the new one.
    assert bench.evaluation.gate(version.id).status is GateStatus.NOT_MEASURED


def test_a_repair_that_wins_nothing_back_says_so(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = lost(bench, skills, choices)
    run, _ = repaired(bench, skills, first, task=196, after=151)
    assert report_of(bench, run)["repair"]["verdict"] == "not_won_back"


def test_a_repair_waits_when_general_skills_cannot_be_tested(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    """Without that test nobody would know what the repair did."""
    first = lost(bench, skills, choices)
    run = bench.start(repair_choices(bench, first))
    bench.jobs.run_all()
    now = bench.get(f"/runs/{run['id']}")
    bench.evaluation.finish_at_once = False
    end_of_training(bench, skills, now["training_run_id"], task=196, before=210, after=205)
    bench.evaluation.finish(bench.row(run["id"]).final_test_id or "")
    service().flow.advance(run["id"])
    working = report_of(bench, run)["repair"]
    assert (working["is_final"], working["general"]["state"]) == (False, "working")
    assert working["headline"] == "The general skills of the repaired student are tested now."
    first_try = bench.row(run["id"]).general_test_id or ""
    bench.evaluation.finish(first_try, failure_reason="Sample: no memory.")
    service().flow.advance(run["id"])
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["code"]) == ("paused", "general_test_failed")
    assert "Sample: no memory." in now["reason"]

    bench.evaluation.finish_at_once = True
    bench.post(f"/runs/{run['id']}/go-on", {})
    assert bench.get(f"/runs/{run['id']}")["state"] == "succeeded"
    assert bench.row(run["id"]).general_test_id != first_try
    assert report_of(bench, run)["repair"]["verdict"] == "won_back"


# --- what stops a repair ----------------------------------------------------------------------


def test_a_repair_needs_a_student_that_is_there(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = lost(bench, skills, choices)
    body = repair_choices(bench, first)
    row = bench.row(first["id"])
    assert row.version_id is not None

    other = bench.plan(body | {"teacher_id": OPEN_TEACHER_ID})
    assert codes(other) == ["distill.repair_needs_the_base_model"]
    student = bench.plan(body | {"student_id": OPEN_TEACHER_ID, "teacher_id": OPEN_TEACHER_ID})
    assert "distill.repair_of_something_else" in codes(student)

    bench.versions._update(row.version_id, health=Health.DELETED)
    assert codes(bench.plan(body)) == ["distill.repair_version_out_of_use"]
    offer = bench.get(f"/runs/{first['id']}/repair")
    assert offer["problem"]["code"] == "distill.repair_version_out_of_use"
    missing = bench.post("/plan", body | {"repairs_run_id": row.version_id}, status=404)
    assert "no such distillation" in missing["detail"]


def test_a_distillation_that_runs_cannot_be_repaired(bench: Bench, choices: Make) -> None:
    run = bench.start(choices())
    offer = bench.get(f"/runs/{run['id']}/repair")
    assert offer["problem"]["code"] == "distill.repair_too_early"


def test_a_repair_without_a_loss_or_without_the_task_warns(
    bench: Bench, choices: Make, skills: Skills
) -> None:
    first = first_run_of(student_of(bench, skills, choices(), task=196, before=210, after=210))
    warnings = bench.plan(repair_choices(bench, first, expert_version_id=None))["warnings"]
    assert [it for it in warnings if "no clear drop in general skills" in it]
    assert [it for it in warnings if "can forget a part of it" in it]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"method": "on_policy"}, "written_answers"),
        ({"general_skills": False}, "general_skills must be true"),
        ({"checks": {"longer_than_experts": 3}}, "checks.longer_than_experts must be empty"),
        ({"ordinary": {"version_id": "x", "digest": "d" * 64}}, "ordinary must be empty"),
    ],
)
def test_a_file_that_makes_no_sense_as_a_repair(
    bench: Bench, choices: Make, skills: Skills, change: dict[str, Any], said: str
) -> None:
    first = lost(bench, skills, choices)
    raw = yaml.safe_load(bench.plan(repair_choices(bench, first))["run_file"])
    with pytest.raises(RunFileError) as error:
        load_distil_file(yaml.safe_dump(raw | {"distillation": raw["distillation"] | change}))
    assert said in " ".join(problem.problem for problem in error.value.problems)


# --- the general prompts --------------------------------------------------------------------------


def test_the_general_prompts_ship_with_their_sources(bench: Bench) -> None:
    shipped = json.loads(GENERAL_PROMPTS.read_text(encoding="utf-8"))
    assert len(shipped["prompts"]) == 300
    for source in shipped["sources"].values():
        assert source["licence"] in ("Apache-2.0", "MIT")
        assert source["url"].startswith("https://")
        assert len(source["sha256"]) == 64
    assert {one["source"] for one in shipped["prompts"]} == set(shipped["sources"])
    notice = (GENERAL_PROMPTS.parent / "NOTICE.txt").read_text(encoding="utf-8")
    for source in shipped["sources"].values():
        assert source["name"] in notice
        assert source["url"] in notice


def test_a_model_line_gets_the_general_prompts_once(bench: Bench) -> None:
    first = bench.post("/prompt-sets/general", {"line_id": CLAIMS_LINE_ID})
    assert (first["source"], first["count"]) == ("general", 300)
    assert bench.post("/prompt-sets/general", {"line_id": CLAIMS_LINE_ID})["id"] == first["id"]
    general = [
        one
        for one in bench.evaluation.list_test_sets(CLAIMS_LINE_ID)
        if one.kind is TestSetKind.GENERAL
    ]
    assert len(general) == 1, "so that no question of that test is among the prompts"
