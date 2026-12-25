"""No request goes to another model without a decision, while the gate for it is on."""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import UTC, datetime

import pytest

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import Gate, GateKind, GateOpenError, GateState
from nx_engine.contracts.router import ModelKind, RolloutState, TargetSpec
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID, FakeGates
from nx_engine.modules.router.agents import AgentValues
from nx_engine.modules.router.policies import PolicyChangedError, PolicyNotAllowedError
from nx_engine.modules.router.targets import LINE

from .support import World
from .test_learned import Stage
from .test_policy import CLAIMS, CLAIMS_LINE, activate, live_version, policy, rule, save
from .test_rollout_limits import ERRORS, limit
from .test_rollouts import STEPS


@pytest.fixture
def strict(world: World) -> World:
    """The gates are on, and an agent of the project asks a frontier model."""
    world.gates = FakeGates(on=True)
    world.router = world.service()
    world.gates.provide_owner(GateKind.ROUTING, world.router.approval)
    world.now = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
    live_version(world)
    for version_id in (LIVE_VERSION_ID, PASSED_VERSION_ID):
        world.evaluation.set_gate(version_id, GateStatus.PASSED)
    world.add_agent(world.add_model(name="Sample: Frontier", kind=ModelKind.FRONTIER, region="us"))
    return world


def waiting(world: World) -> list[Gate]:
    return list(world.gates.list_gates(states=(GateState.OPEN,)).items)


