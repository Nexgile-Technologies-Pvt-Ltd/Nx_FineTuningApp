"""On the team server nobody approves their own work, on any route (REG-5, #163)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from itertools import combinations
from pathlib import Path

import pytest

import nx_engine.modules
from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import (
    GateDecision,
    GateKind,
    GateOverride,
    GateRefusedError,
    GateState,
    NotReleasedError,
    SignatureMissingError,
    Version,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    Actor,
    ActorKind,
    OwnWorkError,
    Right,
    RightRequiredError,
)
from nx_engine.core.types import utc_now
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID, sample_new_version
from nx_engine.modules.registry.ports import Person

from .gate_suite import ANA, LENA, OMAR
from .support import World
from .test_packs import content, the_pack

FAY = Actor(kind=ActorKind.USER, name="Fay Sample", id="person-fay")
"""She has nothing to do with the version, and may approve."""
PEOPLE = (ANA, OMAR, LENA, FAY)


class Team(World):
    """A team server. Everybody may approve, unless a test takes the right away."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, is_team=True)
        self.rights = {it.id: frozenset(Right) for it in PEOPLE}
        self.shared: set[str] = set()
        self.identity = self.security.identity
        self.identity.people = lambda project_id: [  # type: ignore[attr-defined]
            Person(actor=it, mail=None, rights=self.rights[it.id], is_shared=it.id in self.shared)
            for it in PEOPLE
        ]

    @contextmanager
    def acting(self, who: Actor) -> Iterator[None]:
        before, self.identity.acting = self.identity.acting, who
        self.identity.missing = set(Right) - self.rights.get(who.id, frozenset())
        try:
            yield
        finally:
            self.identity.acting, self.identity.missing = before, set()

    def note(self, who: Actor, action: str, type: str, id: str, **details: str) -> None:
        """As the other modules write it."""
        self.security.audit.record(
            action, type, id, details, project_id=SAMPLE_PROJECT_ID, actor=who
        )

    def approve(
        self, version: Version, who: Actor, override: GateOverride | None = None
    ) -> GateDecision | None:
        gate = self.service.ask_release(version.id)
        with self.acting(who):
            return self.service.gates.decide(
                gate.id, seen=gate.request.digest, approve=True, reason="Good.", override=override
            )


@pytest.fixture
def team(tmp_path: Path) -> Team:
    return Team(tmp_path / "nx.db")


@pytest.fixture
def version(team: Team) -> Version:
    """Ana trained it, Omar changed a row of its dataset, and Lena changed its tests."""
    version = team.service.register(sample_new_version("run-1"))
    result = team.evaluation.set_gate(version.id, GateStatus.PASSED)
    team.evaluation.gates[version.id] = replace(result, test_set_id=CLAIMS_TEST_SET_ID)
    dataset_id = version.datasets[0].dataset_version_id
    team.note(ANA, "training.run_started", "run", "run-1")
    team.note(OMAR, "datasets.row_edited", "dataset_row", "row-7", version_id=dataset_id)
    team.note(LENA, "evaluation.test_set_changed", "test_set", CLAIMS_TEST_SET_ID)
    return version


@pytest.mark.parametrize(
    ("who", "did"),
    [(ANA, "trained it"), (OMAR, "changed its dataset"), (LENA, "changed its tests")],
)
def test_who_built_it_cannot_approve_it(team: Team, version: Version, who: Actor, did: str) -> None:
    gate = team.service.ask_release(version.id)
    with pytest.raises(OwnWorkError, match=f"{who.name} {did}, so another person"):
        team.approve(version, who)
    assert team.service.gates.get_gate(gate.id).state is GateState.OPEN
    # They may still say no to it.
    with team.acting(who):
        team.service.gates.decide(
            gate.id, seen=gate.request.digest, approve=False, reason="I found a mistake."
        )


def test_somebody_else_approves_it(team: Team, version: Version) -> None:
    decision = team.approve(version, FAY)
    assert decision is not None
    assert not decision.same_person
    assert {(it.actor, it.did) for it in decision.made_by} == {
        (ANA, ("trained it",)),
        (OMAR, ("changed its dataset",)),
        (LENA, ("changed its tests",)),
    }
    assert team.service.can_serve(version.id).allowed
    assert team.service.gates.decisions_about(version.id) == (decision,)


