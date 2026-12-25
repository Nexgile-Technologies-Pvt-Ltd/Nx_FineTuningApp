"""A refresh may release its candidate without a question, when a person has turned that on for the
model line (MON-5, #167). Everything else that a release needs stays as it is."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import (
    GateDecision,
    GateKind,
    GateRefusedError,
    GateState,
    NotReleasedError,
    Version,
    VersionStatus,
)
from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    OwnWorkError,
    Right,
    RightRequiredError,
)
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID, sample_new_version

from .gate_suite import ANA, OMAR
from .support import World
from .team import BEN, FAY, Team
from .test_packs import content, the_pack

REASON = "Turned on by Dana Sample: the tests cover every rule."


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "nx.db")


def passed(world: World, status: GateStatus = GateStatus.PASSED) -> Version:
    version = world.service.register(sample_new_version("run-1"))
    world.evaluation.set_gate(version.id, status)
    return version


def release(world: World, version: Version) -> GateDecision:
    return world.service.release_by_rule(version.id, allowed_by=LOCAL_USER, reason=REASON)


def test_a_version_that_passed_its_tests_may_answer(world: World) -> None:
    version = passed(world)
    decision = release(world, version)
    assert (decision.by_rule, decision.is_automatic) == (True, True)
    assert (decision.decided_by, decision.reason) == (LOCAL_USER, REASON)
    assert decision.approvals == (), "nobody looked at this version"
    assert world.service.can_serve(version.id).allowed
    assert world.service.get(version.id).status is VersionStatus.CANDIDATE, "no traffic moves"
    assert release(world, version).id == decision.id


@pytest.mark.parametrize("status", [GateStatus.NOT_PASSED, GateStatus.NOT_MEASURED])
def test_a_version_that_did_not_pass_needs_a_person(world: World, status: GateStatus) -> None:
    version = passed(world, status)
    with pytest.raises(GateRefusedError, match="No rule can release this version"):
        release(world, version)
    assert not world.service.can_serve(version.id).allowed
    assert world.service.gates.list_gates().items == ()


def test_a_retired_version_does_not_come_back_by_a_rule(world: World) -> None:
    version = passed(world)
    world.service.set_status(version.id, VersionStatus.RETIRED, reason="Not needed.")
    with pytest.raises(GateRefusedError):
        release(world, version)


def test_a_version_that_no_rule_could_release_can_still_be_asked_for(world: World) -> None:
    version = passed(world, GateStatus.NOT_PASSED)
    with pytest.raises(GateRefusedError):
        release(world, version)
    assert world.service.ask_release(version.id).state is GateState.OPEN


def test_an_open_question_is_answered_by_the_rule(world: World) -> None:
    version = passed(world)
    gate = world.service.ask_release(version.id)
    assert release(world, version).gate_id == gate.id
    assert world.service.gates.get_gate(gate.id).state is GateState.APPROVED


def test_the_log_says_that_the_app_did_it(world: World) -> None:
    release(world, passed(world))
    entry = next(it for it in world.security.audit.entries if it.action == "registry.gate_decided")
    assert entry.actor == THE_APP
    assert entry.details["allowed_by"] == LOCAL_USER.name
    assert entry.details["gate_was_off"] is False


def test_the_evidence_pack_says_that_nobody_looked(world: World) -> None:
    version = passed(world)
    release(world, version)
    found, page = content(world, the_pack(world, version))
    said = json.dumps(found["decision"])
    assert '"by_rule": true' in said
    assert '"gate_was_off": false' in said
    assert "Nobody looked at this release before it happened. Local user had allowed" in page
    assert "No person decided" in page


# On the team server


@pytest.fixture
def team(tmp_path: Path) -> Team:
    return Team(tmp_path / "team.db")


def test_who_changed_its_data_cannot_have_allowed_it(team: Team) -> None:
    """Otherwise a rule would be a way around "nobody approves their own work" (REG-5)."""
    version = team.built()
    for who in (ANA, OMAR):
        with pytest.raises(OwnWorkError):
            team.service.release_by_rule(version.id, allowed_by=who, reason=REASON)
    with pytest.raises(NotReleasedError):
        team.service.set_status(version.id, VersionStatus.LIVE, reason="Go.")
    assert team.service.release_by_rule(version.id, allowed_by=FAY, reason=REASON).by_rule


def test_who_asked_for_the_refresh_counts_as_its_maker(team: Team) -> None:
    version = team.service.register(sample_new_version("run-2"))
    team.evaluation.set_gate(version.id, GateStatus.PASSED)
    team.note(BEN, "monitoring.refresh_trained", "training_run", "run-2")
    with pytest.raises(OwnWorkError, match="Ben Sample trained it"):
        team.approve(version, BEN)


def test_who_lost_the_right_does_not_allow_anything_any_more(team: Team) -> None:
    team.rights[FAY.id] = frozenset({Right.LOOK})
    with pytest.raises(RightRequiredError):
        team.service.release_by_rule(team.built().id, allowed_by=FAY, reason=REASON)


def test_no_rule_stands_in_for_two_people(team: Team) -> None:
    team.service.gates.set_gate(
        SAMPLE_PROJECT_ID,
        GateKind.PROMOTION,
        is_on=True,
        reason="Two of us look.",
        approvals_needed=2,
        actor=FAY,
    )
    with pytest.raises(GateRefusedError, match="wants two people"):
        team.service.release_by_rule(team.built().id, allowed_by=FAY, reason=REASON)
