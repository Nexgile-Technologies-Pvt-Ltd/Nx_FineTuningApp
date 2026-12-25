"""On-policy distillation: the student writes, and the teacher scores each word (E13.5, #117).
ALL MODELS, NUMBERS AND TEXTS HERE ARE MADE UP."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from nx_engine.contracts.compute import Estimate, FitResult, Workload
from nx_engine.contracts.cost import Activity, CostEntry, CostScope, CostSource, SourceKind
from nx_engine.contracts.datasets import Datasets, RowOrigin, Split, TestCase, VersionState
from nx_engine.contracts.distill import (
    ON_POLICY_STAGE,
    DistilSpec,
    load_distil_file,
    on_policy_is_there,
    ordinary_run_of,
)
from nx_engine.contracts.pricing import GpuUsage
from nx_engine.contracts.registry import GateKind
from nx_engine.contracts.training import DatasetRef, Method, RunFileError
from nx_engine.contracts.training import RunState as TrainingState
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.distill import sample_distil_spec
from nx_engine.fakes.pricing import SAMPLE_GPU, SAMPLE_OWN_GPU
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill.service import service

from .conftest import Bench, Make, codes
from .stand_ins import HOSTED_ID
from .test_answers import frozen, question_row
from .test_comparison import column, report_of, train
from .test_vocabulary import WORDS, give_words

needs_the_trainer = pytest.mark.skipif(
    not on_policy_is_there(),
    reason="`training` (#14) and `datasets` (#11) of this version do not know the method yet",
)


@pytest.fixture
def ready(bench: Bench) -> Bench:
    """The teacher and the student have the same words."""
    for model in (OPEN_TEACHER_ID, OPEN_STUDENT_ID):
        give_words(bench.catalogue, model)
    return bench


@pytest.fixture
def on_policy(choices: Make) -> Make:
    def make(prompts: int | str = 40, **changes: Any) -> dict[str, Any]:
        return choices(prompts, **{"method": "on_policy", **changes})

    return make


# --- the run file ------------------------------------------------------------------------------


def on_policy_file(**changes: Any) -> str:
    raw = yaml.safe_load(sample_distil_spec().dump())
    raw["stages"][0]["method"] = ON_POLICY_STAGE
    section = raw["distillation"] | {"method": "on_policy"}
    for name in ("temperature", "show_passages", "experts"):
        section.pop(name, None)
    return yaml.safe_dump(raw | {"distillation": section | changes})


@pytest.mark.skipif(on_policy_is_there(), reason="this version can do it")
def test_a_version_without_the_trainer_says_so(ready: Bench, on_policy: Make) -> None:
    with pytest.raises(RunFileError) as error:
        load_distil_file(on_policy_file())
    (problem,) = error.value.problems
    assert problem.field == "distillation.method"
    assert "Use written_answers" in problem.problem
    refused = ready.post("/plan", on_policy(), status=422)
    assert refused["code"] == "distill.on_policy_not_there"
    options = ready.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert options["can_be_on_policy"] is False


@needs_the_trainer
def test_the_file_has_the_teacher_once(ready: Bench, on_policy: Make) -> None:
    text = ready.plan(on_policy())["run_file"]
    raw = yaml.safe_load(text)
    assert raw["stages"][0]["method"] == ON_POLICY_STAGE
    assert "teacher" not in raw["stages"][0], "it is in the section `distillation`"
    assert raw["distillation"]["on_policy"] == {"divergence": "reverse_kl", "teacher_bits": 16}
    assert raw["distillation"]["temperature"] == 1.0
    spec = load_distil_file(text)
    assert (spec.dump(), spec.digest) == (text, load_distil_file(text).digest)
    run = spec.with_dataset(DatasetRef(version_id="sample-version", digest="d" * 64))
    stage = run.model_dump(mode="json")["stages"][0]
    assert stage["dataset"]["version_id"] == "sample-version"
    assert stage["teacher"] == {
        "model": {
            "id": OPEN_TEACHER_ID,
            "commit": ready.catalogue.get_model(OPEN_TEACHER_ID).revision,
        },
        "adapter": None,
        "weights_bits": 16,
        "divergence": "reverse_kl",
        "temperature": 1.0,
        "longest_answer": 1024,
    }


@needs_the_trainer
def test_the_ordinary_fine_tune_has_no_teacher(ready: Bench, on_policy: Make) -> None:
    people = frozen(ready, [question_row(f"Sample {n}?", f"{n}.") for n in range(30)])
    body = on_policy(ordinary_version_id=people)
    ordinary = ordinary_run_of(load_distil_file(ready.plan(body)["run_file"]))
    assert ordinary is not None
    stage = ordinary.model_dump(mode="json")["stages"][0]
    assert (stage["method"], stage.get("teacher")) == (Method.SFT, None)


@needs_the_trainer
@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"temperature": 0}, "temperature must be more than 0"),
        ({"answers_per_prompt": 2}, "answers_per_prompt must be 1"),
        ({"show_passages": True}, "show_passages must be false"),
        ({"keep_reasoning": True}, "keep_reasoning must be false"),
        ({"checks": {"judge_id": "sample"}}, "checks.judge_id must be empty"),
        ({"teacher": {"id": HOSTED_ID}}, "teacher.commit is needed"),
        ({"on_policy": None}, "on_policy is needed"),
        ({"method": "written_answers", "on_policy": {}}, "on_policy has no meaning"),
    ],
)
def test_what_means_nothing_is_refused(change: dict[str, Any], said: str) -> None:
    with pytest.raises(RunFileError) as error:
        load_distil_file(on_policy_file(**change))
    assert any(said in problem.problem for problem in error.value.problems), error.value.problems


@needs_the_trainer
def test_a_stage_that_does_not_belong_to_the_method_is_refused() -> None:
    raw = yaml.safe_load(on_policy_file())
    raw["stages"][0] |= {"method": "sft", "teacher": {"model": {}}}
    with pytest.raises(RunFileError) as error:
        DistilSpec.parse(raw)
    assert {problem.field for problem in error.value.problems} == {
        "stages[0].method",
        "stages[0].teacher",
    }


# --- before the start --------------------------------------------------------------------------


@needs_the_trainer
def test_a_pair_that_shares_its_words_can_start(ready: Bench, on_policy: Make) -> None:
    plan = ready.plan(on_policy())
    assert (plan["can_start"], plan["can_write_answers"]) == (True, False), plan["problems"]
    teacher = plan["estimate"]["teacher"]
    assert (teacher["prompts"], teacher["answers"], teacher["cost"]["high_micros"]) == (40, 0, "0")
    assert "its time is part of the training" in teacher["cost"]["basis"]
    options = ready.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert options["can_be_on_policy"] is True
    assert options["defaults"]["on_policy"] == {"divergence": "reverse_kl", "teacher_bits": 16}


@needs_the_trainer
def test_other_words_block_it_and_written_answers_are_offered(
    ready: Bench, on_policy: Make
) -> None:
    """The first criterion. The two have the same number of words."""
    give_words(ready.catalogue, OPEN_TEACHER_ID, (*WORDS[:-2], WORDS[-1], WORDS[-2]))
    body = on_policy()
    plan = ready.plan(body)
    assert codes(plan) == ["distill.other_vocabulary"]
    assert (plan["can_start"], plan["can_write_answers"]) == (False, True)
    assert "written answers" in plan["problems"][0]["next_step"]
    refused = ready.post("/runs", {"choices": body, "confirmed": plan["digest"]}, status=409)
    assert refused["code"] == "distill.other_vocabulary"
    assert ready.plan(body | {"method": "written_answers"})["can_start"]


@needs_the_trainer
def test_only_teachers_with_the_same_words_are_suggested(ready: Bench, on_policy: Make) -> None:
    ready.catalogue.approve(HOSTED_ID)
    give_words(ready.catalogue, OPEN_TEACHER_ID, WORDS[:3])
    assert ready.plan(on_policy())["alternatives"] == []


@needs_the_trainer
def test_a_teacher_without_scores_is_not_offered(ready: Bench, on_policy: Make) -> None:
    ready.catalogue.approve(HOSTED_ID)
    refused = ready.post("/plan", on_policy(teacher_id=HOSTED_ID), status=422)
    assert refused["code"] == "distill.no_token_scores"
    assert "written answers" in refused["next_step"]


@needs_the_trainer
@pytest.mark.parametrize("missing", [OPEN_TEACHER_ID, OPEN_STUDENT_ID])
def test_the_files_of_both_have_to_be_here(ready: Bench, on_policy: Make, missing: str) -> None:
    """Without them nobody can compare the words."""
    del ready.catalogue._folders[missing]
    plan = ready.plan(on_policy())
    assert len(plan["problems"]) == 1, plan["problems"]
    assert plan["problems"][0]["code"].startswith("catalogue.")


@needs_the_trainer
def test_two_models_that_do_not_fit_together(
    ready: Bench, on_policy: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It says so before the start, and a person may still try it."""
    asked: list[Workload] = []
    estimate = ready.compute.estimate

    def remember(workload: Any, target_id: str) -> Estimate:
        asked.append(workload)
        return estimate(workload, target_id)

    monkeypatch.setattr(ready.compute, "estimate", remember)
    ready.compute.forced_fit = FitResult.DOES_NOT_FIT
    body = on_policy(on_policy={"teacher_bits": 4})
    plan = ready.plan(body)
    assert codes(plan) == ["compute.does_not_fit"]
    assert (
        "Teacher and student have to be on the GPU at the same time"
        in (plan["problems"][0]["detail"])
    )
    assert "learn from written answers" in plan["problems"][0]["next_step"]
    assert (plan["can_write_answers"], plan["can_override"]) == (True, True)
    (workload,) = asked
    assert workload.teacher == ready.catalogue.get_model(OPEN_TEACHER_ID).shape()
    assert (workload.teacher_bits, workload.longest_tokens > 1024) == (4, True)
    assert ready.plan(body | {"override_reason": "Sample: try it."})["can_start"]


