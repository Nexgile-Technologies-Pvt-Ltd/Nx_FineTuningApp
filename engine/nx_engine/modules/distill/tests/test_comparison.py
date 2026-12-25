"""The last step: the student is tested, an ordinary fine-tune beside it, and then the report
(DST-7, DST-8). ALL SCORES, PRICES AND ROWS HERE ARE MADE UP."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    GroupBy,
    SourceKind,
)
from nx_engine.contracts.datasets import NewRow, RowOrigin, TestCase
from nx_engine.contracts.distill import load_distil_file, ordinary_run_of
from nx_engine.contracts.evaluation import RUN_FINISHED_TOPIC, TestSet
from nx_engine.contracts.pricing import GpuUsage, TokenUsage
from nx_engine.contracts.registry import (
    TOPIC_VERSION_REGISTERED,
    Version,
)
from nx_engine.contracts.training import RUN_FINISHED, RunSpec
from nx_engine.contracts.training import RunState as TrainingState
from nx_engine.core import events
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.fakes.pricing import SAMPLE_GPU, SAMPLE_OWN_GPU
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill.service import service

from .conftest import Bench, Make, codes
from .stand_ins import HOSTED_ID, version_of
from .test_answers import frozen, prompts_from, question_row
from .test_first_step import wait


def by_people(count: int = 40, **values: Any) -> list[NewRow]:
    return [
        question_row(f"Sample question {n:05d} for a person?", f"A person says {n}.", **values)
        for n in range(count)
    ]


def until_trained(bench: Bench, choices: dict[str, Any]) -> dict[str, Any]:
    """Everything up to the training of the student, which has not ended yet."""
    run = bench.start(choices)
    bench.jobs.run_all()
    now: dict[str, Any] = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    return now


def register(bench: Bench, training_run_id: str, passed: int) -> Version:
    """What the registry does when a training has succeeded. The version passes so many of 200."""
    version = bench.versions.register(version_of(bench.training.get_run(training_run_id)))
    bench.score(version.id, passed)
    return version


def train(bench: Bench, training_run_id: str, passed: int) -> Version:
    """The training succeeds, and the registry makes a version of it."""
    bench.training._change(training_run_id, state=TrainingState.SUCCEEDED)
    version = register(bench, training_run_id, passed)
    service().flow.advance(_run_with(training_run_id))
    return version


def _run_with(training_run_id: str) -> str:
    return next(
        row.id
        for row in service().unfinished()
        if training_run_id in (row.training_run_id, row.ordinary_run_id)
    )


def report_of(bench: Bench, run: dict[str, Any]) -> dict[str, Any]:
    view: dict[str, Any] = bench.get(f"/runs/{run['id']}/report")
    return view


def column(view: dict[str, Any], role: str) -> dict[str, Any]:
    found: dict[str, Any] = next(one for one in view["report"]["columns"] if one["role"] == role)
    return found


# --- all four -------------------------------------------------------------------------------


def test_from_the_training_to_the_report(bench: Bench, choices: Make) -> None:
    dataset = frozen(bench, by_people(), "Sample answers")
    body = choices(prompts_from(bench, dataset))
    plan = bench.plan(body)
    assert plan["ordinary"] == {
        "version_id": dataset,
        "name": "Sample answers, version 1",
        "rows": 40,
    }
    assert plan["why_no_ordinary"] is None
    assert plan["estimate"]["ordinary"]["rows"] == 40
    assert "both trainings" in plan["estimate"]["total"]["basis"]

    run = until_trained(bench, body)
    before = report_of(bench, run)
    assert before["report"] is None, "there is nothing to compare yet"
    student = train(bench, run["training_run_id"], 164)

    # The student has its result, and the ordinary fine-tune trains now.
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"], now["version_id"]) == ("running", "report", student.id)
    view = report_of(bench, run)
    assert (view["report"]["is_final"], view["can_do_without_ordinary"]) == (False, True)
    assert column(view, "student")["score"]["passed"] == 164
    assert column(view, "ordinary")["state"] == "working"
    assert view["report"]["headline"] == "The ordinary fine-tune is trained now."
    ordinary_run_id = column(view, "ordinary")["training_run_id"]
    spec = bench.training.get_run(ordinary_run_id).spec
    of_student = bench.training.get_run(run["training_run_id"]).spec
    assert spec.stages[0].dataset.version_id == dataset
    same: dict[str, Any] = {"name": spec.name, "stages": spec.stages}
    if "distillation" in RunSpec.model_fields:
        same["distillation"] = None  # the ordinary fine-tune has no teacher
    assert of_student.model_copy(update=same) == spec, "only the dataset and the name differ"
    assert spec.stages[0].settings == of_student.stages[0].settings

    ordinary = train(bench, ordinary_run_id, 140)
    now = bench.get(f"/runs/{run['id']}")
    assert (now["state"], now["ended_at"] is None) == ("succeeded", False)
    assert now["headline"] == "The student closed 77% of the gap to Sample Open Teacher 30B."
    view = report_of(bench, run)
    report = view["report"]
    assert (report["is_final"], report["verdict"]) == (True, "gap_closed")
    # By hand: 164 - 110 = 54 of 180 - 110 = 70 cases.
    assert report["closed"]["percent"] == 77.1
    assert [one["score"]["passed"] for one in report["columns"]] == [110, 140, 164, 180]
    assert column(view, "ordinary")["version_id"] == ordinary.id
    assert column(view, "ordinary")["rows"] == 40
    assert column(view, "student")["rows"] == 38  # 40 questions, 2 of them for validation
    assert view["can_do_without_ordinary"] is False
    assert bench.security.audit.actions()[-1] == "distill.run_finished"
    last = bench.projects.entries[-1].event
    assert last.outcome == "succeeded"
    assert "closed 77% of the gap" in last.summary


def test_all_four_answer_the_same_version_of_the_same_test_set(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when somebody adds cases to the test set while the student is trained. The graders
    belong to the version of the test set."""
    dataset = frozen(bench, by_people())
    run = until_trained(bench, choices(ordinary_version_id=dataset))
    row = bench.row(run["id"])
    assert row.test_set_id is not None
    old = bench.evaluation.test_sets[row.test_set_id]
    get = bench.evaluation.get_test_set

    def with_more_cases(test_set_id: str, *, version: int | None = None) -> TestSet:
        return replace(get(test_set_id), version=version or old.version + 7)

    monkeypatch.setattr(bench.evaluation, "get_test_set", with_more_cases)
    train(bench, run["training_run_id"], 164)
    train(bench, column(report_of(bench, run), "ordinary")["training_run_id"], 140)
    view = report_of(bench, run)
    tests = [bench.evaluation.get_run(one["test_run_id"]) for one in view["report"]["columns"]]
    assert len({test.id for test in tests}) == 4
    assert {(test.test_set_id, test.test_set_version) for test in tests} == {
        (old.id, row.test_set_version)
    }
    assert not any(test.included_blind for test in tests)
    assert view["report"]["test_set_version"] == row.test_set_version


