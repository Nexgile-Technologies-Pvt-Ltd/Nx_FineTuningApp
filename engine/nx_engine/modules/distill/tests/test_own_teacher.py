"""A version that the customer tuned teaches a smaller model (DST-11). Everything here is made up."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nx_engine.contracts.catalogue import ModelKind
from nx_engine.contracts.datasets import Audience, Split
from nx_engine.contracts.distill import load_distil_file
from nx_engine.contracts.evaluation import SubjectKind
from nx_engine.contracts.registry import (
    DatasetRef,
    FileRole,
    Health,
    TeacherRef,
    Version,
    VersionFile,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.training import (
    AdapterFormat,
    AdapterResult,
    BaseModelRef,
    RunRecord,
)
from nx_engine.contracts.training import DatasetRef as TrainingData
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, make_model
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import sample_build
from nx_engine.fakes.training import sample_spec
from nx_engine.modules.distill import plan as plan_module
from nx_engine.modules.distill.service import service

from .conftest import Bench, Make, codes
from .stand_ins import version_of
from .test_answers import frozen, question_row
from .test_comparison import column, report_of, train, until_trained
from .test_on_policy import needs_the_trainer
from .test_vocabulary import give_words


@pytest.fixture(autouse=True)
def with_adapters(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stand-in for `training` says nothing about the adapter that comes out."""
    record = bench.training.record

    def with_adapter(run_id: str) -> RunRecord | None:
        made = record(run_id)
        if made is None:
            return None
        adapter = AdapterResult(
            path="adapter",
            digest="sha256:" + "5" * 64,
            format=AdapterFormat.PEFT,
            base_model=made.base_model,
            weights_bits=16,
            stage=0,
            step=10,
        )
        return made.model_copy(update={"adapter": adapter})

    monkeypatch.setattr(bench.training, "record", with_adapter)


def teachers_of(bench: Bench) -> list[dict[str, Any]]:
    options = bench.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    teachers: list[dict[str, Any]] = options["teachers"]
    return teachers


