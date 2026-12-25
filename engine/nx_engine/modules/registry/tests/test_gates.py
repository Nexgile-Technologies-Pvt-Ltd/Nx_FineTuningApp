"""The real gates pass the checks of the contract, and leave their traces in the database."""

from __future__ import annotations

import re
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import (
    GateChangedError,
    GateClosedError,
    GateDecision,
    GateKind,
    GateOpenError,
    GateOverride,
    GateRefusedError,
    GateRequest,
    Gates,
    GateState,
    LoadPurpose,
    NotReleasedError,
    Version,
    VersionDamagedError,
    VersionStatus,
)
from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    AuditCategory,
    AuditUnavailableError,
)
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.registry.models import VersionRow

from .gate_suite import DANA, Clock, GateContractSuite, GateHarness, Owner, request
from .support import World


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def world(tmp_path: Path, clock: Clock) -> World:
    return World(tmp_path / "nx.db", clock=clock)


class TestGateService(GateContractSuite):
    @pytest.fixture
    def harness(self, world: World, clock: Clock, tmp_path: Path) -> GateHarness:
        def reopen() -> Gates:
            return World(tmp_path / "nx.db", clock=clock).service.gates

        return GateHarness(gates=world.service.gates, clock=clock, reopen=reopen)


# The release of a version, and every way that could go around it


@pytest.fixture
def version(world: World) -> Version:
    """Registered and signed, but never tested and not released."""
    return world.service.register(sample_new_version("run-1"))


def approve(world: World, version: Version, days: float | None = None) -> GateDecision:
    gate = world.service.ask_release(version.id)
    override = None
    if days is not None:
        ends = world.service.gates.get_gate(gate.id).opened_at + timedelta(days=days)
        override = GateOverride(approver_name="Dana Sample", ends_at=ends)
    return world.service.gates.decide(
        gate.id,
        seen=gate.request.digest,
        approve=True,
        reason="Better on household claims.",
        override=override,
    )


def every_way_into_service(world: World, version: Version) -> dict[str, bool]:
    """Tries each one. True means that it let the version through."""
    service, found = world.service, {}
    found["the router asks"] = service.can_serve(version.id).allowed
    try:
        service.check_load(version.id, LoadPurpose.PRODUCTION, base_digest=version.base.digest)
        found["serving loads it"] = True
    except NotReleasedError:
        found["serving loads it"] = False
    for status in (VersionStatus.SHADOW, VersionStatus.CANARY, VersionStatus.LIVE):
        percent = 10 if status is VersionStatus.CANARY else None
        try:
            with world.service._session() as session:
                row = session.get(VersionRow, version.id)
                assert row is not None
                before = row.status
            service.set_status(version.id, status, reason="Go.", traffic_percent=percent)
            found[status.value] = True
        except NotReleasedError:
            found[status.value] = False
        with world.service._session() as session:
            row = session.get(VersionRow, version.id)
            assert row is not None
            row.status, row.traffic_percent = before, 0
    return found


@pytest.mark.parametrize(
    "result",
    [GateStatus.NOT_PASSED, GateStatus.NOT_MEASURED, GateStatus.OUT_OF_DATE],
)
def test_a_version_that_failed_or_skipped_its_tests_is_not_released_in_the_normal_way(
    world: World, version: Version, result: GateStatus
) -> None:
    world.evaluation.set_gate(version.id, result)
    gate = world.service.ask_release(version.id)
    assert gate.request.problems
    with pytest.raises(GateRefusedError):
        approve(world, version)
    assert not any(every_way_into_service(world, version).values())


def test_a_passed_version_still_needs_a_person(world: World, version: Version) -> None:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    assert not any(every_way_into_service(world, version).values())
    assert world.service.can_serve(version.id).reasons == (
        "v1 is not released. Nobody has decided about this yet.",
    )
    approve(world, version)
    assert all(every_way_into_service(world, version).values())


def test_a_failed_test_after_the_decision_stops_a_candidate(world: World, version: Version) -> None:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    approve(world, version)
    world.evaluation.set_gate(version.id, GateStatus.OUT_OF_DATE)
    assert not any(every_way_into_service(world, version).values())