# --- the ordinary fine-tune --------------------------------------------------------------------


def test_no_answers_of_people(bench: Bench, choices: Make) -> None:
    """The prompts come from a file, and there are no expert rows."""
    body = choices()
    plan = bench.plan(body)
    assert plan["can_start"]
    assert (plan["ordinary"], plan["estimate"]["ordinary"]) == (None, None)
    assert plan["why_no_ordinary"].startswith("Neither the prompts nor the expert rows")
    run = until_trained(bench, body)
    train(bench, run["training_run_id"], 164)
    view = report_of(bench, run)
    assert bench.get(f"/runs/{run['id']}")["state"] == "succeeded"
    ordinary = column(view, "ordinary")
    assert (ordinary["state"], ordinary["score"]) == ("not_possible", None)
    assert ordinary["reason"].startswith("There are no answers of people to train on.")
    assert "freeze it" in ordinary["next_step"]
    assert view["report"]["closed"]["percent"] == 77.1
    assert len(bench.training.list_runs(CLAIMS_LINE_ID)) == 1


def test_somebody_can_do_without_it_from_the_start(bench: Bench, choices: Make) -> None:
    dataset = frozen(bench, by_people(), "Sample answers")
    body = choices(prompts_from(bench, dataset), compare_with_ordinary=False)
    plan = bench.plan(body)
    assert (plan["ordinary"], plan["why_no_ordinary"]) == (None, None)
    run = until_trained(bench, body)
    train(bench, run["training_run_id"], 164)
    ordinary = column(report_of(bench, run), "ordinary")
    assert ordinary["state"] == "not_done"
    assert "although “Sample answers, version 1” has 40 answers" in ordinary["reason"]


