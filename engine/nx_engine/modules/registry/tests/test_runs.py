"""One finished run gives one candidate."""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Literal, cast

import pytest

from nx_engine.contracts import training as tr
from nx_engine.contracts.registry import (
    DatasetRole,
    FileRole,
    InvalidVersionError,
    Method,
    Registry,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.training import (
    BaseModelRef,
    DatasetRef,
    Precision,
    ResultFile,
    RunSpec,
    StartFrom,
)
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID, FakeDatasets
from nx_engine.fakes.registry import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID, sample_digest
from nx_engine.fakes.training import FakeTraining, Scenario, sample_spec
from nx_engine.modules.registry.runs import RunRegistrar, _method

from .support import World

TEACHER = BaseModelRef(id=OPEN_TEACHER_ID, commit="0" * 40)


class SampleRuns(FakeTraining):
    """The fake of ``training``, with datasets and files that the other fakes know."""

    def __init__(self) -> None:
        # Each look at the clock is a second later, so a run has always ended. The clock of
        # Windows moves in steps of 16 ms, and between two of them no time has gone by.
        super().__init__(speed=1e9, clock=itertools.count().__next__)
        self.left_nothing: set[str] = set()

    def result_files(self, run_id: str) -> Sequence[ResultFile]:
        if run_id in self.left_nothing:
            return ()
        names = ("adapter_model.safetensors", "adapter_config.json", "tokenizer.json")
        if self.get_run(run_id).spec.adapter.type is tr.AdapterType.NONE:
            names = ("model.safetensors", "config.json", "tokenizer.json")
        return tuple(
            ResultFile(
                name=name, digest="sha256:" + sample_digest(f"{name} {run_id}"), size_bytes=10
            )
            for name in names
        )

    def base_weights_digest(self, run_id: str) -> str | None:
        return sample_digest("base weights")

    def finish(self, scenario: Scenario = Scenario.HEALTHY, **changes: object) -> str:
        self.scenario = scenario
        preferences = scenario is Scenario.WITH_PREFERENCES
        spec = sample_spec(preferences=preferences)
        versions = (CHAT_VERSION_ID, PREFERENCE_VERSION_ID)
        stages = tuple(
            stage.model_copy(
                update={"dataset": DatasetRef(version_id=v, digest=stage.dataset.digest)}
            )
            for stage, v in zip(spec.stages, versions, strict=False)
        )
        base = BaseModelRef(id=OPEN_STUDENT_ID, commit="0" * 40)
        spec = spec.model_copy(update={"stages": stages, "base_model": base, **changes})
        run = self.launch(
            RunSpec.model_validate(spec.model_dump(by_alias=True)),
            project_id=SAMPLE_PROJECT_ID,
            line_id=SAMPLE_LINE_ID,
        )
        return run.id


@pytest.fixture
def runs() -> SampleRuns:
    return SampleRuns()


@pytest.fixture
def registrar(world: World, runs: SampleRuns) -> RunRegistrar:
    return RunRegistrar(
        registry=cast(Registry, world.service),
        runs=runs,
        projects=world.projects,
        catalogue=FakeCatalogue(),
        datasets=FakeDatasets(),
        files=world.files,
    )


def test_a_finished_run_creates_one_candidate_also_when_the_event_comes_twice(
    world: World, runs: SampleRuns, registrar: RunRegistrar
) -> None:
    run_id = runs.finish()
    first = registrar.on_run_finished({"run_id": run_id})
    second = registrar.on_run_finished({"run_id": run_id})
    assert first is not None and second == first
    assert world.service.list_versions(SAMPLE_LINE_ID).items == (first,)
    assert (first.status, first.origin) == (VersionStatus.CANDIDATE, VersionOrigin.RUN)
    assert first.method is Method.SFT_LORA
    assert first.precision == "16bit"
    assert first.owner_name == "Sample Owner"
    assert first.base.model_id == OPEN_STUDENT_ID
    assert first.base.licence != "unknown"
    assert [d.dataset_version_id for d in first.datasets] == [CHAT_VERSION_ID]
    assert [t.model_id for t in first.teachers] == ["sample/teacher-model"]
    assert [f.role for f in first.files] == [
        FileRole.ADAPTER,
        FileRole.ADAPTER_CONFIG,
        FileRole.TOKENIZER,
    ]
    assert first.settings["seed"] == 42
    assert first.settings["sample"] is True


def test_preference_tuning_names_both_datasets(runs: SampleRuns, registrar: RunRegistrar) -> None:
    run_id = runs.finish(Scenario.WITH_PREFERENCES, precision=Precision(weights_bits=4))
    version = registrar.on_run_finished({"run_id": run_id})
    assert version is not None
    assert version.method is Method.DPO
    assert version.precision == "4bit"
    assert [(d.dataset_version_id, d.role) for d in version.datasets] == [
        (CHAT_VERSION_ID, DatasetRole.TRAINING),
        (PREFERENCE_VERSION_ID, DatasetRole.PREFERENCE),
    ]


@pytest.mark.parametrize("last", [m for m in tr.Method if m is not tr.Method.SFT])
def test_the_last_stage_names_the_method(
    last: tr.Method, runs: SampleRuns, registrar: RunRegistrar
) -> None:
    spec = sample_spec(preferences=True)
    on_policy = last is tr.Method.DISTIL_ON_POLICY
    second = spec.stages[1].model_copy(
        update={
            "method": last,
            "settings": tr.Settings(beta=0.1 if last.compares else None),
            "teacher": tr.Teacher(model=TEACHER) if on_policy else None,
        }
    )
    version = registrar.on_run_finished(
        {"run_id": runs.finish(stages=(spec.stages[0], second), base_model=spec.base_model)}
    )
    assert version is not None
    assert version.method.value == last.value
    assert version.settings["stage_1_method"] == "sft"
    assert version.settings["stage_2_method"] == last.value
    roles = [d.role for d in version.datasets]
    assert roles == [
        DatasetRole.TRAINING,
        DatasetRole.PREFERENCE if last.compares else DatasetRole.TRAINING,
    ]
    scored = [teacher for teacher in version.teachers if teacher.model_id == TEACHER.id]
    assert len(scored) == on_policy, "a teacher that wrote no row belongs to the version too"
    assert all(teacher.terms_version for teacher in scored)


def test_a_method_that_is_newer_than_this_list_does_not_cost_the_version() -> None:
    spec = sample_spec()
    stage = SimpleNamespace(method=SimpleNamespace(value="made_up_for_this_test"))
    assert _method(spec.model_copy(update={"stages": (stage,)})) is Method.OTHER


@pytest.mark.parametrize(
    ("kind", "bits", "method", "tuning"),
    [
        (tr.AdapterType.LORA, 16, Method.SFT_LORA, "LoRA"),
        (tr.AdapterType.LORA, 4, Method.SFT_QLORA, "QLoRA"),
        (tr.AdapterType.DORA, 16, Method.SFT_DORA, "DoRA"),
        (tr.AdapterType.DORA, 4, Method.SFT_DORA, "QDoRA"),
        (tr.AdapterType.NONE, 16, Method.SFT_FULL, "Full tuning"),
    ],
)
def test_a_version_says_what_was_trained(
    kind: tr.AdapterType,
    bits: Literal[4, 16],
    method: Method,
    tuning: str,
    runs: SampleRuns,
    registrar: RunRegistrar,
) -> None:
    run_id = runs.finish(adapter=tr.Adapter(type=kind), precision=Precision(weights_bits=bits))
    version = registrar.on_run_finished({"run_id": run_id})
    assert version is not None
    assert (version.method, version.settings["tuning"]) == (method, tuning)
    whole = kind is tr.AdapterType.NONE
    assert version.is_adapter is not whole
    assert ("rank" in version.settings) is not whole
    assert ("dropout" in version.settings) is not whole


def test_a_failed_run_registers_only_by_hand_and_is_marked(
    world: World, runs: SampleRuns, registrar: RunRegistrar
) -> None:
    run_id = runs.finish(Scenario.OUT_OF_MEMORY)
    assert registrar.on_run_finished({"run_id": run_id}) is None
    assert world.service.list_versions(SAMPLE_LINE_ID).items == ()
    with pytest.raises(InvalidVersionError, match="note"):
        registrar.register_by_hand(run_id, " ")
    version = registrar.register_by_hand(run_id, "The loss was already flat.")
    assert version.origin is VersionOrigin.FAILED_RUN
    assert version.note == "The loss was already flat."


def test_a_run_without_a_checkpoint_says_so(runs: SampleRuns, registrar: RunRegistrar) -> None:
    run_id = runs.finish(Scenario.NOT_A_NUMBER)
    runs.left_nothing.add(run_id)
    with pytest.raises(InvalidVersionError, match="no checkpoint"):
        registrar.register_by_hand(run_id, "A note.")


def test_a_run_that_is_still_going_cannot_be_registered(
    runs: SampleRuns, registrar: RunRegistrar
) -> None:
    runs.speed = 0
    with pytest.raises(InvalidVersionError, match="not ended"):
        registrar.register_by_hand(runs.finish(), "A note.")


def test_runs_that_ended_while_the_app_was_closed_are_found(
    world: World, runs: SampleRuns, registrar: RunRegistrar
) -> None:
    first = runs.finish()
    second = runs.finish()
    runs.finish(Scenario.CRASHED)
    registrar.on_run_finished({"run_id": second})
    assert [v.run_id for v in registrar.catch_up(SAMPLE_LINE_ID)] == [first]
    assert registrar.catch_up(SAMPLE_LINE_ID) == []
    assert len(world.service.list_versions(SAMPLE_LINE_ID).items) == 2


def test_a_run_that_goes_on_from_another_one_names_its_parent(
    runs: SampleRuns, registrar: RunRegistrar
) -> None:
    parent_run = runs.finish()
    parent = registrar.on_run_finished({"run_id": parent_run})
    child_run = runs.finish(
        start_from=StartFrom(run_id=parent_run, adapter_digest="sha256:" + "a" * 64)
    )
    child = registrar.on_run_finished({"run_id": child_run})
    assert parent is not None and child is not None
    assert child.parent_version_id == parent.id


def test_a_run_whose_files_are_gone_gets_no_version(
    world: World, runs: SampleRuns, registrar: RunRegistrar
) -> None:
    lost, fine = runs.finish(), runs.finish()
    world.files.lost.add(sample_digest(f"adapter_model.safetensors {lost}"))
    with pytest.raises(InvalidVersionError, match="not in the workspace: adapter_model"):
        registrar.on_run_finished({"run_id": lost})
    assert [v.run_id for v in registrar.catch_up(SAMPLE_LINE_ID)] == [fine]
    world.files.lost.clear()
    assert [v.run_id for v in registrar.catch_up(SAMPLE_LINE_ID)] == [lost]
