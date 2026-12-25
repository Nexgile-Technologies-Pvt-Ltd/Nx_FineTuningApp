"""A build is a version with fewer bits, made from another version (SRV-8, asked on #17)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import (
    Direction,
    KeyNotTrustedError,
    NodeKind,
    RunAlreadyRegisteredError,
    SignatureMissingError,
    SignedBy,
)
from nx_engine.contracts.security import OwnWorkError
from nx_engine.fakes.registry import sample_build

from .gate_suite import ANA, LENA, OMAR
from .support import World
from .team import BEN, FAY, Team
from .test_packs import content, the_pack
from .test_signing import exported, importer, load, request


@pytest.fixture
def other_world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "other.db")
    yield world
    world.database.close()


def test_who_trained_the_original_cannot_approve_a_build(tmp_path: Path) -> None:
    team = Team(tmp_path / "nx.db")
    original = team.built()
    with team.acting(BEN):
        first = team.service.register(sample_build(original, 8))
    with team.acting(LENA):
        build = team.service.register(sample_build(first))
    team.evaluation.set_gate(build.id, GateStatus.PASSED)
    for who, did in ((ANA, "trained it"), (OMAR, "changed its dataset"), (LENA, "made this build")):
        with pytest.raises(OwnWorkError, match=f"{who.name} {did}"):
            team.approve(build, who)
    with pytest.raises(OwnWorkError, match=f"{BEN.name} made this build"):
        team.approve(build, BEN)
    assert team.approve(build, FAY) is not None


def test_the_trace_leads_from_a_build_to_its_original(world: World) -> None:
    original = world.add()
    build = world.service.register(sample_build(original))
    trace = world.service.trace(build.id, Direction.BACKWARD)
    [run] = [it for it in trace.nodes if it.kind is NodeKind.RUN and it.id == build.run_id]
    assert run.label.startswith("Build of ") and run.label.endswith(f"v{original.number}")
    assert run.screen_path == f"/registry/versions/{original.id}"
    assert original.run_id in {it.id for it in trace.nodes}
    dataset_id = original.datasets[0].dataset_version_id
    forward = world.service.trace(dataset_id, Direction.FORWARD, only=(NodeKind.VERSION,))
    assert {it.id for it in forward.nodes} == {original.id, build.id}


def test_the_same_build_with_another_result_is_another_one(world: World) -> None:
    original = world.add()
    build = sample_build(original)
    world.service.register(build)
    build.settings["build_bits"] = 8  # type: ignore[index]
    with pytest.raises(RunAlreadyRegisteredError):
        world.service.register(build)


def test_a_build_is_signed_like_its_original(world: World) -> None:
    build = world.service.register(sample_build(world.add()))
    assert load(world, build) is SignedBy.THIS_WORKSPACE


def test_a_build_of_an_import_waits_until_the_import_is_accepted(
    world: World, tmp_path: Path
) -> None:
    original = importer(world).run(request(tmp_path))
    build = world.service.register(sample_build(original))
    with pytest.raises(SignatureMissingError):
        load(world, build)
    with pytest.raises(SignatureMissingError, match="came from outside"):
        world.service.signer.sign_own(build.id, reason="It is mine.")
    world.service.signer.accept_import(original.id, reason="I know the author.")
    world.service.signer.sign_own(build.id, reason="Its original is fine.")
    assert load(world, build) is SignedBy.NOT_SIGNED_BY_YOU
    world.allow(build.id)
    found, _ = content(world, the_pack(world, build))
    risks = found["risks"]
    assert isinstance(risks, list)
    assert "Made outside this workspace" in {it["title"] for it in risks}


def test_a_build_loses_its_trust_with_the_key_of_its_original(
    world: World, other_world: World, tmp_path: Path
) -> None:
    signed = exported(other_world, tmp_path)
    original = importer(world).run(request(tmp_path, signed))
    [key] = [it for it in world.service.signer.list_keys() if not it.is_own]
    world.service.signer.decide_key(key.id, trust=True, label="Sample team", reason="Compared.")
    build = world.service.register(sample_build(original))
    assert load(world, build) is SignedBy.TRUSTED_KEY
    world.service.signer.decide_key(key.id, trust=False, reason="It was stolen.")
    with pytest.raises(KeyNotTrustedError, match="not trusted any more"):
        load(world, build)
