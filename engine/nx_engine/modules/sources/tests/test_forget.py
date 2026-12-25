"""Content that is deleted for good, and the decision before a source brings anything in."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from nx_engine.contracts.projects import LineAction, ProjectParticipant
from nx_engine.contracts.registry import GateKind, GateOpenError
from nx_engine.contracts.security import SecretNotFoundError
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentState,
    TextNotAvailableError,
)
from nx_engine.fakes.registry import FakeGates
from nx_engine.modules.sources.connect import KINDS, secret_name
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.models import Base
from nx_engine.modules.sources.ports import USE_READING
from nx_engine.modules.sources.reading import Reading
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.schedule import Every, Schedule
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standins import LineParser, World

EVERYTHING = DocumentFilter(states=())


@pytest.fixture
def world() -> World:
    return World()


def connect(world: World, folder: Path, project: str = "project-1") -> str:
    return world.service.create_source(
        project, "Shared", "local_folder", {"folder": str(folder)}
    ).id


def sync(world: World, source_id: str) -> None:
    world.service.start_sync(source_id)
    world.work()


def documents(world: World, project: str = "project-1") -> dict[str, Document]:
    wanted = replace(EVERYTHING, project_id=project)
    return {doc.path: doc for doc in world.service.list_documents(wanted).items}


# One document


def test_a_dropped_original_leaves_no_file(world: World, tmp_path: Path) -> None:
    place = tmp_path / "claim.txt"
    place.write_text("the name of a made-up person")
    (tmp_path / "other.pdf").write_bytes(samples.pdf())
    source_id = connect(world, tmp_path)
    sync(world, source_id)
    place.write_text("the name and the address")
    sync(world, source_id)
    document = documents(world)["claim.txt"]
    world.service.drop_original(document.id, reason="The redacted copy is enough.")
    assert not any(b"the name" in data for data in world.artifacts.files.values())
    assert world.artifacts.unused() == set()
    assert world.events.kinds()[-1] == "excluded"
    log = world.security.audit.entries[-1]
    assert (log.action, log.details["version_count"]) == ("sources.original_dropped", 2)
    assert world.service.get_page_image(document.id, 1) is None
    assert documents(world)["other.pdf"].state is DocumentState.READY

    sync(world, source_id)
    place.write_text("the name again, in a changed file")
    sync(world, source_id)
    place.unlink()
    sync(world, source_id)
    after = documents(world)["claim.txt"]
    assert (after.state, after.version) == (DocumentState.EXCLUDED, 2)
    assert not any(b"the name" in data for data in world.artifacts.files.values())
    world.service.drop_original(document.id, reason="Twice does no harm.")


def test_the_same_content_elsewhere_stays_until_it_is_dropped_too(
    world: World, tmp_path: Path
) -> None:
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("the same")
    sync(world, connect(world, tmp_path))
    first, second = documents(world).values()
    world.service.drop_original(first.id, reason="Enough.")
    assert world.service.get_text(second.id).text == "the same"
    world.service.drop_original(second.id, reason="Enough.")
    assert world.artifacts.files == {}


def test_a_document_that_is_dropped_while_it_is_read(world: World, tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("the name of a made-up person")
    source_id = connect(world, tmp_path)
    world.service.start_sync(source_id)
    _, payload = world.jobs.waiting.pop()
    world.service.run_sync(payload)
    [document] = documents(world).values()

    class Slow(LineParser):
        def parse(self, *arguments: object, **more: object) -> Reading:
            reading = super().parse(*arguments, **more)  # type: ignore[arg-type]
            world.service.drop_original(document.id, reason="Just now.")
            return reading

    Extractor(world.ports, Slow()).run("project-1")
    assert world.service.get_document(document.id).state is DocumentState.EXCLUDED
    with pytest.raises(TextNotAvailableError):
        world.service.get_text(document.id, allow_unchecked=True)
    assert world.artifacts.uses == {}, "what was read just now is cleaned up by the store"


# A project


def test_deleting_a_project_deletes_all_of_it_and_nothing_else(
    world: World, tmp_path: Path
) -> None:
    mine, other = tmp_path / "mine", tmp_path / "other"
    for folder in (mine, other):
        folder.mkdir()
        (folder / "same.txt").write_text("in both projects")
    (mine / "own.txt").write_text("only here")
    (mine / "scan.pdf").write_bytes(samples.scan())
    source_id = connect(world, mine)
    world.service.start_preview(source_id)
    world.work()
    sync(world, source_id)
    sync(world, connect(world, other, "project-2"))
    batch_source, batch_id = world.service.start_uploads("project-1")
    world.service.upload(batch_source, batch_id, "up.txt", io.BytesIO(b"uploaded"))
    world.service.finish_uploads(batch_source, batch_id)
    world.work()
    world.security.secrets.put(secret_name(source_id, "none"), "x")

    def readings() -> set[str]:
        return {name.split("/")[0] for kind, name in world.artifacts.uses if kind == USE_READING}

    assert readings() == {"project-1", "project-2"}, "each keeps the text that both share"
    part = world.service.of_a_project
    assert isinstance(part, ProjectParticipant)
    assert {h.kind: h.count for h in part.project_holdings("project-1")} == {
        "connected sources": 2,
        "documents": 4,
        "stored versions of documents": 4,
    }
    assert part.project_blockers("project-1", LineAction.DELETE) == []
    part.delete_project("project-1")
    part.delete_project("project-1")

    assert part.project_holdings("project-1") == []
    assert readings() == {"project-2"}
    assert (mine / "own.txt").read_text() == "only here", "the files at the source stay"
    assert world.service.get_text(documents(world, "project-2")["same.txt"].id).text
    assert world.artifacts.unused() == set()
    assert not any(b"only here" in data for data in world.artifacts.files.values())
    with world.session() as session:
        for table in Base.metadata.sorted_tables:
            for name in ("project_id", "source_id"):
                if name in table.columns:
                    left = session.execute(select(table.columns[name])).scalars().all()
                    assert not {"project-1", source_id, batch_source} & set(left), table.name


def test_the_secrets_of_a_source_go_with_its_project(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_key = replace(KINDS["local_folder"], secrets=("key",))
    monkeypatch.setitem(KINDS, "local_folder", with_key)
    source_id = connect(world, tmp_path)
    world.security.secrets.put(secret_name(source_id, "key"), "made up")
    world.service.of_a_project.delete_project("project-1")
    with pytest.raises(SecretNotFoundError):
        world.security.secrets.get(secret_name(source_id, "key"))


def test_a_project_waits_for_the_end_of_a_sync(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path)
    world.service.start_sync(source_id)
    [blocker] = world.service.of_a_project.project_blockers("project-1", LineAction.DELETE)
    assert "“Shared”" in blocker.reason
    assert blocker.job_id
    world.work()
    assert world.service.of_a_project.project_blockers("project-1", LineAction.ARCHIVE) == []


def test_an_archived_project_is_not_synced_any_more(world: World, tmp_path: Path) -> None:
    project = next(iter(world.projects.projects.values()))
    source_id = connect(world, tmp_path, project.id)
    world.service.update_source(source_id, schedule=Schedule(Every.HOUR))
    sync(world, source_id)
    world.projects.projects[project.id] = replace(project, archived_at=world.clock())
    world.clock.time += timedelta(hours=2)
    assert world.service.start_due_syncs() == []


# The decision before the first sync


def test_a_new_source_waits_for_a_decision(world: World, tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    world.gates = FakeGates(on=True, clock=world.clock)
    source_id = connect(world, tmp_path)
    world.service.start_preview(source_id)
    world.work()
    with pytest.raises(GateOpenError):
        world.service.start_sync(source_id)
    assert world.jobs.waiting == []
    [gate] = world.gates.list_gates().items
    assert gate.request.kind is GateKind.SOURCE
    assert gate.request.changes[0].after == "1 file, 1 bytes"
    assert str(tmp_path) in {line.value for line in gate.request.evidence}
    world.gates.approve_all()
    sync(world, source_id)
    sync(world, source_id)
    assert len(world.gates.list_gates().items) == 1, "a normal sync needs no new decision"

    world.service.update_source(source_id, schedule=Schedule(Every.HOUR))
    world.service.update_source(source_id, rules=Rules(exclude=("*.tmp",)))
    world.clock.time += timedelta(hours=2)
    assert world.service.start_due_syncs() == [], "other rules make it another source"
    assert len(world.gates.list_gates().items) == 2
    world.gates.approve_all()
    world.clock.time += timedelta(hours=2)
    assert len(world.service.start_due_syncs()) == 1


def test_a_job_that_starts_again_asks_again(world: World, tmp_path: Path) -> None:
    """Between its first start and this one, the source can have another folder."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "secret.txt").write_text("b")
    world.gates = FakeGates(on=True, clock=world.clock)
    source_id = connect(world, tmp_path / "a")
    with pytest.raises(GateOpenError):
        world.service.start_sync(source_id)
    world.gates.approve_all()
    world.service.start_sync(source_id)
    world.service.update_source(source_id, settings={"folder": str(tmp_path / "b")})
    with pytest.raises(GateOpenError):
        world.work()
    assert documents(world) == {}


def test_an_upload_needs_no_decision(world: World) -> None:
    world.gates = FakeGates(on=True, clock=world.clock)
    source_id, batch_id = world.service.start_uploads("project-1")
    world.service.upload(source_id, batch_id, "a.txt", io.BytesIO(b"a"))
    world.service.finish_uploads(source_id, batch_id)
    world.work()
    assert documents(world)["a.txt"].state is DocumentState.READY