def test_somebody_can_stop_waiting_for_it(bench: Bench, choices: Make) -> None:
    run = until_trained(bench, choices(ordinary_version_id=frozen(bench, by_people())))
    bench.post(f"/runs/{run['id']}/without-ordinary", status=409)  # The student comes first.
    train(bench, run["training_run_id"], 164)
    ordinary_id = column(report_of(bench, run), "ordinary")["training_run_id"]
    done = bench.post(f"/runs/{run['id']}/without-ordinary")
    assert done["state"] == "succeeded"
    assert bench.training.get_run(ordinary_id).state is TrainingState.CANCELLED
    ordinary = column(report_of(bench, run), "ordinary")
    assert (ordinary["state"], ordinary["reason"]) == (
        "not_done",
        "Somebody did not want to wait for it.",
    )
    assert "distill.ordinary_left_out" in bench.security.audit.actions()
    bench.post(f"/runs/{run['id']}/without-ordinary", status=409)


def test_its_failure_does_not_stop_the_report(bench: Bench, choices: Make) -> None:
    run = until_trained(bench, choices(ordinary_version_id=frozen(bench, by_people())))
    train(bench, run["training_run_id"], 164)
    ordinary_id = column(report_of(bench, run), "ordinary")["training_run_id"]
    bench.training._change(
        ordinary_id, state=TrainingState.FAILED, reason="Sample: out of memory.", next_step="Wait."
    )
    events.publish(RUN_FINISHED, {"run_id": ordinary_id, "line_id": CLAIMS_LINE_ID})
    wait(lambda: bench.get(f"/runs/{run['id']}")["state"] == "succeeded")
    view = report_of(bench, run)
    ordinary = column(view, "ordinary")
    assert (ordinary["state"], ordinary["reason"], ordinary["next_step"]) == (
        "not_done",
        "Its training failed. Sample: out of memory.",
        "Wait.",
    )
    assert view["report"]["verdict"] == "gap_closed"
    assert any("no ordinary fine-tune" in note for note in view["report"]["notes"])


def test_the_same_training_is_not_paid_for_twice(bench: Bench, choices: Make) -> None:
    """Somebody has tuned this model on these answers before, with the same settings."""
    dataset = frozen(bench, by_people())
    body = choices(ordinary_version_id=dataset)
    spec = ordinary_run_of(load_distil_file(bench.plan(body)["run_file"]))
    assert spec is not None
    earlier = bench.training.launch(
        spec.model_copy(update={"name": "Sample: tuned last week"}),
        project_id=CLAIMS_PROJECT_ID,
        line_id=CLAIMS_LINE_ID,
    )
    bench.training._change(earlier.id, state=TrainingState.SUCCEEDED)
    version = register(bench, earlier.id, 162)
    run = until_trained(bench, body)
    train(bench, run["training_run_id"], 164)
    assert bench.get(f"/runs/{run['id']}")["state"] == "succeeded"
    view = report_of(bench, run)
    assert column(view, "ordinary")["version_id"] == version.id
    assert view["report"]["verdict"] == "ordinary_as_good"
    assert len(bench.training.list_runs(CLAIMS_LINE_ID)) == 2


def test_a_dataset_that_would_not_be_fair(bench: Bench, choices: Make) -> None:
    record = next(iter(bench.datasets.rows.values()))[0].teacher
    by_model = frozen(bench, by_people(origin=RowOrigin.TEACHER, teacher=record), "Sample model")
    plan = bench.plan(choices(ordinary_version_id=by_model))
    assert codes(plan) == ["distill.ordinary_not_usable"]
    assert "a model wrote 40 rows that nobody approved" in plan["problems"][0]["detail"]

    dataset = frozen(bench, by_people(), "Sample tested")
    bench.datasets._cases["sample"] = (
        CLAIMS_LINE_ID,
        [TestCase(case_id="sample", question="Sample question 00003 for a person?")],
    )
    plan = bench.plan(choices(ordinary_version_id=dataset))
    assert codes(plan) == ["distill.ordinary_not_usable"]
    assert "1 row asks the same as the test set" in plan["problems"][0]["detail"]

    draft = bench.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample draft")
    plan = bench.plan(choices(ordinary_version_id=draft.id))
    assert codes(plan) == ["distill.dataset_not_frozen"]