def test_a_failed_test_does_not_stop_the_live_version_or_the_way_back(world: World) -> None:
    """A single check must not take a model out of service without a person (#165, #168)."""
    old, new = world.add("run-1"), world.add("run-2")
    world.service.set_status(old.id, VersionStatus.LIVE, reason="First.")
    world.service.set_status(new.id, VersionStatus.LIVE, reason="Better.", replaces=old.id)
    for version in (old, new):
        world.evaluation.set_gate(version.id, GateStatus.NOT_PASSED)
        assert world.service.can_serve(version.id).allowed
    world.service.set_status(old.id, VersionStatus.LIVE, reason="Go back.", replaces=new.id)


def test_an_override_that_has_ended_has_no_effect(
    world: World, version: Version, clock: Clock
) -> None:
    approve(world, version, days=10)
    assert all(every_way_into_service(world, version).values())
    clock.move(days=10)
    assert not any(every_way_into_service(world, version).values())
    assert "The override ended on 2026-12-11." in world.service.can_serve(version.id).reasons[0]


def test_an_override_also_ends_for_a_live_version(
    world: World, version: Version, clock: Clock
) -> None:
    approve(world, version, days=10)
    world.service.set_status(version.id, VersionStatus.LIVE, reason="Urgent.")
    clock.move(days=10)
    assert not world.service.can_serve(version.id).allowed
    with pytest.raises(NotReleasedError):
        world.service.check_load(
            version.id, LoadPurpose.PRODUCTION, base_digest=version.base.digest
        )
    # A test or a chat is still possible.
    world.service.check_load(version.id, LoadPurpose.CHAT, base_digest=version.base.digest)


def test_with_its_gate_off_a_version_still_has_to_pass(world: World, version: Version) -> None:
    gates = world.service.gates
    gates.set_gate(
        version.project_id, GateKind.PROMOTION, is_on=False, reason="I am the only user."
    )
    world.evaluation.set_gate(version.id, GateStatus.NOT_PASSED)
    assert not any(every_way_into_service(world, version).values())
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    assert all(every_way_into_service(world, version).values())
    [decision] = gates.decisions_about(version.id)  # one note, not one for each step
    assert (decision.is_automatic, decision.decided_by) == (True, THE_APP)
    assert "I am the only user." in decision.reason


@pytest.mark.parametrize("after", [VersionStatus.CANDIDATE, VersionStatus.RETIRED])
def test_a_version_that_leaves_service_needs_a_new_decision(
    world: World, after: VersionStatus
) -> None:
    version = world.add()
    if after is VersionStatus.CANDIDATE:
        world.service.set_status(
            version.id, VersionStatus.CANARY, reason="Try it.", traffic_percent=5
        )
    world.service.set_status(version.id, after, reason="Wrong limits.")
    [decision] = world.service.gates.decisions_about(version.id)
    assert "Wrong limits." in str(decision.end_reason)
    if after is VersionStatus.RETIRED:
        with pytest.raises(GateRefusedError, match="retired"):
            world.service.ask_release(version.id)
        world.service.set_status(version.id, VersionStatus.CANDIDATE, reason="Try it again.")
    assert not world.service.can_serve(version.id).allowed
    approve(world, version)
    assert world.service.can_serve(version.id).allowed


def test_the_decision_names_exactly_what_was_released(world: World, version: Version) -> None:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    request = approve(world, version).request
    [subject] = request.subjects
    assert (subject.type, subject.id) == ("version", version.id)
    assert re.fullmatch(r"[0-9a-f]{64}", subject.version), "the digest of all that it is made of"
    refs = {line.ref for line in request.evidence}
    assert {version.base.digest, version.datasets[0].digest} <= refs
    assert any(line.label == "Tests" and line.is_ok for line in request.evidence)
    assert any("No decision about it is stored." in line.value for line in request.evidence)


