"""A time limit ends the files of a version, and its record stays (ADM-10)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from nx_engine.contracts.registry import (
    TOPIC_FILES_DELETED,
    Health,
    LoadPurpose,
    Version,
    VersionDamagedError,
    VersionStatus,
)
from nx_engine.contracts.security import DataKind, StillInUseError, StoredItem, UnderHoldError
from nx_engine.modules.registry.keeper import REASON, WeightsKeeper
from nx_engine.modules.registry.ports import line_names

from .support import World

KIND = DataKind.WEIGHTS


@pytest.fixture
def keeper(world: World) -> WeightsKeeper:
    names = line_names(world.projects)
    return WeightsKeeper(world.service, world.database.read_session, world.files, names)


def due(keeper: WeightsKeeper, version: Version, *, days: int = 1) -> list[StoredItem]:
    moment = version.registered_at + timedelta(days=days)
    return list(keeper.older_than(KIND, moment, project_id=version.project_id))


def test_the_files_go_and_the_record_stays(world: World, keeper: WeightsKeeper) -> None:
    version = world.add("run-1")
    (item,) = due(keeper, version)
    assert (item.id, item.since) == (version.id, version.registered_at)
    assert item.name.endswith(", v1")
    assert item.digest in {file.digest for file in version.files}
    assert keeper.left_of(item), "before the deletion it finds them"
    keeper.delete(item)
    assert keeper.left_of(item) == []
    assert all(not world.files.exists(file.digest) for file in version.files)
    kept = world.service.get(version.id)
    assert (kept.health, kept.health_reason) == (Health.DELETED, REASON)
    assert (kept.files, kept.datasets, kept.run_id) == (version.files, version.datasets, "run-1")
    assert due(keeper, version) == [], "it is not asked for twice"
    keeper.delete(item)
    topic, data = world.events[-1]
    assert topic == TOPIC_FILES_DELETED
    assert data["digests"] == [file.digest for file in version.files]
    assert (data["version_id"], data["run_id"]) == (version.id, version.run_id)
    (entry,) = [it for it in world.security.audit.entries if it.action == "registry.files_deleted"]
    assert (entry.object_id, entry.details["files"]) == (version.id, len(version.files))


def test_the_time_begins_when_it_stopped_answering(world: World, keeper: WeightsKeeper) -> None:
    first, second = world.add("run-1"), world.add("run-2")
    world.service.set_status(first.id, VersionStatus.LIVE, reason="Good.")
    assert [item.id for item in due(keeper, second)] == [second.id], "a live one has no such day"
    world.service.set_status(second.id, VersionStatus.LIVE, replaces=first.id, reason="Better.")
    assert due(keeper, second) == [], "nor has the one to go back to"
    world.service.set_status(first.id, VersionStatus.RETIRED, reason="Old.")
    (item,) = due(keeper, second)
    assert (item.id, item.since) == (first.id, world.service.get(first.id).status_changed_at)


def test_it_reads_in_pages_while_they_go(
    world: World, keeper: WeightsKeeper, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.modules.registry.keeper._AT_ONCE", 2)
    versions = [world.add(f"run-{number}") for number in range(5)]
    seen = []
    moment = versions[-1].registered_at + timedelta(days=1)
    for item in keeper.older_than(KIND, moment, project_id=versions[0].project_id):
        keeper.delete(item)
        seen.append(item.id)
    assert seen == sorted(version.id for version in versions)
    assert list(keeper.older_than(KIND, moment, project_id=None)) == []
    assert list(keeper.older_than(KIND, moment, project_id="another project")) == []


def test_a_version_that_went_live_in_between_stays(world: World, keeper: WeightsKeeper) -> None:
    version = world.add("run-1")
    (item,) = due(keeper, version)
    world.service.set_status(version.id, VersionStatus.LIVE, reason="Good.")
    with pytest.raises(StillInUseError, match=r"^v1 of “.*” answers real users\.$"):
        keeper.delete(item)
    assert world.service.get(version.id).health is Health.OK
    keeper.delete(item, although_in_use=True)
    assert keeper.left_of(item) == []
    assert not world.service.can_serve(version.id).allowed


def test_a_file_that_somebody_else_needs_stays_and_is_named(
    world: World, keeper: WeightsKeeper
) -> None:
    version = world.add("run-1")
    shared = version.files[0]
    world.files.use(shared.digest, "training.run", "run-1", label="Sample run")
    (item,) = due(keeper, version)
    keeper.delete(item)
    assert keeper.left_of(item) == [f"The file {shared.name}, because “Sample run” needs it too."]
    base = version.base.digest
    with pytest.raises(VersionDamagedError):
        world.service.check_load(version.id, LoadPurpose.CHAT, base_digest=base)


def test_a_legal_hold_keeps_the_files(world: World, keeper: WeightsKeeper) -> None:
    version = world.add("run-1")
    (item,) = due(keeper, version)
    world.security.retention.holds[version.project_id] = version.project_id
    with pytest.raises(UnderHoldError):
        keeper.delete(item, although_in_use=True)
    kept = world.service.get(version.id)
    assert (kept.health, kept.held) == (Health.OK, None)
    assert all(world.files.exists(file.digest) for file in version.files)


def test_a_deletion_that_stopped_in_the_middle_goes_on(
    world: World, keeper: WeightsKeeper, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = world.add("run-1")
    (item,) = due(keeper, version)

    def refuse(digest: str, *, project_id: str | None = None) -> None:
        raise PermissionError("Another program reads the file.")

    with monkeypatch.context() as broken:
        broken.setattr(world.files, "delete", refuse)
        with pytest.raises(PermissionError):
            keeper.delete(item)
    left = keeper.left_of(item)
    assert len(left) == len(version.files)
    assert all("within a few days" in line for line in left)
    keeper.delete(item)
    assert keeper.left_of(item) == []


def test_a_version_that_is_gone_is_no_error(keeper: WeightsKeeper, world: World) -> None:
    version = world.add("run-1")
    (item,) = due(keeper, version)
    lost = StoredItem(
        kind=KIND, id="gone", name="gone", project_id=item.project_id, since=item.since
    )
    keeper.delete(lost)
    assert keeper.left_of(lost) == ()