def test_few_answers_are_not_suggested(bench: Bench, choices: Make) -> None:
    dataset = frozen(bench, by_people(5), "Sample few")
    plan = bench.plan(choices(prompts_from(bench, dataset)))
    assert plan["ordinary"] is None
    assert "has only 5 answers that people wrote" in plan["why_no_ordinary"]
    assert bench.plan(choices(ordinary_version_id=dataset))["ordinary"]["rows"] == 5


def test_expert_rows_serve_too(bench: Bench, choices: Make) -> None:
    experts = frozen(bench, by_people(origin=RowOrigin.PERSON), "Sample experts")
    plan = bench.plan(choices(expert_version_id=experts))
    assert plan["ordinary"]["version_id"] == experts


# --- things that go wrong -------------------------------------------------------------------------


def test_the_test_of_the_student_can_run_again(bench: Bench, choices: Make) -> None:
    run = until_trained(bench, choices())
    bench.evaluation.finish_at_once = False
    train(bench, run["training_run_id"], 164)
    view = report_of(bench, run)
    assert view["report"]["headline"] == "The student is tested now."
    first = column(view, "student")["test_run_id"]
    bench.evaluation.finish(first, failure_reason="Sample: the server stopped.")
    events.publish(RUN_FINISHED_TOPIC, {"run_id": first})
    wait(lambda: bench.get(f"/runs/{run['id']}")["state"] == "paused")
    now = bench.get(f"/runs/{run['id']}")
    assert (now["code"], now["step"]) == ("final_test_failed", "report")
    assert "Sample: the server stopped." in now["reason"]
    assert now["training_run_id"] == run["training_run_id"], "nothing is trained again"
    bench.post(f"/runs/{run['id']}/go-on", {})
    second = column(report_of(bench, run), "student")["test_run_id"]
    assert second not in (first, None)
    bench.evaluation.finish(second)
    events.publish(RUN_FINISHED_TOPIC, {"run_id": second})
    wait(lambda: bench.row(run["id"]).general_test_id is not None)
    general = bench.row(run["id"]).general_test_id or ""
    assert report_of(bench, run)["general"]["state"] == "working"
    bench.evaluation.finish(general)
    events.publish(RUN_FINISHED_TOPIC, {"run_id": general})
    wait(lambda: bench.get(f"/runs/{run['id']}")["state"] == "succeeded")


def test_the_version_can_arrive_later_than_the_end_of_the_training(
    bench: Bench, choices: Make
) -> None:
    run = until_trained(bench, choices())
    bench.training._change(run["training_run_id"], state=TrainingState.SUCCEEDED)
    events.publish(RUN_FINISHED, {"run_id": run["training_run_id"], "line_id": CLAIMS_LINE_ID})
    wait(lambda: bench.get(f"/runs/{run['id']}")["step"] == "report")
    waits = report_of(bench, run)["report"]
    assert "waits for its place in the model registry" in waits["headline"]
    version = register(bench, run["training_run_id"], 90)
    events.publish(TOPIC_VERSION_REGISTERED, {"version_id": version.id, "line_id": CLAIMS_LINE_ID})
    wait(lambda: bench.get(f"/runs/{run['id']}")["state"] == "succeeded")
    report = report_of(bench, run)["report"]
    assert (report["verdict"], report["headline"]) == ("student_worse", "The student got worse.")
    assert bench.projects.entries[-1].event.outcome == "info"


def test_a_cancel_stops_what_runs_for_the_comparison(bench: Bench, choices: Make) -> None:
    run = until_trained(bench, choices(ordinary_version_id=frozen(bench, by_people())))
    train(bench, run["training_run_id"], 164)
    ordinary_id = column(report_of(bench, run), "ordinary")["training_run_id"]
    assert bench.post(f"/runs/{run['id']}/cancel")["state"] == "cancelled"
    assert bench.training.get_run(ordinary_id).state is TrainingState.CANCELLED
    assert bench.versions.find_by_run(run["training_run_id"]) is not None, "the student stays"