def tuned(
    bench: Bench, name: str = "Claims v1", dataset: str | None = None, **changes: object
) -> Version:
    """The large open model, tuned on documents of this project."""
    if dataset is None:
        dataset = frozen(bench, [question_row("What is a claim?", "An answer.")], f"Rows of {name}")
    teacher = bench.catalogue.get_model(OPEN_TEACHER_ID)
    base = BaseModelRef(id=teacher.id, commit=teacher.revision or "")
    spec = sample_spec(name=name).model_copy(update={"base_model": base})
    run = bench.training.launch(spec, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    bench.training._worked[run.id] = 1e9  # all of its time has passed
    new = version_of(bench.training.get_run(run.id))
    datasets = (DatasetRef(dataset_version_id=dataset, digest="4" * 64),)
    version = bench.versions.register(replace(new, datasets=datasets, **changes))  # type: ignore[arg-type]
    entry = make_model(
        version.id, name=name, kind=ModelKind.TUNED, base_model_id=teacher.id, parameters=30 * 10**9
    )
    bench.catalogue.models[version.id] = replace(entry, revision=None, repository=None)
    bench.score(version.id, 190)
    return version


def test_a_version_of_our_own_teaches_from_the_plan_to_the_report(
    bench: Bench, choices: Make
) -> None:
    version = tuned(bench)
    first = teachers_of(bench)[0]
    assert (first["id"], first["name"], first["kind"]) == (version.id, "Claims v1", "tuned")
    assert first["blocked_reason"] is None

    body = choices(teacher_id=version.id)
    plan = bench.plan(body)
    assert plan["can_start"], plan["problems"]
    own = load_distil_file(plan["run_file"]).distillation.teacher.own
    assert own is not None and own.adapter is not None
    assert (own.name, own.base.id, own.adapter.run_id) == (
        "Claims v1",
        OPEN_TEACHER_ID,
        version.run_id,
    )

    run = until_trained(bench, body)
    test = bench.evaluation.get_run(bench.row(run["id"]).teacher_test_id or "")
    assert (test.subject.kind, test.subject.version_id) == (SubjectKind.VERSION, version.id)
    assert {call.request.model_id for call in bench.llm.calls} == {version.id}
    rows = list(bench.datasets.iter_rows(run["dataset_version_id"], split=Split.TRAIN))
    assert {row.teacher.model_id for row in rows if row.teacher} == {version.id}

    train(bench, run["training_run_id"], 164)
    assert column(report_of(bench, run), "teacher")["name"] == "Claims v1"


def test_a_locked_licence_of_its_data_stops_it(bench: Bench, choices: Make) -> None:
    """The gate itself is tested in `catalogue`. Here its answer reaches the list and the plan."""
    version = tuned(bench)
    why = "Claims v1 learned from Sample Locked, whose terms forbid that."
    bench.catalogue.block(version.id, why)
    (option,) = [it for it in teachers_of(bench) if it["id"] == version.id]
    assert option["blocked_reason"] == why
    plan = bench.plan(choices(teacher_id=version.id))
    assert not plan["can_start"]
    assert plan["problems"][0]["detail"] == why


# --- documents that not everybody may see ----------------------------------------------------------


def test_the_student_gets_the_restriction_of_its_teacher(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = tuned(bench)
    warned = bench.plan(choices(teacher_id=version.id))["warnings"]
    (words,) = [it for it in warned if "not everybody may see" in it]
    assert "“Sample guide 1.pdf”" in words
    assert "only the people who may use the teacher may use the student" in words

    everyone = Audience(
        version_id="", known=True, everyone=True, groups=(), people=(), limited_by=(),
        computed_at=utc_now(),
    )  # fmt: skip
    monkeypatch.setattr(bench.datasets, "audience", lambda version_id: everyone)
    warned = bench.plan(choices(teacher_id=version.id))["warnings"]
    assert not [it for it in warned if "not everybody may see" in it]
    assert not [
        it
        for it in bench.plan(choices(teacher_id=OPEN_TEACHER_ID))["warnings"]
        if "not everybody may see" in it
    ]


def test_the_restriction_goes_on_over_several_teachers(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tuned(bench, "Claims v1")
    second = tuned(bench, "Claims v2", teachers=(TeacherRef(model_id=first.id, name="Claims v1"),))
    third = tuned(bench, "Claims v3", parent_version_id=second.id)
    asked: list[str] = []
    audience = bench.datasets.audience

    def noted(version_id: str) -> Audience:
        asked.append(version_id)
        return audience(version_id)

    monkeypatch.setattr(bench.datasets, "audience", noted)
    bench.plan(choices(teacher_id=third.id))
    assert set(asked) == {it.datasets[0].dataset_version_id for it in (first, second, third)}


# --- a version that cannot teach -----------------------------------------------------------------


def test_versions_that_are_gone_are_not_offered(bench: Bench, choices: Make) -> None:
    deleted, retired = tuned(bench, "Claims v1"), tuned(bench, "Claims v2")
    held = tuned(bench, "Claims v3")
    bench.versions._update(deleted.id, health=Health.DELETED)
    bench.versions._update(retired.id, status=VersionStatus.RETIRED)
    bench.versions.hold_back(held.id, reason="A made-up reason")
    offered = {it["id"] for it in teachers_of(bench)}
    assert not offered & {deleted.id, retired.id, held.id}
    for version, words in ((deleted, "no files"), (retired, "out of use"), (held, "A made-up")):
        plan = bench.plan(choices(teacher_id=version.id))
        assert codes(plan) == ["distill.teacher_out_of_use"]
        assert words in plan["problems"][0]["detail"]


def test_a_build_with_fewer_bits_is_offered_as_its_original(bench: Bench) -> None:
    """Both know the same, and only the original has a training with an adapter."""
    version = tuned(bench)
    bench.versions.register(sample_build(version))
    mine = [it["id"] for it in teachers_of(bench) if it["kind"] == "tuned"]
    assert mine == [version.id]
    build = bench.versions.list_versions(CLAIMS_LINE_ID, limit=1).items[0]
    assert build.origin is VersionOrigin.BUILD
    own = service().planner.own
    adapter = own.adapter_of(build)
    assert adapter is not None and adapter == own.adapter_of(version)


def test_past_students_keep_their_record_when_the_teacher_goes(bench: Bench, choices: Make) -> None:
    version = tuned(bench)
    run = until_trained(bench, choices(teacher_id=version.id))
    train(bench, run["training_run_id"], 164)
    before = report_of(bench, run)
    file = bench.row(run["id"]).run_file

    del bench.catalogue.models[version.id]
    del bench.versions.versions[version.id]
    after = report_of(bench, run)
    assert after["report"] == before["report"]
    assert after["teacher_cost"]["hosting"] == "Nothing runs Claims v1 any more."
    now = bench.get(f"/runs/{run['id']}")
    assert now["teacher_name"] == "Claims v1"
    own = load_distil_file(file).distillation.teacher.own
    assert own is not None and own.base.id == OPEN_TEACHER_ID
    assert service().get_run(run["id"]).spec.distillation.teacher.own == own


def test_a_version_of_another_project_is_not_a_teacher_here(bench: Bench, choices: Make) -> None:
    version = tuned(bench)
    bench.versions._update(version.id, project_id="another-project")
    plan = bench.plan(choices(teacher_id=version.id))
    assert codes(plan) == ["distill.teacher_of_another_project"]


def test_a_file_that_says_something_else_about_the_version(bench: Bench, choices: Make) -> None:
    version = tuned(bench)
    text = bench.plan(choices(teacher_id=version.id))["run_file"]
    changed = text.replace(version.run_id, "another-run")
    plan = service().planner.check(
        load_distil_file(changed), project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID
    )
    assert [it.code for it in plan.problems] == ["distill.other_commit"]


# --- word by word ----------------------------------------------------------------------------------


@needs_the_trainer
def test_its_adapter_goes_on_its_base_model_to_score_words(bench: Bench, choices: Make) -> None:
    for model in (OPEN_TEACHER_ID, OPEN_STUDENT_ID):
        give_words(bench.catalogue, model)
    version = tuned(bench)
    plan = bench.plan(choices(40, method="on_policy", teacher_id=version.id))
    assert plan["can_start"], plan["problems"]
    run = load_distil_file(plan["run_file"]).with_dataset(
        TrainingData(version_id="sample-version", digest="d" * 64)
    )
    teacher = run.model_dump(mode="json")["stages"][0]["teacher"]
    base = bench.catalogue.get_model(OPEN_TEACHER_ID)
    assert teacher["model"] == {"id": base.id, "commit": base.revision}
    assert teacher["adapter"] == {"run_id": version.run_id, "adapter_digest": "sha256:" + "5" * 64}


def test_a_whole_model_of_our_own_cannot_score_words(
    bench: Bench, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plan_module, "on_policy_is_there", lambda: True)
    whole = VersionFile(
        name="model.safetensors", digest="6" * 64, size_bytes=9000, role=FileRole.WEIGHTS
    )
    version = tuned(bench, files=[whole])
    refused = bench.post("/plan", choices(method="on_policy", teacher_id=version.id), status=422)
    assert refused["code"] == "distill.no_token_scores"
    assert "is a whole model" in refused["detail"]
    assert bench.plan(choices(teacher_id=version.id))["can_start"], "it can still write answers"
