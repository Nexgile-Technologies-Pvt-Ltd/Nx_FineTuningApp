"""Somebody else approves while the only approver is away (REG-5, #163)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from nx_engine.contracts.registry import GateRefusedError, Version
from nx_engine.contracts.security import OwnWorkError, Right, RightRequiredError
from nx_engine.core.types import utc_now
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID as PROJECT
from nx_engine.modules.registry.stand_ins import LONGEST_DAYS, StandIn

from .gate_suite import ANA, LENA, OMAR
from .team import BEN, FAY, Team
from .test_packs import content, the_pack

BUILDER = frozenset({Right.LOOK, Right.BUILD})


class Clock:
    def __init__(self) -> None:
        self.now = utc_now()

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def team(tmp_path: Path, clock: Clock) -> Team:
    """Fay is the only approver, and Lena the admin. All others are builders."""
    team = Team(tmp_path / "nx.db", clock=clock)
    team.rights = dict.fromkeys(team.rights, BUILDER)
    team.rights[FAY.id] = BUILDER | {Right.APPROVE}
    team.rights[LENA.id] = frozenset({Right.LOOK, Right.MANAGE})
    return team


@pytest.fixture
def version(team: Team) -> Version:
    return team.built()


def name(team: Team, who: str = BEN.id, days: int = 14, reason: str = "Fay is away.") -> StandIn:
    until = team.service.stand_ins._clock() + timedelta(days=days)
    return team.service.stand_ins.name(PROJECT, who, until=until, reason=reason)


@pytest.mark.parametrize("by", [FAY, LENA])
def test_an_approver_or_an_admin_names_somebody_and_the_log_has_it(
    team: Team, version: Version, by: object
) -> None:
    with pytest.raises(RightRequiredError, match="may not approve"):
        team.approve(version, BEN)
    with team.acting(by):  # type: ignore[arg-type]
        assert team.service.stand_ins.can_name(PROJECT)
        name(team)
    decision = team.approve(version, BEN)
    assert decision is not None
    [approval] = decision.approvals
    assert (approval.by, approval.named_by) == (BEN, by.name)  # type: ignore[attr-defined]
    named = team.security.audit.entries[-1]
    named = next(it for it in team.security.audit.entries if it.action == "registry.stand_in_named")
    assert named.actor == by
    assert (named.details["person_id"], named.details["reason"]) == (BEN.id, "Fay is away.")
    _, page = content(team, the_pack(team, version))
    assert f"Ben Sample (stood in, named by {by.name})" in page  # type: ignore[attr-defined]


def test_a_builder_can_name_nobody(team: Team) -> None:
    with team.acting(OMAR):
        assert not team.service.stand_ins.can_name(PROJECT)
        with pytest.raises(RightRequiredError):
            name(team)


def test_who_stands_in_can_name_nobody(team: Team) -> None:
    with team.acting(FAY):
        name(team)
    with team.acting(BEN), pytest.raises(RightRequiredError):
        name(team, OMAR.id)


def test_who_stands_in_cannot_approve_their_own_work(team: Team, version: Version) -> None:
    with team.acting(FAY):
        name(team, ANA.id)
    with pytest.raises(OwnWorkError):
        team.approve(version, ANA)


def test_it_ends_after_the_last_day(team: Team, version: Version, clock: Clock) -> None:
    with team.acting(FAY):
        name(team, days=3)
    clock.now += timedelta(days=4)
    assert team.service.stand_ins.in_force(PROJECT) == ()
    with pytest.raises(RightRequiredError):
        team.approve(version, BEN)


def test_it_can_be_ended_early(team: Team, version: Version) -> None:
    with team.acting(FAY):
        stand_in = name(team)
        team.service.stand_ins.end(PROJECT, stand_in.id)
        team.service.stand_ins.end(PROJECT, stand_in.id)  # a second click changes nothing
    with pytest.raises(RightRequiredError):
        team.approve(version, BEN)
    assert team.security.audit.actions().count("registry.stand_in_ended") == 1


def test_a_new_one_for_the_same_person_takes_the_place_of_the_old_one(team: Team) -> None:
    with team.acting(FAY):
        name(team, days=3)
        latest = name(team, days=30)
    assert team.service.stand_ins.in_force(PROJECT) == (latest,)


def test_it_holds_for_one_project_only(team: Team) -> None:
    with team.acting(FAY):
        name(team)
    assert team.service.stand_ins.find("another-project", BEN.id) is None


@pytest.mark.parametrize(
    ("who", "days", "reason", "match"),
    [
        (FAY.id, 5, "Away.", "may approve in this project already"),
        ("nobody", 5, "Away.", "has not signed in yet"),
        (BEN.id, LONGEST_DAYS + 1, "Away.", "within the next 90 days"),
        (BEN.id, -1, "Away.", "within the next 90 days"),
        (BEN.id, 5, "  ", "needs a reason"),
    ],
)
def test_what_is_not_possible(team: Team, who: str, days: int, reason: str, match: str) -> None:
    with team.acting(FAY), pytest.raises(GateRefusedError, match=match):
        name(team, who, days, reason)


def test_a_shared_account_cannot_stand_in(team: Team) -> None:
    team.shared.add(BEN.id)
    with team.acting(FAY), pytest.raises(GateRefusedError, match="several people use"):
        name(team)