# --- what the teacher cost ---------------------------------------------------------------------------


def test_the_cost_of_the_teacher_is_what_the_ledger_says(bench: Bench, choices: Make) -> None:
    bench.catalogue.approve(HOSTED_ID)
    run = until_trained(bench, choices(20, teacher_id=HOSTED_ID))
    test_id = bench.row(run["id"]).teacher_test_id
    assert test_id is not None

    def use(job_id: str, key: str, item: str, activity: Activity, usage: Any, path: str) -> None:
        bench.cost.record(
            CostEntry(
                key=f"sample-{key}",
                occurred_at=utc_now(),
                scope=CostScope(activity=activity, project_id=CLAIMS_PROJECT_ID, job_id=job_id),
                source=CostSource(SourceKind.JOB, job_id),
                item=item,
                path=path,
                usage=usage,
            )
        )

    sold = "direct:sample-provider"  # 1.00 for a million tokens in, 10.00 for a million out
    earlier = report_of(bench, run)["teacher_cost"]["answers"]
    use(run["id"], "1", HOSTED_ID, Activity.GENERATION, TokenUsage(2_000_000, 300_000), sold)
    use(run["id"], "2", "sample-gpu", Activity.GENERATION, GpuUsage(1, 5400), THIS_COMPUTER)
    use(run["id"], "3", "no-price", Activity.GENERATION, TokenUsage(10, 10), sold)
    use(test_id, "4", HOSTED_ID, Activity.EVALUATION, TokenUsage(100_000, 50_000), sold)
    use(test_id, "5", OPEN_TEACHER_ID, Activity.EVALUATION, TokenUsage(7, 7), THIS_COMPUTER)
    use("another-job", "6", HOSTED_ID, Activity.GENERATION, TokenUsage(9, 9), sold)

    cost = report_of(bench, run)["teacher_cost"]
    total = bench.cost.totals(GroupBy.NOTHING, CostFilter(job_id=run["id"])).total
    answers = cost["answers"]
    assert int(answers["input_tokens"]) == total.input_tokens
    assert int(answers["output_tokens"]) == total.output_tokens
    assert int(answers["output_tokens"]) - int(earlier["output_tokens"]) == 300_010
    assert int(answers["gpu_seconds"]) == total.gpu_seconds == 5400
    assert [(int(one["micros"]), one["currency"]) for one in answers["amounts"]] == [
        (one.rounded().micros, one.currency) for one in total.amounts
    ]
    assert (answers["open_entries"], cost["open_entries"]) == (1, 1)
    # By hand: 0.1 for the tokens in, and 0.5 for the tokens out. The judge does not count.
    assert int(cost["test"]["input_tokens"]) == 100_000
    assert [int(one["micros"]) for one in cost["test"]["amounts"]] == [600_000]
    assert int(cost["total"][0]["micros"]) == int(answers["amounts"][0]["micros"]) + 600_000
    assert "A provider runs" in cost["hosting"]


def test_the_test_of_a_teacher_by_the_hour_counts_its_hours(bench: Bench, choices: Make) -> None:
    run = until_trained(bench, choices(20))
    test_id = bench.row(run["id"]).teacher_test_id
    assert test_id is not None
    bench.cost.record(
        CostEntry(
            key="sample-hours",
            occurred_at=utc_now(),
            scope=CostScope(
                activity=Activity.EVALUATION, project_id=CLAIMS_PROJECT_ID, job_id=test_id
            ),
            source=CostSource(SourceKind.JOB, test_id),
            item=SAMPLE_GPU,  # 4.00 an hour
            path=SAMPLE_OWN_GPU,
            usage=GpuUsage(1, 900),
        )
    )
    cost = report_of(bench, run)["teacher_cost"]
    assert int(cost["test"]["gpu_seconds"]) == 900
    assert [int(one["micros"]) for one in cost["test"]["amounts"]] == [1_000_000]
    assert "includes a judge that runs on the same kind of GPU" in cost["hosting"]
