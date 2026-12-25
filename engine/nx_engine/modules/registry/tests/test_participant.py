"""What the page of a project shows about the release of a model line, and what goes with it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.contracts.projects import (
    LineAction,
    LineParticipant,
    ProjectParticipant,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.contracts.registry import (
    GateKind,
    GateRequest,
    GateState,
    GateSubject,
    LoadPurpose,
    NotReleasedError,
    StatusChangeRefusedError,
    Version,
    VersionNotFoundError,
    VersionStatus,
)
from nx_engine.fakes.projects import FRAUD_LINE_ID
from nx_engine.fakes.registry import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID, sample_new_version

from .support import World


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "registry.db")
    yield world
    world.database.close()


def add(world: World, run: str, line_id: str = SAMPLE_LINE_ID) -> Version:
    return world.service.register(sample_new_version(run, line_id=line_id))


def status_of(world: World, line_id: str = SAMPLE_LINE_ID) -> StageStatus:
    return world.service.stage.stage_status(line_id, Stage.APPROVE)


def kept(world: World, line_id: str = SAMPLE_LINE_ID) -> dict[str, tuple[int, bool]]:
    return {
        one.kind: (one.count, one.kept_because is not None)
        for one in world.service.stage.holdings(line_id)
    }


def test_the_stage_of_a_line(world: World) -> None:
    stage = world.service.stage
    assert isinstance(stage, LineParticipant) and isinstance(stage, ProjectParticipant)
    assert stage.stages == (Stage.APPROVE,)

    assert status_of(world).state is StageState.WAITING
    first = add(world, "run-1")
    untested = status_of(world)
    assert (untested.state, untested.reason) == (StageState.WAITING, "v1 was not tested yet.")
    assert untested.changed_at is None

    world.allow(first.id)
    done = status_of(world)
    assert (done.state, done.reason) == (StageState.DONE, "v1 is released.")
    [decision] = world.service.gates.decisions_about(first.id)
    assert done.changed_at == decision.decided_at

    world.disallow(first.id)
    ended = status_of(world)
    assert ended.state is StageState.NEEDS_ATTENTION
    assert "It gave a wrong limit." in ended.reason


def test_an_open_question_leads_to_its_page(world: World) -> None:
    world.allow(add(world, "run-1").id)
    second = add(world, "run-2")
    gate = world.service.ask_release(second.id)
    status = status_of(world)
    assert status.state is StageState.NEEDS_ATTENTION
    assert "v2" in status.reason
    assert status.screen_path == f"/registry/gates/{gate.id}"

    world.service.gates.decide(
        gate.id, seen=gate.request.digest, approve=False, reason="Worse on motor claims."
    )
    status = status_of(world)
    assert status.state is StageState.FAILED
    assert status.reason == "v2 was refused: Worse on motor claims."
    assert status_of(world, FRAUD_LINE_ID).state is StageState.WAITING


def test_a_version_in_service_stops_an_archive_and_a_delete(world: World) -> None:
    version = add(world, "run-1")
    assert list(world.service.stage.blockers(SAMPLE_LINE_ID, LineAction.DELETE)) == []
    world.allow(version.id)
    world.service.set_status(version.id, VersionStatus.SHADOW, reason="Look at it first.")
    for action in LineAction:
        [blocker] = world.service.stage.blockers(SAMPLE_LINE_ID, action)
        assert blocker.reason == "v1 gets a copy of the real requests."
    world.service.set_status(version.id, VersionStatus.RETIRED, reason="Not needed.")
    assert list(world.service.stage.blockers(SAMPLE_LINE_ID, LineAction.DELETE)) == []


def test_a_deleted_line_keeps_only_what_somebody_decided_about(world: World) -> None:
    released, plain, asked = (add(world, f"run-{n}") for n in (1, 2, 3))
    elsewhere = add(world, "run-4", FRAUD_LINE_ID)
    world.allow(released.id)
    gate = world.service.ask_release(asked.id)
    assert kept(world) == {
        "model versions": (2, False),
        "model versions with decisions and evidence": (1, True),
    }

    world.service.stage.delete_line(SAMPLE_LINE_ID)
    for gone in (plain, asked):
        with pytest.raises(VersionNotFoundError):
            world.service.get(gone.id)
    assert world.service.get(released.id).files == released.files
    assert world.service.get(elsewhere.id) == elsewhere
    assert {it[2] for it in world.files.uses if it[1] == "registry.version"} == {
        released.id,
        elsewhere.id,
    }
    assert world.service.gates.get_gate(gate.id).state is GateState.WITHDRAWN
    [entry] = [
        it for it in world.security.audit.entries if it.action == "registry.versions_deleted"
    ]
    assert entry.details == {"versions": 2, "kept": 1}

    world.service.stage.delete_line(SAMPLE_LINE_ID)  # Again, after another module failed.
    assert kept(world) == {"model versions with decisions and evidence": (1, True)}


def test_nothing_is_left_of_a_line_without_a_decision(world: World) -> None:
    add(world, "run-1")
    world.service.stage.delete_line(SAMPLE_LINE_ID)
    assert kept(world) == {}
    assert world.service.list_versions(SAMPLE_LINE_ID).items == ()
    assert world.files.uses == []


def test_the_practice_project_goes_completely_and_never_goes_live(world: World) -> None:
    version = add(world, "run-1")
    world.allow(version.id)
    assert world.service.can_serve(version.id).allowed
    project = world.projects.projects[SAMPLE_PROJECT_ID]
    world.projects.projects[SAMPLE_PROJECT_ID] = replace(project, is_sample=True)

    check = world.service.can_serve(version.id)
    assert not check.allowed and "practice project" in check.reasons[0]
    for status in (VersionStatus.SHADOW, VersionStatus.CANARY, VersionStatus.LIVE):
        with pytest.raises(StatusChangeRefusedError, match="made-up data"):
            world.service.set_status(version.id, status, reason="Try it.", traffic_percent=None)
    base = version.base.digest
    world.service.check_load(version.id, LoadPurpose.CHAT, base_digest=base)
    with pytest.raises(NotReleasedError, match="practice project"):
        world.service.check_load(version.id, LoadPurpose.PRODUCTION, base_digest=base)
    assert world.service.cards.inventory(also_never_live=True) == []

    assert kept(world) == {"model versions": (1, False)}
    world.service.stage.delete_line(SAMPLE_LINE_ID)
    assert world.service.list_versions(SAMPLE_LINE_ID).items == ()


def test_the_model_that_another_line_was_made_from_stays(world: World) -> None:
    parent = add(world, "run-1")
    child = sample_new_version("run-2", line_id=FRAUD_LINE_ID)
    world.service.register(replace(child, parent_version_id=parent.id))
    world.service.stage.delete_line(SAMPLE_LINE_ID)
    assert world.service.get(parent.id).id == parent.id


def test_a_deleted_project_loses_its_rules_and_keeps_its_decisions(world: World) -> None:
    gates = world.service.gates
    version = add(world, "run-1")
    world.allow(version.id)
    gates.set_gate(SAMPLE_PROJECT_ID, GateKind.SOURCE, is_on=False, reason="Only one folder.")
    teacher = GateRequest(
        kind=GateKind.TEACHER,
        project_id=SAMPLE_PROJECT_ID,
        title="May this model write the training data?",
        subjects=(GateSubject(type="model", id="sample/teacher", name="Teacher", version="1"),),
    )
    open_gate = gates.open_gate(teacher)
    assert [
        (it.kind, it.count) for it in world.service.stage.project_holdings(SAMPLE_PROJECT_ID)
    ] == [("decisions", 1)]

    world.service.stage.delete_project(SAMPLE_PROJECT_ID)
    world.service.stage.delete_project(SAMPLE_PROJECT_ID)
    assert all(setting.is_on for setting in gates.gate_settings(SAMPLE_PROJECT_ID))
    assert gates.get_gate(open_gate.id).state is GateState.WITHDRAWN
    assert len(gates.decisions_about(version.id)) == 1
