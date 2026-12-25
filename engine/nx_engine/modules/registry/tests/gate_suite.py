"""Checks that the fake gates and the real ones both have to pass."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import pytest

from nx_engine.contracts.registry import (
    MAX_OVERRIDE,
    GateChange,
    GateChangedError,
    GateClosedError,
    GateDecision,
    GateEvidence,
    GateKind,
    GateNotFoundError,
    GateOpenError,
    GateOverride,
    GateProblem,
    GateRefusedError,
    GateRequest,
    Gates,
    GateState,
    GateSubject,
)
from nx_engine.contracts.security import LOCAL_USER, Actor, ActorKind, OwnWorkError
from nx_engine.fakes.registry import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID

DANA = Actor(kind=ActorKind.USER, name="Dana Sample")
ANA, OMAR, LENA = (
    Actor(kind=ActorKind.USER, name=f"{name} Sample", id=f"person-{name.lower()}")
    for name in ("Ana", "Omar", "Lena")
)
"""People of a team server. Made up, like all names here."""
OTHER_PROJECT_ID = "01900000-0000-7000-8000-000000000002"
OVERLAP = GateProblem(id="datasets.overlap", reason="Two rows are also blind test cases.")
TOO_SMALL = GateProblem(id="datasets.too_small", reason="It has only 12 rows.")


def request(version: str = "digest-1", **more: object) -> GateRequest:
    return replace(
        GateRequest(
            kind=GateKind.DATASET,
            project_id=SAMPLE_PROJECT_ID,
            line_id=SAMPLE_LINE_ID,
            title="Use “Claims questions”, version 3, for training",
            subjects=(
                GateSubject(
                    type="dataset_version",
                    id="dataset-1",
                    name="Claims questions, version 3",
                    version=version,
                ),
            ),
            changes=(GateChange(what="Rows", before="900", after="1,200"),),
            evidence=(GateEvidence(label="Rows without a source", value="0", is_ok=True),),
        ),
        **more,  # type: ignore[arg-type]
    )


@dataclass
class Clock:
    at: datetime = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def move(self, **by: float) -> None:
        self.at += timedelta(**by)


@dataclass
class Owner:
    """A module with a step behind a gate."""

    now: GateRequest | None
    decisions: list[GateDecision] = field(default_factory=list)

    def refresh(self, request: GateRequest) -> GateRequest | None:
        return self.now

    def decided(self, decision: GateDecision) -> None:
        self.decisions.append(decision)


@dataclass
class GateHarness:
    """All gates are on, and nothing was decided yet."""

    gates: Gates
    clock: Clock
    reopen: Callable[[], Gates]
    """The same data after the app was closed and started again."""

    def ask(self, wanted: GateRequest, actor: Actor | None = None) -> str:
        with pytest.raises(GateOpenError) as caught:
            self.gates.require(wanted, actor=actor)
        return caught.value.gate_id

    def approve(self, wanted: GateRequest, **more: object) -> GateDecision:
        decision = self.gates.decide(
            self.ask(wanted),
            seen=wanted.digest,
            approve=True,
            reason="Looks right.",
            **more,  # type: ignore[arg-type]
        )
        assert decision is not None
        return decision

    def override(self, days: float = 30) -> GateOverride:
        return GateOverride(
            approver_name="Dana Sample", ends_at=self.clock.at + timedelta(days=days)
        )


class GateContractSuite:
    """Subclass it and give the fixtures ``harness``, and ``team`` for the team server."""

    def test_two_people_have_to_approve(self, team: GateHarness) -> None:
        team.gates.set_gate(
            SAMPLE_PROJECT_ID, GateKind.DATASET, is_on=True, approvals_needed=2, reason="A rule."
        )
        gate_id = team.ask(request(), ANA)
        seen = request().digest
        gates = team.gates
        assert not gates.decide(gate_id, seen=seen, approve=True, reason="Good.", actor=OMAR)
        gate = gates.get_gate(gate_id)
        assert (gate.state, gate.approvals_needed) == (GateState.OPEN, 2)
        assert [(it.by, it.reason, it.is_outdated) for it in gate.approvals] == [
            (OMAR, "Good.", False)
        ]
        assert not gates.check_gate(request()).is_allowed
        with pytest.raises(GateRefusedError, match="already"):
            gates.decide(gate_id, seen=seen, approve=True, reason="Once more.", actor=OMAR)
        decision = gates.decide(gate_id, seen=seen, approve=True, reason="Yes.", actor=LENA)
        assert decision is not None
        assert [it.by for it in decision.approvals] == [OMAR, LENA]
        assert decision.decided_by == LENA
        assert gates.check_gate(request()).is_allowed

    def test_one_refusal_is_enough(self, team: GateHarness) -> None:
        gates = team.gates
        gates.set_gate(
            SAMPLE_PROJECT_ID, GateKind.DATASET, is_on=True, approvals_needed=2, reason="A rule."
        )
        gate_id, seen = team.ask(request(), ANA), request().digest
        gates.decide(gate_id, seen=seen, approve=True, reason="Good.", actor=OMAR)
        decision = gates.decide(gate_id, seen=seen, approve=False, reason="No.", actor=LENA)
        assert decision is not None
        assert (decision.is_approved, decision.approvals) == (False, ())

    def test_the_first_approval_is_for_what_that_person_saw(self, team: GateHarness) -> None:
        gates = team.gates
        gates.set_gate(
            SAMPLE_PROJECT_ID, GateKind.DATASET, is_on=True, approvals_needed=2, reason="A rule."
        )
        gate_id = team.ask(request(), ANA)
        gates.decide(gate_id, seen=request().digest, approve=True, reason="Good.", actor=OMAR)
        changed = request(evidence=(GateEvidence(label="Rows", value="7"),))
        assert team.ask(changed) == gate_id
        assert [it.is_outdated for it in gates.get_gate(gate_id).approvals] == [True]
        assert not gates.decide(
            gate_id, seen=changed.digest, approve=True, reason="Good.", actor=LENA
        )
        decision = gates.decide(
            gate_id, seen=changed.digest, approve=True, reason="Still good.", actor=OMAR
        )
        assert decision is not None
        assert [it.by for it in decision.approvals] == [LENA, OMAR]

    def test_nobody_approves_what_they_asked_for(self, team: GateHarness) -> None:
        gate_id = team.ask(request(), ANA)
        with pytest.raises(OwnWorkError):
            team.gates.decide(
                gate_id, seen=request().digest, approve=True, reason="Good.", actor=ANA
            )
        assert team.gates.get_gate(gate_id).state is GateState.OPEN
        assert team.gates.decide(
            gate_id, seen=request().digest, approve=True, reason="Good.", actor=OMAR
        )

    @pytest.mark.parametrize("people", [0, 3])
    def test_one_or_two_people(self, team: GateHarness, people: int) -> None:
        with pytest.raises(GateRefusedError, match="One or two"):
            team.gates.set_gate(
                SAMPLE_PROJECT_ID,
                GateKind.DATASET,
                is_on=True,
                approvals_needed=people,
                reason="A rule.",
            )

    def test_a_step_waits_for_a_decision_and_then_goes_on(self, harness: GateHarness) -> None:
        wanted = request()
        gate_id = harness.ask(wanted)
        assert harness.ask(wanted) == gate_id, "the same question is asked once"
        assert not harness.gates.check_gate(wanted).is_allowed
        decision = harness.gates.decide(
            gate_id, seen=wanted.digest, approve=True, reason="  Looks right. "
        )
        assert harness.gates.require(wanted) == decision
        assert harness.gates.check_gate(wanted).is_allowed
        assert decision.reason == "Looks right."

    def test_a_decision_holds_an_exact_copy_of_what_was_seen(self, harness: GateHarness) -> None:
        decision = harness.approve(request())
        assert decision.request == request()
        assert decision.request.subjects[0].version == "digest-1"
        gate = harness.gates.get_gate(decision.gate_id)
        assert (gate.state, gate.decision) == (GateState.APPROVED, decision)

    def test_it_says_when_the_same_person_asked_and_decided(self, harness: GateHarness) -> None:
        assert harness.approve(request()).same_person
        other = request(version="digest-2")
        gate_id = harness.ask(other)
        decision = harness.gates.decide(
            gate_id, seen=other.digest, approve=True, reason="A reason.", actor=DANA
        )
        assert decision is not None
        assert (decision.requested_by, decision.decided_by) == (LOCAL_USER, DANA)
        assert not decision.same_person

    def test_another_version_needs_another_decision(self, harness: GateHarness) -> None:
        harness.approve(request("digest-1"))
        harness.ask(request("digest-2"))

    def test_other_evidence_later_does_not_end_a_decision(self, harness: GateHarness) -> None:
        decision = harness.approve(request())
        later = request(evidence=(GateEvidence(label="Used by", value="2 versions"),))
        assert harness.gates.require(later) == decision

    def test_the_evidence_changes_while_the_gate_is_open(self, harness: GateHarness) -> None:
        old, new = request(), request(evidence=(GateEvidence(label="Rows", value="7"),))
        gate_id = harness.ask(old)
        assert harness.ask(new) == gate_id
        with pytest.raises(GateChangedError):
            harness.gates.decide(gate_id, seen=old.digest, approve=True, reason="A reason.")
        assert harness.gates.get_gate(gate_id).request == new
        assert harness.gates.decide(gate_id, seen=new.digest, approve=True, reason="A reason.")

    def test_the_owner_brings_the_evidence_up_to_date(self, harness: GateHarness) -> None:
        old, new = request(), request(evidence=(GateEvidence(label="Rows", value="7"),))
        owner = Owner(old)
        harness.gates.provide_owner(GateKind.DATASET, owner)
        gate_id = harness.ask(old)
        harness.clock.move(minutes=5)
        owner.now = new
        with pytest.raises(GateChangedError):
            harness.gates.decide(gate_id, seen=old.digest, approve=True, reason="A reason.")
        gate = harness.gates.get_gate(gate_id)
        assert (gate.request, gate.changed_at > gate.opened_at) == (new, True)
        assert owner.decisions == []
        decision = harness.gates.decide(gate_id, seen=new.digest, approve=True, reason="A reason.")
        assert owner.decisions == [decision]

    def test_a_step_that_is_gone_closes_its_gate(self, harness: GateHarness) -> None:
        owner = Owner(None)
        harness.gates.provide_owner(GateKind.DATASET, owner)
        gate_id = harness.ask(request())
        assert harness.gates.get_gate(gate_id).state is GateState.WITHDRAWN
        with pytest.raises(GateClosedError):
            harness.gates.decide(gate_id, seen="x", approve=True, reason="A reason.")

    def test_the_app_is_closed_in_the_middle(self, harness: GateHarness) -> None:
        gate_id = harness.ask(request())
        gates = harness.reopen()
        [gate] = gates.list_gates(states=(GateState.OPEN,)).items
        assert (gate.id, gate.request) == (gate_id, request())
        gates.decide(gate_id, seen=gate.request.digest, approve=True, reason="A reason.")
        assert harness.reopen().check_gate(request()).is_allowed

    def test_a_decision_needs_a_reason(self, harness: GateHarness) -> None:
        gate_id = harness.ask(request())
        for approve in (True, False):
            with pytest.raises(GateRefusedError, match="reason"):
                harness.gates.decide(gate_id, seen=request().digest, approve=approve, reason="  ")

    def test_a_refusal_stops_the_step(self, harness: GateHarness) -> None:
        gate_id = harness.ask(request())
        harness.gates.decide(
            gate_id, seen=request().digest, approve=False, reason="Too few rows from claims."
        )
        check = harness.gates.check_gate(request())
        assert not check.is_allowed
        assert "Too few rows from claims." in check.reason
        assert harness.ask(request()) != gate_id, "a new question, and the old answer stays"

    def test_a_gate_is_answered_once(self, harness: GateHarness) -> None:
        decision = harness.approve(request())
        with pytest.raises(GateClosedError):
            harness.gates.decide(
                decision.gate_id, seen=request().digest, approve=False, reason="A reason."
            )

    def test_problems_cannot_be_approved_in_the_normal_way(self, harness: GateHarness) -> None:
        wanted = request(problems=(OVERLAP,))
        gate_id = harness.ask(wanted)
        with pytest.raises(GateRefusedError, match="blind test cases"):
            harness.gates.decide(gate_id, seen=wanted.digest, approve=True, reason="A reason.")
        harness.gates.decide(gate_id, seen=wanted.digest, approve=False, reason="A reason.")

    def test_an_override_ends(self, harness: GateHarness) -> None:
        wanted = request(problems=(OVERLAP,))
        decision = harness.approve(wanted, override=harness.override(days=30))
        assert decision.override == harness.override(days=30)
        assert harness.gates.require(wanted) == decision
        harness.clock.move(days=30)
        check = harness.gates.check_gate(wanted)
        assert (check.is_allowed, check.reason) == (False, "The override ended on 2026-12-31.")
        harness.ask(wanted)
        # Not even when the problems are gone: the person decided for a limited time.
        assert not harness.gates.check_gate(request()).is_allowed

    def test_an_override_covers_only_the_problems_that_were_seen(
        self, harness: GateHarness
    ) -> None:
        harness.approve(request(problems=(OVERLAP,)), override=harness.override())
        both = request(problems=(OVERLAP, TOO_SMALL))
        assert "only 12 rows" in harness.gates.check_gate(both).reason
        harness.ask(both)

    @pytest.mark.parametrize("days", [-1, 0, MAX_OVERRIDE.days + 0.01, 10_000])
    def test_an_override_with_a_bad_end_is_refused(self, harness: GateHarness, days: float) -> None:
        wanted = request(problems=(OVERLAP,))
        gate_id = harness.ask(wanted)
        with pytest.raises(GateRefusedError, match="90 days"):
            harness.gates.decide(
                gate_id,
                seen=wanted.digest,
                approve=True,
                reason="A reason.",
                override=harness.override(days),
            )

    def test_an_override_needs_a_name_and_a_problem(self, harness: GateHarness) -> None:
        nameless = replace(harness.override(), approver_name=" ")
        with pytest.raises(GateRefusedError, match="name"):
            harness.approve(request(problems=(OVERLAP,)), override=nameless)
        with pytest.raises(GateRefusedError, match="only for a step with problems"):
            harness.approve(request("digest-2"), override=harness.override())

    def test_a_gate_that_is_off_lets_the_step_through_and_notes_it(
        self, harness: GateHarness
    ) -> None:
        kind, reason = GateKind.DATASET, "One person works here."
        with pytest.raises(GateRefusedError, match="reason"):
            harness.gates.set_gate(SAMPLE_PROJECT_ID, kind, is_on=False, reason="")
        harness.gates.set_gate(SAMPLE_PROJECT_ID, kind, is_on=False, reason=reason)
        decision = harness.gates.require(request())
        assert decision.is_automatic
        assert not decision.same_person
        assert reason in decision.reason
        assert harness.gates.require(request()) == decision
        # A problem still needs a person, and other projects still ask.
        harness.ask(request("digest-2", problems=(OVERLAP,)))
        harness.ask(request("digest-3", project_id=OTHER_PROJECT_ID))

    def test_the_settings_name_each_gate(self, harness: GateHarness) -> None:
        before = harness.gates.gate_settings(SAMPLE_PROJECT_ID)
        assert [s.kind for s in before] == list(GateKind)
        assert all(s.is_on and s.reason is None for s in before)
        harness.gates.set_gate(
            SAMPLE_PROJECT_ID, GateKind.ROUTING, is_on=False, reason="A reason.", actor=DANA
        )
        after = {s.kind: s for s in harness.gates.gate_settings(SAMPLE_PROJECT_ID)}
        assert (after[GateKind.ROUTING].is_on, after[GateKind.ROUTING].changed_by) == (False, DANA)
        assert after[GateKind.DATASET].is_on

    def test_a_decision_can_end_early(self, harness: GateHarness) -> None:
        decision = harness.approve(request())
        with pytest.raises(GateRefusedError):
            harness.gates.end_decision(decision.id, reason=" ")
        ended = harness.gates.end_decision(decision.id, reason="The source was withdrawn.")
        assert ended.ended_at == harness.clock.at
        assert "The source was withdrawn." in harness.gates.check_gate(request()).reason
        assert harness.gates.get_gate(decision.gate_id).decision == ended

    def test_a_question_can_be_withdrawn(self, harness: GateHarness) -> None:
        gate_id = harness.ask(request())
        gate = harness.gates.withdraw_gate(gate_id, reason="Not needed any more.")
        assert gate.state is GateState.WITHDRAWN
        with pytest.raises(GateClosedError):
            harness.gates.withdraw_gate(gate_id, reason="Again.")

    def test_every_decision_about_one_object(self, harness: GateHarness) -> None:
        first = harness.approve(request("digest-1"))
        harness.clock.move(hours=1)
        second = harness.approve(request("digest-2"))
        assert harness.gates.decisions_about("dataset-1") == (second, first)
        assert harness.gates.decisions_about("dataset-1", kind=GateKind.SOURCE) == ()
        assert harness.gates.decisions_about("other") == ()

    def test_the_list_has_filters_and_pages(self, harness: GateHarness) -> None:
        for number in range(3):
            harness.clock.move(hours=1)
            subject = GateSubject(type="source", id=f"s{number}", name="A folder", version="1")
            harness.ask(request(kind=GateKind.SOURCE, subjects=(subject,)))
        harness.approve(request())
        gates = harness.gates
        first = gates.list_gates(limit=3)
        rest = gates.list_gates(limit=3, cursor=first.next_cursor)
        assert (len(first.items), len(rest.items), rest.next_cursor) == (3, 1, None)
        assert len({gate.id for gate in (*first.items, *rest.items)}) == 4
        found = gates.list_gates(kinds=(GateKind.SOURCE,), states=(GateState.OPEN,)).items
        assert [gate.request.subjects[0].id for gate in found] == ["s2", "s1", "s0"]
        assert gates.list_gates(project_id=OTHER_PROJECT_ID).items == ()

    def test_unknown_ids(self, harness: GateHarness) -> None:
        with pytest.raises(GateNotFoundError):
            harness.gates.get_gate("nope")
        with pytest.raises(GateNotFoundError):
            harness.gates.decide("nope", seen="x", approve=True, reason="A reason.")
        with pytest.raises(GateNotFoundError):
            harness.gates.end_decision("nope", reason="A reason.")