def test_a_new_policy_waits_for_a_decision(strict: World) -> None:
    before = strict.router.routing.policies.active()
    revision = save(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    with pytest.raises(GateOpenError):
        strict.router.activate_draft(revision=revision, reason="Sample")
    assert strict.router.routing.policies.active().id == before.id, "nothing changed yet"

    [gate] = waiting(strict)
    assert gate.request.project_id == CLAIMS_PROJECT_ID
    assert gate.request.screen_path == "/router/policy/draft"
    texts = [it.after or "" for it in gate.request.changes]
    assert any("New rule “Claims”" in it for it in texts)
    assert any("moves from “Sample: Frontier”" in it for it in texts)
    [tests, cost] = gate.request.evidence
    assert tests.is_ok
    assert f"for “{CLAIMS}”" in tests.label
    assert "no requests to compare" in cost.value

    strict.gates.approve_all()
    after = strict.router.activate_draft(revision=revision, reason="Sample")
    assert after.is_active


def test_an_approval_is_only_for_what_the_person_has_read(strict: World) -> None:
    revision = save(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    with pytest.raises(GateOpenError):
        strict.router.activate_draft(revision=revision, reason="Sample")
    strict.gates.approve_all()
    revision = save(strict, policy(rule("Everything", CLAIMS_LINE)))
    with pytest.raises(GateOpenError):
        strict.router.activate_draft(revision=revision, reason="Sample")


def test_every_project_with_an_agent_decides(strict: World) -> None:
    model = strict.router.agents.rows()[0].model
    strict.router.agents.add(SERVICE_PROJECT_ID, AgentValues(name="Another one", model=model))
    revision = save(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    with pytest.raises(GateOpenError):
        strict.router.activate_draft(revision=revision, reason="Sample")
    gates = waiting(strict)
    assert {it.request.project_id for it in gates} == {CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID}

    first = gates[0]
    strict.gates.decide(first.id, seen=first.request.digest, approve=True, reason="Sample")
    with pytest.raises(GateOpenError):
        strict.router.activate_draft(revision=revision, reason="Sample")
    strict.gates.approve_all()
    assert strict.router.activate_draft(revision=revision, reason="Sample").is_active


def test_nobody_decides_about_a_draft_that_cannot_become_active(strict: World) -> None:
    revision = save(strict, policy(rule("Claims", "gone", tasks=(CLAIMS,))))
    with pytest.raises(PolicyNotAllowedError):
        strict.router.activate_draft(revision=revision, reason="Sample")
    with pytest.raises(PolicyChangedError):
        strict.router.activate_draft(revision=revision + 1, reason="Sample")
    assert waiting(strict) == []


def test_the_question_follows_the_draft(strict: World) -> None:
    routing = strict.router.routing
    revision = save(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    with pytest.raises(GateOpenError):
        strict.router.activate_draft(revision=revision, reason="Sample")
    [gate] = waiting(strict)
    approval = strict.router.approval
    assert approval.refresh(gate.request) == gate.request
    save(strict, policy(rule("Everything", CLAIMS_LINE)))
    assert approval.refresh(gate.request) is None, "another draft needs another question"
    routing.policies.discard_draft()
    assert approval.refresh(gate.request) is None


def test_the_way_back_never_waits(strict: World) -> None:
    first = strict.router.routing.policies.active()
    with pytest.raises(GateOpenError):
        activate(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    strict.gates.approve_all()
    draft = strict.router.routing.policies.draft()
    assert draft is not None
    strict.router.activate_draft(revision=draft.revision, reason="Sample")
    assert strict.router.return_to(first.id).id == first.id
    assert waiting(strict) == []


def test_without_an_agent_there_is_nothing_to_decide(strict: World) -> None:
    for row in strict.router.agents.rows():
        strict.router.archive_agent(row.id)
    assert activate(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,)))).is_active


def test_a_move_in_steps_needs_one_decision_for_its_plan(strict: World) -> None:
    with pytest.raises(GateOpenError):
        activate(strict, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    strict.gates.approve_all()
    draft = strict.router.routing.policies.draft()
    assert draft is not None
    strict.router.activate_draft(revision=draft.revision, reason="Sample")

    def start() -> str:
        return strict.router.start_rollout(
            CLAIMS, PASSED_VERSION_ID, reason="Sample", steps=STEPS
        ).id

    with pytest.raises(GateOpenError):
        start()
    assert strict.router.list_rollouts() == []
    [gate] = waiting(strict)
    assert gate.request.line_id == CLAIMS_LINE_ID
    shares, next_step = gate.request.changes
    assert shares.after is not None
    assert shares.after.endswith("in steps of 10%, 50%, 100%")
    assert next_step.after == "A person takes it."
    assert all(it.is_ok for it in gate.request.evidence)
    assert strict.router.approval.refresh(gate.request) == gate.request
    with pytest.raises(GateOpenError):
        strict.router.rollouts.start(
            CLAIMS,
            PASSED_VERSION_ID,
            reason="Sample",
            steps=STEPS,
            limits=[limit(ERRORS)],
            goes_on_alone=True,
        )
    [by_itself] = waiting(strict)  # it takes the place of the first question
    assert by_itself.request.changes[1].after == (
        "The app takes it by itself while the limits are kept."
    )

    with pytest.raises(GateOpenError):
        start()
    strict.gates.approve_all()
    move = start()
    strict.router.next_step(move, reason="Sample")
    taken_back = strict.router.take_back(move, reason="Sample")
    assert taken_back.state is RolloutState.TAKEN_BACK
    assert waiting(strict) == [], "steps of the plan and the way back need nothing more"

    strict.registry.allow(PASSED_VERSION_ID)
    with pytest.raises(GateOpenError):
        start()


def test_another_usual_model_waits_for_a_decision(strict: World) -> None:
    [agent] = strict.router.agents.rows()
    line = f"{LINE}{CLAIMS_LINE_ID}"
    strict.router.change_agent(agent.id, AgentValues(name="A new name", model=agent.model))
    with pytest.raises(GateOpenError):
        strict.router.change_agent(agent.id, AgentValues(name="A new name", model=line))
    assert strict.router.agents.get(agent.id).model == agent.model
    [gate] = waiting(strict)
    [change, _] = gate.request.changes
    assert change.before == "“Sample: Frontier”"
    strict.gates.approve_all()
    strict.router.change_agent(agent.id, AgentValues(name="A new name", model=line))
    assert strict.router.agents.get(agent.id).model == line
    strict.router.change_agent(agent.id, AgentValues(name="A new name", model=agent.model))
    assert strict.router.agents.get(agent.id).model == agent.model, "back in one action"


def test_another_service_behind_a_model_in_use_waits_for_a_decision(strict: World) -> None:
    [agent] = strict.router.agents.rows()
    assert agent.model is not None
    row = strict.router.targets.row(agent.model)
    assert row is not None
    names = [it.name for it in fields(TargetSpec)]
    spec = TargetSpec(**{name: getattr(row, name) for name in names})
    strict.router.register_target(replace(spec, name="Only a new name"), target_id=row.id)

    elsewhere = replace(spec, base_url="https://other.example/v1")
    with pytest.raises(GateOpenError):
        strict.router.register_target(elsewhere, target_id=row.id)
    [gate] = waiting(strict)
    [change, _] = gate.request.changes
    assert (change.what, change.after) == ("Address", "https://other.example/v1")
    strict.gates.approve_all()
    strict.router.register_target(elsewhere, target_id=row.id)

    # Nobody sends anything to this one, so nobody has to say yes.
    strict.router.archive_agent(agent.id)
    strict.router.register_target(spec, target_id=row.id)
    assert waiting(strict) == []


def test_a_router_model_chooses_only_after_a_decision(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = Stage(world, monkeypatch)
    trained, newer = stage.train(), stage.train()
    world.gates.set_gate(CLAIMS_PROJECT_ID, GateKind.ROUTING, is_on=True, reason="Sample")
    with pytest.raises(GateOpenError):
        stage.learned.turn_on(trained.id)
    assert not stage.learned.get(trained.id).is_on
    assert not stage.settings().learned
    [gate] = waiting(world)
    assert gate.request.line_id == CLAIMS_LINE_ID
    assert gate.request.screen_path == "/router/router-model"
    [requests, _] = gate.request.changes
    assert requests.before == "The rule chooses: “Claims”"
    assert requests.after is not None
    assert "“Sample: Calculating”" in requests.after
    [exam] = gate.request.evidence
    assert exam.is_ok
    assert "good answers" in exam.value
    assert world.router.approval.refresh(gate.request) == gate.request

    world.gates.approve_all()
    assert stage.learned.turn_on(trained.id).is_on
    stage.learned.turn_off(trained.id)
    assert stage.learned.turn_on(trained.id).is_on, "it is the same one, against the same rules"
    with pytest.raises(GateOpenError):
        stage.learned.turn_on(newer.id)
    assert stage.learned.get(trained.id).is_on, "the old one goes on until somebody said yes"