def test_the_evidence_pack_names_builder_and_approver(team: Team, version: Version) -> None:
    team.approve(version, FAY)
    found, page = content(team, the_pack(team, version))
    decision = found["decision"]
    assert isinstance(decision, dict)
    assert (decision["same_person"], decision["decided_by"]) == (False, "Fay Sample")
    assert {it["name"]: it["did"] for it in decision["built_by"]} == {
        "Ana Sample": ["trained it"],
        "Omar Sample": ["changed its dataset"],
        "Lena Sample": ["changed its tests"],
    }
    assert [it["name"] for it in decision["approved_by"]] == ["Fay Sample"]
    assert "Ana Sample trained it. Omar Sample changed its dataset." in page
    assert "and Fay Sample approved it." in page
    assert "No second pair of eyes" not in page


def test_somebody_who_did_several_things_is_told_all_of_them(team: Team, version: Version) -> None:
    dataset_id = version.datasets[0].dataset_version_id
    team.note(ANA, "datasets.version_frozen", "dataset_version", dataset_id)
    with team.acting(ANA):
        team.service.ask_release(version.id)
    with pytest.raises(
        OwnWorkError,
        match="Ana Sample trained it, changed its dataset and asked for this decision, so",
    ):
        team.approve(version, ANA)


def test_a_problem_does_not_open_a_way_around(team: Team, version: Version) -> None:
    team.evaluation.set_gate(version.id, GateStatus.NOT_PASSED)
    override = GateOverride(approver_name="Fay Sample", ends_at=utc_now().replace(year=2099))
    with pytest.raises(OwnWorkError):
        team.approve(version, ANA, override=override)


def test_who_changed_an_earlier_version_of_the_dataset(team: Team, version: Version) -> None:
    dataset_id = version.datasets[0].dataset_version_id
    earlier = replace(team.datasets.get_version(dataset_id), id="earlier", parent_version_id=None)
    found = team.datasets.get_version

    def get_version(id: str) -> object:
        now = found(id) if id != "earlier" else earlier
        return replace(now, parent_version_id="earlier") if id == dataset_id else now

    team.datasets.get_version = get_version  # type: ignore[method-assign, assignment]
    team.note(FAY, "datasets.rows_added", "dataset_version", "earlier")
    with pytest.raises(OwnWorkError, match="changed its dataset"):
        team.approve(version, FAY)


@pytest.mark.parametrize(
    ("action", "type"),
    [
        ("datasets.version_exported", "dataset_version"),
        ("datasets.row_reviewed", "dataset_row"),
        ("registry.gate_decided", "gate"),
    ],
)
def test_who_only_judged_the_dataset_may_approve(
    team: Team, version: Version, action: str, type: str
) -> None:
    dataset_id = version.datasets[0].dataset_version_id
    team.note(FAY, action, type, dataset_id, version_id=dataset_id)
    assert team.approve(version, FAY)


# All pairs of roles


BUILDER = frozenset({Right.LOOK, Right.READ_CONTENT, Right.REVIEW, Right.BUILD})
ROLES = {
    "admin": frozenset({Right.LOOK, Right.MANAGE}),
    "builder": BUILDER,
    "approver": frozenset(Right) - {Right.BUILD, Right.MANAGE},
    "viewer": frozenset({Right.LOOK, Right.REVIEW}),
}


@pytest.mark.parametrize("roles", list(combinations(ROLES, 2)))
@pytest.mark.parametrize("built_it", [True, False])
def test_every_pair_of_roles(
    team: Team, version: Version, roles: tuple[str, str], built_it: bool
) -> None:
    """One person has both. What they may do adds up, and their own work is still theirs."""
    who = ANA if built_it else FAY
    team.rights[who.id] = ROLES[roles[0]] | ROLES[roles[1]]
    if "approver" not in roles:
        with pytest.raises(RightRequiredError):
            team.approve(version, who)
    elif built_it:
        with pytest.raises(OwnWorkError):
            team.approve(version, who)
    else:
        assert team.approve(version, who)


# Accounts that are nobody


@pytest.mark.parametrize(
    "who",
    [LOCAL_USER, THE_APP, Actor(kind=ActorKind.AGENT, name="Sample script", id="agent-1")],
)
def test_only_a_person_who_has_signed_in_approves(team: Team, version: Version, who: Actor) -> None:
    with pytest.raises(GateRefusedError, match="not a person who has signed in"):
        team.approve(version, who)


