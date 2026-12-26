"""On-policy distillation (DST-4): the engine brings a teacher to the worker. #117, #14."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.catalogue import LocalModel, ModelNotOnThisComputerError
from nx_engine.contracts.compute import OperatingSystem
from nx_engine.contracts.registry import GateKind, Gates
from nx_engine.contracts.training import (
    BaseModelRef,
    Method,
    RunFolder,
    RunSpec,
    StartFrom,
    StepEvent,
    TargetKind,
    Teacher,
    TrainingError,
    dump_run_file,
    load_run_file,
)
from nx_engine.core import host, registry
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeGates

from ..apple import ON_POLICY
from ..service import service
from .conftest import Lab
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]
LINE = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID}


def commit_of(lab: Lab, model_id: str) -> BaseModelRef:
    commit = lab.catalogue.get_model(model_id).revision
    assert commit is not None
    return BaseModelRef(id=model_id, commit=commit)


def with_teacher(
    lab: Lab, choices: Make, teacher_id: str = OPEN_TEACHER_ID, **more: Any
) -> RunSpec:
    """The run file of an ordinary run, but a teacher scores what the model answers itself."""
    spec = load_run_file(lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"])
    teacher = Teacher(model=commit_of(lab, teacher_id), longest_answer=64, **more)
    stage = spec.stages[0].model_copy(
        update={"method": Method.DISTIL_ON_POLICY, "teacher": teacher}
    )
    return spec.model_copy(update={"stages": (stage,)})


def test_the_worker_gets_the_questions_and_the_files_of_the_teacher(
    lab: Lab, choices: Make
) -> None:
    file = dump_run_file(with_teacher(lab, choices))
    started = lab.post("/runs/from-file", LINE | {"run_file": file}, status=201)
    run = lab.wait(started["id"])
    assert run["state"] == "succeeded", run
    teacher = lab.catalogue.local_files(OPEN_TEACHER_ID).folder
    assert lab.compute.teacher_dirs[run["id"]] == (teacher,)
    steps = [one for one in service().events(run["id"]) if isinstance(one, StepEvent)]
    assert all(one.same_token_share is not None and one.teacher_seconds for one in steps)


def test_a_teacher_whose_terms_forbid_it_does_not_start(lab: Lab, choices: Make) -> None:
    training, spec = service(), with_teacher(lab, choices, LOCKED_TEACHER_ID)
    found = training.check(spec, **LINE)
    assert any(problem.code.startswith("catalogue.") for problem in found), found
    with pytest.raises(TrainingError) as caught:
        training.launch(spec, **LINE)
    assert caught.value.code.startswith("catalogue.")
    assert lab.compute.runs == {}
    assert training.check(with_teacher(lab, choices), **LINE) == []


def test_a_person_decides_before_a_teacher_scores(lab: Lab, choices: Make) -> None:
    """Its scores say what the model learns, so a project can want a decision first (REG-4)."""
    gates, spec = FakeGates(on=True), with_teacher(lab, choices)
    registry.current().provide(Gates, gates)
    assert service().check(spec, **LINE) == []
    assert gates.gates == {}, "a look asks nobody"

    body = LINE | {"run_file": dump_run_file(spec)}
    assert lab.post("/runs/from-file", body, status=409)["code"] == "registry.gate_open"
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == [], "it did not begin"
    [gate] = gates.list_gates(project_id=CLAIMS_PROJECT_ID).items
    [subject] = gate.request.subjects
    wanted = commit_of(lab, OPEN_TEACHER_ID)
    assert (gate.request.kind, subject.id, subject.version) == (
        GateKind.TEACHER,
        wanted.id,
        wanted.commit,
    )

    gates.approve_all()
    run = lab.wait(lab.post("/runs/from-file", body, status=201)["id"])
    assert run["state"] == "succeeded", run
    again = lab.wait(lab.post(f"/runs/{run['id']}/repeat", status=201)["id"])
    assert again["state"] == "succeeded", "one yes counts for the model line"

    decision = gates.get_gate(gate.id).decision
    assert decision is not None
    gates.end_decision(decision.id, reason="Sample: another teacher is better.")
    refused = lab.post(f"/runs/{run['id']}/repeat", status=409)
    assert refused["code"] == "registry.gate_open"
    assert len(lab.get("/runs", line_id=CLAIMS_LINE_ID)) == 2


def test_a_run_without_a_teacher_asks_nobody(lab: Lab, choices: Make) -> None:
    gates = FakeGates(on=True)
    registry.current().provide(Gates, gates)
    spec = load_run_file(lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"])
    service().launch(spec, **LINE)
    assert gates.gates == {}


def test_the_run_waits_for_a_teacher_that_is_not_here(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, asked = with_teacher(lab, choices), []
    folder = lab.catalogue._folders.pop(OPEN_TEACHER_ID)

    def fetch(model_id: str, **how: Any) -> LocalModel:
        asked.append((model_id, how["to_train"]))
        how["on_progress"](1, 2)
        lab.catalogue.put_local_files(model_id, folder)
        return lab.catalogue.local_files(model_id)

    monkeypatch.setattr(lab.catalogue, "fetch", fetch)
    with pytest.raises(ModelNotOnThisComputerError):
        lab.catalogue.local_files(OPEN_TEACHER_ID)
    run = lab.wait(service().launch(spec, **LINE).id)
    assert run["state"] == "succeeded", run
    assert asked == [(OPEN_TEACHER_ID, True)], "the base model was here already"


def test_the_customers_own_model_as_teacher(lab: Lab, choices: Make) -> None:
    """Its adapter is copied into the run, and it has to fit the model that is named."""
    training = service()
    plain = load_run_file(lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"])
    before = lab.wait(training.launch(plain, **LINE).id)
    own = training.newest_adapter(before["id"]).start_from
    spec = with_teacher(lab, choices, TINY_ID, adapter=own)
    run = lab.wait(training.launch(spec, **LINE).id)
    assert run["state"] == "succeeded", run
    folder = RunFolder(host.runs_dir() / run["id"])
    inputs = json.loads(folder.inputs.read_text(encoding="utf-8"))
    assert inputs["stages"][0]["teacher_adapter"] == "teacher/stage-0"
    kept = [path.name for path in Path(folder.path / "teacher").rglob("*") if path.is_file()]
    assert kept and all(name.endswith(".locked") for name in kept), "it is locked after the run"

    wrong = with_teacher(lab, choices, OPEN_TEACHER_ID, adapter=own)
    with pytest.raises(TrainingError, match="does not fit"):
        training.launch(wrong, **LINE)
    gone = StartFrom(run_id=own.run_id, adapter_digest="sha256:" + "0" * 64)
    [problem] = training.check(with_teacher(lab, choices, TINY_ID, adapter=gone), **LINE)
    assert problem.code == "training.adapter_not_found"


def test_a_mac_cannot_do_it_and_says_what_can(lab: Lab, choices: Make) -> None:
    spec = with_teacher(lab, choices)
    target = spec.target.model_copy(update={"kind": TargetKind.LOCAL_APPLE})
    with pytest.raises(TrainingError) as caught:
        service().launch(spec.model_copy(update={"target": target}), **LINE)
    assert caught.value.code == "training.on_policy_needs_gpu_server"
    assert ON_POLICY.reason in caught.value.detail
    assert OperatingSystem.MACOS.value not in caught.value.detail


def test_the_screen_for_new_runs_does_not_offer_it(lab: Lab, choices: Make) -> None:
    """It has no place for a teacher, so the method would always fail there."""
    body = choices(TINY_ID)
    body["stages"][0]["method"] = "distil_on_policy"
    answer = lab.client.post(f"{lab.api}/plan", json=body)
    assert answer.status_code == 422
    assert "needs a teacher" in answer.text
