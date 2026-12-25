"""The real registry: the shared checks, and what only the real one can show."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace

import pytest

from nx_engine.contracts.projects import LineArchivedError, LineNotFoundError
from nx_engine.contracts.registry import (
    TOPIC_STATUS_CHANGED,
    TOPIC_VERSION_DAMAGED,
    TOPIC_VERSION_REGISTERED,
    FileRole,
    Health,
    InvalidVersionError,
    StatusConflictError,
    VersionFile,
    VersionNotFoundError,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.security import AuditUnavailableError
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, SERVICE_LINE_ID
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_new_version
from nx_engine.modules.registry.ports import new_id

from .contract_suite import DANA, Harness, LoadSuite, VersionsSuite
from .support import World

S = VersionStatus


class TestRegistryService(VersionsSuite, LoadSuite):
    @pytest.fixture
    def harness(self, world: World) -> Harness:
        return world.harness()


# Registering


def test_every_field_survives_the_round_trip(world: World) -> None:
    new = replace(
        sample_new_version(),
        settings={"rank": 16, "learning_rate": 0.0002, "big": 2**60, "none": None, "on": True},
        note="Ä long note. " * 500,
    )
    version = world.register(new)
    assert world.service.get(version.id) == version
    assert version.settings == new.settings
    assert version.note == new.note
    assert version.trained_at == new.trained_at
    assert version.teachers == tuple(new.teachers)


def test_a_line_that_is_not_there_or_is_archived_takes_no_version(world: World) -> None:
    with pytest.raises(LineNotFoundError):
        world.add(line_id="nope")
    with pytest.raises(LineArchivedError):
        world.add(line_id=ARCHIVED_LINE_ID)


def test_the_parent_has_to_be_there(world: World) -> None:
    with pytest.raises(VersionNotFoundError):
        world.register(replace(sample_new_version(), parent_version_id="nope"))
    assert world.service.list_versions(SAMPLE_LINE_ID).items == ()


@pytest.mark.parametrize("revision", ["", "main", " Main ", "latest"])
def test_a_base_model_is_named_by_its_exact_commit(world: World, revision: str) -> None:
    new = sample_new_version()
    with pytest.raises(InvalidVersionError, match="exact commit"):
        world.register(replace(new, base=replace(new.base, revision=revision)))


@pytest.mark.parametrize(
    "name",
    [
        "adapter_model.bin",
        "model.PT",
        "../adapter_model.safetensors",
        "/etc/adapter.safetensors",
        "a\\b.safetensors",
        "C:adapter.safetensors",
        "adapter\n.safetensors",
        "adapter.gguf",
        "",
        ".",
    ],
)
def test_a_file_that_is_not_safe_is_refused(world: World, name: str) -> None:
    file = VersionFile(name=name, digest="a" * 64, size_bytes=1, role=FileRole.ADAPTER)
    with pytest.raises(InvalidVersionError):
        world.register(replace(sample_new_version(), files=(file,)))


def test_two_names_that_differ_only_in_case_are_refused(world: World) -> None:
    # Windows and macOS would write both to the same file.
    files = tuple(
        VersionFile(name=name, digest="a" * 64, size_bytes=1, role=FileRole.WEIGHTS)
        for name in ("Model.safetensors", "model.safetensors")
    )
    with pytest.raises(InvalidVersionError, match="twice"):
        world.register(replace(sample_new_version(), files=files))


def test_only_an_import_may_have_no_dataset(world: World) -> None:
    new = replace(sample_new_version(), datasets=())
    with pytest.raises(InvalidVersionError, match="datasets"):
        world.register(new)
    assert world.register(replace(new, origin=VersionOrigin.IMPORT)).datasets == ()


def test_numbers_are_kept_apart_by_line_and_never_used_twice(world: World) -> None:
    results: list[tuple[str, int]] = []
    barrier = threading.Barrier(8)

    def work(n: int) -> None:
        line = SAMPLE_LINE_ID if n % 2 else SERVICE_LINE_ID
        barrier.wait()
        version = world.add(f"run-{n}", line)
        results.append((version.line_id, version.number))

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == sorted(
        (line, number) for line in (SAMPLE_LINE_ID, SERVICE_LINE_ID) for number in range(1, 5)
    )


# Files


def test_a_version_whose_file_is_missing_is_registered_as_damaged(world: World) -> None:
    new = sample_new_version()
    world.files.lost.add(new.files[0].digest)
    version = world.register(new)
    assert version.health is Health.DAMAGED
    assert version.health_reason == "adapter_model.safetensors is missing."
    assert not world.service.can_serve(version.id).allowed
    assert [topic for topic, _ in world.events] == [
        TOPIC_VERSION_REGISTERED,
        TOPIC_VERSION_DAMAGED,
    ]


def test_a_changed_file_is_found_and_a_restored_one_too(world: World) -> None:
    version = world.add()
    world.files.changed.add(version.files[1].digest)
    damaged = world.service.check_files(version.id)
    assert damaged.health_reason == "adapter_config.json is changed."
    assert world.service.check_files(version.id).revision == damaged.revision
    world.files.changed.clear()
    repaired = world.service.check_files(version.id)
    assert (repaired.health, repaired.health_reason) == (Health.OK, None)
    assert world.security.audit.actions()[-2:] == [
        "registry.version_damaged",
        "registry.version_repaired",
    ]


# States


def test_every_change_of_state_is_in_the_activity_log_and_the_history(world: World) -> None:
    old, new = world.add("run-1"), world.add("run-2")
    world.service.set_status(old.id, S.LIVE, reason="First release.", actor=DANA)
    world.service.set_status(new.id, S.CANARY, reason="Try it.", traffic_percent=10)
    world.service.set_status(new.id, S.LIVE, reason="It is better.", replaces=old.id)
    world.service.set_status(old.id, S.RETIRED, reason="Not needed.")
    changes = [
        (c.version_id, c.before, c.after, c.traffic_after)
        for version in (old, new)
        for c in world.service.history(version.id)
    ]
    assert changes == [
        (old.id, S.CANDIDATE, S.LIVE, 100),
        (old.id, S.LIVE, S.LIVE, 90),
        (old.id, S.LIVE, S.ROLLBACK_TARGET, 0),
        (old.id, S.ROLLBACK_TARGET, S.RETIRED, 0),
        (new.id, S.CANDIDATE, S.CANARY, 10),
        (new.id, S.CANARY, S.LIVE, 100),
    ]
    logged = [e for e in world.security.audit.entries if e.action == "registry.status_changed"]
    assert sorted(
        (e.object_id, e.details["before"], e.details["after"], e.details["traffic_after"])
        for e in logged
    ) == sorted((v, b.value, a.value, t) for v, b, a, t in changes)
    assert logged[0].actor == DANA
    assert logged[0].details["reason"] == "First release."
    assert sum(topic == TOPIC_STATUS_CHANGED for topic, _ in world.events) == len(changes)


def test_when_the_activity_log_cannot_be_written_nothing_changes(world: World) -> None:
    version = world.add()
    events = len(world.events)
    world.security.audit.available = False
    with pytest.raises(AuditUnavailableError):
        world.service.set_status(version.id, S.LIVE, reason="A reason.")
    with pytest.raises(AuditUnavailableError):
        world.add("run-2")
    assert world.service.get(version.id) == version
    assert world.service.history(version.id) == ()
    assert len(world.service.list_versions(SAMPLE_LINE_ID).items) == 1
    assert len(world.events) == events


def test_a_long_reason_is_kept_whole_in_the_history(world: World) -> None:
    version = world.add()
    reason = "First line.\n" + "word " * 200
    world.service.set_status(version.id, S.LIVE, reason=reason)
    assert world.service.history(version.id)[0].reason == reason.strip()
    logged = world.security.audit.entries[-1].details["reason"]
    assert isinstance(logged, str) and len(logged) == 300 and "\n" not in logged


def test_two_swaps_at_once_leave_one_live_version_and_a_clear_answer(world: World) -> None:
    old = world.add("run-0")
    world.service.set_status(old.id, S.LIVE, reason="A reason.")
    new = [world.add(f"run-{n}") for n in range(1, 7)]
    answers: list[str] = []
    barrier = threading.Barrier(len(new))

    def swap(version_id: str) -> None:
        barrier.wait()
        try:
            world.service.set_status(version_id, S.LIVE, reason="A reason.", replaces=old.id)
            answers.append("live")
        except StatusConflictError as error:
            answers.append(error.next_step)

    threads = [threading.Thread(target=swap, args=(v.id,)) for v in new]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers.count("live") == 1
    assert len(answers) == 6
    assert all(a == "live" or a.startswith("Look at v") for a in answers)
    states = [v.status for v in world.service.list_versions(SAMPLE_LINE_ID).items]
    assert states.count(S.LIVE) == 1
    assert states.count(S.ROLLBACK_TARGET) == 1


def test_the_database_itself_refuses_a_second_live_version(world: World) -> None:
    first, second = world.add("run-1"), world.add("run-2")
    world.service.set_status(first.id, S.LIVE, reason="A reason.")
    with world.engine.connect() as connection:
        raw = connection.connection.driver_connection
        assert isinstance(raw, sqlite3.Connection)
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("UPDATE registry_versions SET status = 'live' WHERE id = ?", (second.id,))


def test_two_lines_have_a_live_version_each(world: World) -> None:
    first, second = world.add("run-1"), world.add("run-2", SERVICE_LINE_ID)
    for version in (first, second):
        world.service.set_status(version.id, S.LIVE, reason="A reason.")
    assert world.service.live(SAMPLE_LINE_ID) == world.service.get(first.id)
    assert world.service.live(SERVICE_LINE_ID) == world.service.get(second.id)


def test_ids_are_in_the_order_of_time() -> None:
    from uuid import UUID

    ids = [new_id() for _ in range(3)]
    assert all(UUID(i).version == 7 and UUID(i).variant == "specified in RFC 4122" for i in ids)
    assert [i[:13] for i in ids] == sorted(i[:13] for i in ids)
    assert len(set(ids)) == 3