def test_a_shared_account_is_refused_as_approver(team: Team, version: Version) -> None:
    team.shared.add(FAY.id)
    with pytest.raises(GateRefusedError, match="several people use"):
        team.approve(version, FAY)
    gate = team.service.ask_release(version.id)
    with team.acting(FAY):
        made_by = team.service.gates.who_made(gate.request)
        assert "several people" in str(team.service.gates.why_not_approve(gate, made_by))


# Every other way into service


def test_the_gate_for_a_release_cannot_be_turned_off(team: Team, version: Version) -> None:
    for kind in (GateKind.PROMOTION, GateKind.ROUTING):
        with pytest.raises(GateRefusedError, match="stays on"):
            team.service.gates.set_gate(SAMPLE_PROJECT_ID, kind, is_on=False, reason="Faster.")
    team.service.gates.set_gate(
        SAMPLE_PROJECT_ID, GateKind.SOURCE, is_on=False, reason="All of them are our own."
    )


def test_a_gate_that_was_off_in_the_desktop_app_is_on_for_a_team(tmp_path: Path) -> None:
    alone = World(tmp_path / "nx.db")
    alone.service.gates.set_gate(
        SAMPLE_PROJECT_ID, GateKind.PROMOTION, is_on=False, reason="I work alone."
    )
    team = Team(tmp_path / "nx.db")
    version = team.service.register(sample_new_version("run-1"))
    team.evaluation.set_gate(version.id, GateStatus.PASSED)
    assert not team.service.can_serve(version.id).allowed


def test_a_status_without_a_decision_is_refused(team: Team, version: Version) -> None:
    with team.acting(ANA), pytest.raises(NotReleasedError):
        team.service.set_status(version.id, VersionStatus.LIVE, reason="I trained it.")


def _hold_and_let_go(team: Team, version: Version) -> None:
    team.service.hold_back(version.id, reason="It fails.")
    team.service.let_answer(version.id, reason="I think it works.")


def _sign(team: Team, version: Version) -> None:
    team.service.check_not_own_work(version.id)


@pytest.mark.parametrize("way", [_hold_and_let_go, _sign])
def test_steps_without_a_gate(
    team: Team, version: Version, way: Callable[[Team, Version], None]
) -> None:
    assert team.approve(version, FAY)
    with team.acting(ANA), pytest.raises(OwnWorkError):
        way(team, version)
    with team.acting(FAY):
        way(team, version)


def test_who_brought_a_version_in_cannot_accept_it(team: Team) -> None:
    new = replace(sample_new_version("run-2"), origin=VersionOrigin.IMPORT)
    with team.acting(ANA):
        version = team.service.register(new)
        with pytest.raises(OwnWorkError, match="brought it in"):
            team.service.check_not_own_work(version.id)
        with pytest.raises(SignatureMissingError):
            team.service.ask_release(version.id)


# One person alone


def test_the_desktop_app_lets_the_one_person_decide_and_says_so(tmp_path: Path) -> None:
    alone = World(tmp_path / "nx.db")
    version = alone.service.register(sample_new_version("run-1"))
    alone.security.audit.record("training.run_started", "run", "run-1")
    alone.allow(version.id)
    [decision] = alone.service.gates.decisions_about(version.id)
    assert decision.same_person
    assert [(it.actor, it.did) for it in decision.made_by] == [(LOCAL_USER, ("trained it",))]
    with pytest.raises(GateRefusedError, match="Only one person"):
        alone.service.gates.set_gate(
            SAMPLE_PROJECT_ID,
            GateKind.PROMOTION,
            is_on=True,
            approvals_needed=2,
            reason="Safer.",
        )


# The words of the activity log


@pytest.mark.parametrize(
    ("module", "actions"),
    [
        ("training", ["training.run_started"]),
        ("distill", ["distill.run_started"]),
        ("evaluation", ["test_set_created", "test_set_changed", "test_set_put_in_use"]),
        (
            "datasets",
            [
                *("datasets.draft_created", "datasets.rows_added", "datasets.row_edited"),
                *("datasets.version_frozen", "datasets.version_exported"),
                *("datasets.row_reviewed", "datasets.use_recorded", "datasets.check_judged"),
            ],
        ),
    ],
)
def test_the_other_modules_still_write_these_words(module: str, actions: list[str]) -> None:
    """The rule reads the log. If a module names something in another way, this test fails, and
    not the rule in silence."""
    folder = Path(nx_engine.modules.__path__[0]) / module
    code = "\n".join(path.read_text("utf-8") for path in folder.glob("*.py"))
    for action in actions:
        assert re.search(rf'"{re.escape(action)}"', code), action