def test_with_its_gate_off_nobody_is_asked(world: World, version: Version) -> None:
    kind = GateKind.PROMOTION
    world.service.gates.set_gate(version.project_id, kind, is_on=False, reason="Only me here.")
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    gate = world.service.ask_release(version.id)
    assert gate.state is GateState.APPROVED
    assert gate.decision is not None
    assert gate.decision.is_automatic


def test_new_test_results_while_the_page_is_open(world: World, version: Version) -> None:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    gate = world.service.ask_release(version.id)
    world.evaluation.set_gate(version.id, GateStatus.NOT_PASSED)
    with pytest.raises(GateChangedError):
        world.service.gates.decide(
            gate.id, seen=gate.request.digest, approve=True, reason="A reason."
        )
    assert not world.service.can_serve(version.id).allowed


def test_a_damaged_or_released_version_opens_no_page(world: World) -> None:
    version = world.add()
    with pytest.raises(GateRefusedError, match="released already"):
        world.service.ask_release(version.id)
    world.damage(version.id)
    with pytest.raises(VersionDamagedError):
        world.service.ask_release(version.id)


# What stays behind


def test_each_step_is_in_the_activity_log(world: World, version: Version) -> None:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    decision = approve(world, version)
    gates = world.service.gates
    gates.end_decision(decision.id, reason="It gave wrong limits.")
    gates.set_gate(version.project_id, GateKind.DATASET, is_on=False, reason="Only me here.")
    entries = {entry.action: entry for entry in world.security.audit.search().entries}
    decided = entries["registry.gate_decided"]
    assert decided.category is AuditCategory.APPROVAL
    assert decided.details["subject_version"] == decision.request.subjects[0].version
    assert decided.details["same_person"] is True
    assert {"registry.gate_opened", "registry.decision_ended"} <= set(entries)
    setting = entries["registry.gate_set"]
    assert setting.category is AuditCategory.POLICY_CHANGE
    assert setting.details["reason"] == "Only me here."


def test_without_the_activity_log_nothing_is_decided(world: World, version: Version) -> None:
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    gate = world.service.ask_release(version.id)
    world.security.audit.available = False
    with pytest.raises(AuditUnavailableError):
        approve(world, version)
    world.security.audit.available = True
    assert world.service.gates.get_gate(gate.id).state is GateState.OPEN


def test_the_decider_can_be_somebody_else(tmp_path: Path) -> None:
    """The place where the second approver of R2 comes in (#163)."""

    def not_your_own(request: GateRequest, asked_by: Actor, decides: Actor) -> str | None:
        return "You asked for this step yourself." if asked_by == decides else None

    world = World(tmp_path / "nx.db", decider_rule=not_your_own)
    version = world.service.register(sample_new_version("run-1"))
    world.evaluation.set_gate(version.id, GateStatus.PASSED)
    with pytest.raises(GateRefusedError, match="yourself"):
        approve(world, version)
    gate = world.service.ask_release(version.id)
    decision = world.service.gates.decide(
        gate.id, seen=gate.request.digest, approve=True, reason="I looked at it.", actor=DANA
    )
    assert not decision.same_person


def test_a_step_that_fails_after_the_decision_does_not_undo_it(world: World) -> None:
    class Broken(Owner):
        def decided(self, decision: GateDecision) -> None:
            raise RuntimeError("made up")

    world.service.gates.provide_owner(GateKind.DATASET, Broken(request()))
    with pytest.raises(GateOpenError) as caught:
        world.service.gates.require(request())
    world.service.gates.decide(
        caught.value.gate_id, seen=request().digest, approve=True, reason="A reason."
    )
    assert world.service.gates.check_gate(request()).is_allowed


def test_two_answers_at_once(world: World) -> None:
    with pytest.raises(GateOpenError) as caught:
        world.service.gates.require(request())
    barrier = threading.Barrier(4)
    results: list[bool | None] = []

    def answer(approve: bool) -> None:
        barrier.wait()
        try:
            world.service.gates.decide(
                caught.value.gate_id, seen=request().digest, approve=approve, reason="A reason."
            )
            results.append(approve)
        except GateClosedError:
            results.append(None)

    threads = [threading.Thread(target=answer, args=(n % 2 == 0,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len([r for r in results if r is not None]) == 1
