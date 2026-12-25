"""No model writes or scores training data before a person said yes to it (REG-4)."""

from __future__ import annotations

import pytest
from nx_engine.contracts.registry import GateKind, GateOpenError, GateState
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.fakes.registry import FakeGates
from nx_engine.modules.datasets.refusals import RefusalSettings
from nx_engine.modules.datasets.runs import RunState
from nx_engine.modules.datasets.support import SupportSettings
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import PROJECT, fill
from nx_engine.modules.datasets.tests.test_pairs import SETTINGS, TEXTS, draft, run, teacher
from nx_engine.modules.datasets.tests.test_support import GOOD, JUDGE
from nx_engine.modules.datasets.tests.test_support import draft as checked_draft


def test_a_model_that_writes_rows_waits_for_a_decision(world: World) -> None:
    fill(world, TEXTS)
    world.llm.answer = teacher
    version = draft(world)
    world.gates = FakeGates(on=True)
    with pytest.raises(GateOpenError):
        world.service.pairs.start(version, SETTINGS)
    assert world.service.runs.of_version(version) == [], "nothing was started or asked"

    [gate] = world.gates.list_gates().items
    assert (gate.request.kind, gate.request.project_id) == (GateKind.TEACHER, PROJECT)
    assert gate.request.title == f"Let {OPEN_TEACHER_ID} write training data"
    [subject] = gate.request.subjects
    assert (subject.type, subject.id) == ("model", OPEN_TEACHER_ID)
    assert gate.request.evidence[0].is_ok, "the licence"

    world.gates.approve_all()
    assert run(world, version).state is RunState.SUCCEEDED
    # The yes is for the model in this project, so the next dataset starts at once.
    assert run(world, draft(world)).state is RunState.SUCCEEDED


def test_a_judge_needs_a_yes_of_its_own(world: World) -> None:
    version = checked_draft(world, GOOD)
    world.gates = FakeGates(on=True)
    with pytest.raises(GateOpenError):
        world.service.support.start(version, JUDGE)
    [gate] = world.gates.list_gates(states=(GateState.OPEN,)).items
    assert gate.request.title == f"Let {JUDGE.model_id} judge training data"


def test_a_check_without_a_model_asks_nobody(world: World) -> None:
    version = checked_draft(world, GOOD)
    world.gates = FakeGates(on=True)
    world.service.runs.wait(world.service.support.start(version, SupportSettings()).id)
    assert not world.gates.list_gates().items


def test_refusals_add_no_example_before_the_yes(world: World) -> None:
    version = checked_draft(world, GOOD)
    before = world.service.get_version(version).row_count
    world.gates = FakeGates(on=True)
    settings = RefusalSettings(model_id=OPEN_TEACHER_ID)
    with pytest.raises(GateOpenError):
        world.service.refusals.start(version, settings)
    assert world.service.get_version(version).row_count == before