@needs_the_trainer
def test_the_budget_covers_the_training(
    ready: Bench, on_policy: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    estimate = ready.compute.estimate

    def costly(workload: Any, target_id: str) -> Estimate:
        found = estimate(workload, target_id)
        cost = replace(
            found.cost,
            low_micros=20_000_000,
            high_micros=30_123_456,
            currency="USD",
            basis="Made up.",
        )
        return replace(found, cost=cost)

    monkeypatch.setattr(ready.compute, "estimate", costly)
    plan = ready.plan(on_policy())
    assert codes(plan) == ["distill.budget_too_small"]
    assert "Choose a budget of 30.13 USD" in plan["problems"][0]["next_step"]
    enough = on_policy(budget={"amount": "30.13", "currency": "USD"})
    assert ready.plan(enough)["can_start"]


# --- the run ---------------------------------------------------------------------------------------


@needs_the_trainer
def test_from_the_test_to_the_report(ready: Bench, on_policy: Make) -> None:
    run = ready.start(on_policy())
    assert (run["method"], run["step"]) == ("on_policy", "dataset"), run["reason"]
    assert ready.get(f"/runs/{run['id']}/scoring") is None
    ready.jobs.run_all()
    now = ready.get(f"/runs/{run['id']}")
    assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
    assert not ready.llm.calls, "the teacher wrote nothing"

    # The dataset holds only the questions, two of them to check with.
    version = ready.datasets.get_version(now["dataset_version_id"])
    assert version.state is VersionState.FROZEN
    rows = list(ready.datasets.iter_rows(version.id))
    assert [row.messages[-1].role for row in rows] == ["user"] * 40
    assert {(row.purpose.value, row.origin, row.teacher) for row in rows} == {
        ("question", RowOrigin.IMPORT, None)
    }
    assert version.rows_by_split == {Split.TRAIN: 38, Split.VALIDATION: 2}
    view = ready.get(f"/runs/{run['id']}/answers")
    assert (view["rows"]["questions"], view["rows"]["teacher_rows"]) == (40, 0)

    training = ready.training.get_run(now["training_run_id"])
    stage = training.spec.model_dump(mode="json")["stages"][0]
    assert (stage["method"], stage["teacher"]["model"]["id"]) == (ON_POLICY_STAGE, OPEN_TEACHER_ID)

    train(ready, training.id, 164)
    ended = ready.get(f"/runs/{run['id']}")
    assert (ended["state"], ended["headline"]) == (
        "succeeded",
        "The student closed 77% of the gap to Sample Open Teacher 30B.",
    )
    assert column(report_of(ready, run), "student")["rows"] == 38


@needs_the_trainer
def test_the_teacher_has_its_own_part_of_the_gpu_time(ready: Bench, on_policy: Make) -> None:
    """The third criterion, while it trains and after it."""
    run = ready.start(on_policy())
    ready.jobs.run_all()
    training_id = ready.get(f"/runs/{run['id']}")["training_run_id"]
    ready.training._worked[training_id] = 100.0  # It takes about 300 seconds.
    ready.training._since[training_id] = None
    now = ready.get(f"/runs/{run['id']}/scoring")
    assert now["training_state"] == "running"
    assert (now["step"] > 0, now["time"]["is_final"]) == (True, False)
    assert now["time"]["teacher_seconds"] > 0
    assert now["time"]["student_seconds"] > now["time"]["teacher_seconds"]
    assert 0 < now["steps"][0]["same"] < now["steps"][-1]["same"] < 1
    assert now["checks"]
    assert now["checks"][0]["repeats"] is not None

    ready.training._worked[training_id] = 1e9
    record = ready.training.record(training_id)
    assert record is not None
    after = ready.get(f"/runs/{run['id']}/scoring")
    time = after["time"]
    assert time["is_final"]
    assert time["teacher_seconds"] + time["student_seconds"] == round(record.working_seconds)
    assert after["result_step"] in [point["step"] for point in after["checks"]]
    assert after["stopped_in_loops"] is False

    # The ledger has one entry for the whole training. The teacher gets its share.
    ready.cost.record(
        CostEntry(
            key="sample-training",
            occurred_at=utc_now(),
            scope=CostScope(
                activity=Activity.TRAINING,
                project_id=CLAIMS_PROJECT_ID,
                line_id=CLAIMS_LINE_ID,
                job_id=training_id,
            ),
            source=CostSource(SourceKind.JOB, training_id),
            item=SAMPLE_GPU,
            path=SAMPLE_OWN_GPU,
            usage=GpuUsage(1, round(record.working_seconds)),
        )
    )
    cost = report_of(ready, run)["teacher_cost"]
    assert cost["answers"]["entries"] == 0
    assert cost["scoring"]["gpu_seconds"] == str(time["teacher_seconds"] * time["gpus"])
    assert "on the same GPU" in cost["hosting"]


@needs_the_trainer
def test_a_person_decides_before_a_teacher_scores(ready: Bench, on_policy: Make) -> None:
    """DST-3 names token scores beside answers."""
    ready.gates.set_gate(CLAIMS_PROJECT_ID, GateKind.TEACHER, is_on=True, reason="Sample.")
    run = ready.start(on_policy())
    assert (run["state"], run["step"]) == ("paused", "dataset")
    assert not ready.jobs.all, "nothing was made"
    (gate,) = ready.gates.list_gates(project_id=CLAIMS_PROJECT_ID).items
    assert "score the answers of" in gate.request.title
    ready.gates.approve_all()
    ready.post(f"/runs/{run['id']}/go-on", {})
    ready.jobs.run_all()
    assert ready.get(f"/runs/{run['id']}")["step"] == "training"


@needs_the_trainer
def test_questions_of_the_test_set_are_left_out(ready: Bench, on_policy: Make) -> None:
    """The test set got them after somebody had added the prompts."""
    asked = ready.questions(4)
    run = ready.start(on_policy(asked))
    test_set = ready.evaluation.list_test_sets(CLAIMS_LINE_ID)[0]

    def ask_too(*numbers: int) -> None:
        ready.datasets.check_overlap(
            CLAIMS_LINE_ID,
            [
                TestCase(case_id=str(n), question=f"Sample question {n:05d} about a claim?")
                for n in numbers
            ],
            test_set_id=test_set.id,
        )

    ask_too(1)
    ready.jobs.run_all()
    rows = ready.get(f"/runs/{run['id']}/answers")["rows"]
    assert (rows["questions"], rows["questions_in_test_data"]) == (3, 1)

    ask_too(0, 1, 2, 3)
    other = ready.start(on_policy(asked, name="Sample two"))
    ready.jobs.run_all()
    now = ready.get(f"/runs/{other['id']}")
    assert (now["state"], now["code"]) == ("paused", "nothing_left")
    assert "4 of them are in a test set" in now["reason"]


@needs_the_trainer
def test_a_training_that_fails_can_be_tried_again(ready: Bench, on_policy: Make) -> None:
    run = ready.start(on_policy())
    ready.jobs.run_all()
    first = ready.get(f"/runs/{run['id']}")["training_run_id"]
    ready.training._change(first, state=TrainingState.FAILED, reason="Sample: it stopped.")
    service().flow.advance(run["id"])
    assert ready.get(f"/runs/{run['id']}")["state"] == "paused"
    ready.post(f"/runs/{run['id']}/go-on", {})
    again = ready.get(f"/runs/{run['id']}")
    assert again["state"] == "running"
    assert again["training_run_id"] not in (None, first)


# --- with the real datasets ---------------------------------------------------------------------------


class TestWithRealDatasets:
    @pytest.fixture
    def settings(self, settings: Settings) -> Settings:
        return replace(settings, enable_modules=frozenset({"distill", "datasets"}))

    @pytest.fixture
    def real(self, client: TestClient) -> Datasets:
        """Taken before `bench` puts its stand-in there."""
        assert registry.current().source("datasets") == "real"
        return registry.get(Datasets)

    @needs_the_trainer
    def test_the_questions_are_a_frozen_version(
        self, real: Datasets, ready: Bench, on_policy: Make
    ) -> None:
        registry.current().provide(Datasets, real)
        asked = ready.post(
            "/prompt-sets/from-passages",
            {
                "line_id": CLAIMS_LINE_ID,
                "name": "Sample passages",
                "instruction": "In how many days is this claim checked?",
            },
            status=201,
        )
        run = ready.start(on_policy(asked["id"]))
        ready.jobs.run_all()
        now = ready.get(f"/runs/{run['id']}")
        assert (now["state"], now["step"]) == ("running", "training"), now["reason"]
        version = real.get_version(now["dataset_version_id"])
        assert (version.state, version.row_count) == (VersionState.FROZEN, asked["count"])
        rows = list(real.iter_rows(version.id))
        assert {row.purpose.value for row in rows} == {"question"}
        assert all(row.citations for row in rows), "who may see the student depends on them"
