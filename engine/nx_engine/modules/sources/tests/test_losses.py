"""The first step from files to approved rows: how many came in, and why some did not (VIS-6)."""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_engine.contracts.projects import RowScope, StepParticipant
from nx_engine.contracts.sources import DocumentFilter, DocumentState
from nx_engine.modules.sources import losses
from nx_engine.modules.sources.models import DocumentRow
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standins import World

SCOPE = RowScope(project_id="project-1", line_id="line-1")


@pytest.fixture
def world() -> World:
    return World()


def fill(world: World, folder: Path) -> str:
    """Three files that become text, and one for each of some reasons."""
    for name in ("a.txt", "b.txt", "c.txt"):
        (folder / name).write_text(f"made up, {name}")
    (folder / "doubt.txt").write_text("confidence 0.4\nmade up")
    (folder / "broken.txt").write_text("broken")
    (folder / "nothing.txt").write_text("")
    (folder / "locked.pdf").write_bytes(samples.pdf(password="made-up"))
    (folder / "more.zip").write_bytes(samples.zip_file({"in.txt": b"in an archive"}))
    source = world.service.create_source(
        "project-1", "Shared", "local_folder", {"folder": str(folder)}
    )
    world.service.start_sync(source.id)
    world.work()
    return source.id


def test_every_file_is_ready_or_has_a_reason(world: World, tmp_path: Path) -> None:
    fill(world, tmp_path)
    part = world.service.of_a_project
    assert isinstance(part, StepParticipant)
    [step] = part.row_steps(SCOPE)
    ready = world.service.list_documents(DocumentFilter(project_id="project-1")).items
    assert (step.start, step.left) == (8, len(ready)) == (8, 4)
    assert {loss.reason: loss.count for loss in step.losses} == {
        "Read with low confidence, waits for a person": 1,
        "Damaged": 1,
        "Empty file": 1,
        "Protected with a password": 1,
    }
    for loss in step.losses:
        [item] = part.lost_items(SCOPE, step.id, loss.id, after=None, limit=10)
        document = world.service.get_document(item.id)
        assert item.name == document.name
        assert [f"{reason}." for reason in item.reasons] == [document.state_reason]
        assert item.screen_path == f"/sources/documents/{item.id}?project=project-1"
        assert part.lost_items(SCOPE, step.id, loss.id, after=item.id, limit=10) == []


def test_what_is_gone_is_not_counted(world: World, tmp_path: Path) -> None:
    source_id = fill(world, tmp_path)
    part = world.service.of_a_project
    (tmp_path / "a.txt").unlink()
    world.service.start_sync(source_id)
    world.work()
    [step] = part.row_steps(SCOPE)
    assert (step.start, step.left) == (7, 3)
    world.service.remove_source(source_id)
    assert part.row_steps(SCOPE) == []
    assert part.row_steps(RowScope(project_id="project-2", line_id="line-2")) == []


def test_a_document_without_its_original_still_counts(world: World, tmp_path: Path) -> None:
    """`curation` goes on with the redacted text that it made before."""
    fill(world, tmp_path)
    part = world.service.of_a_project
    ready = world.service.list_documents(DocumentFilter(project_id="project-1")).items
    world.service.drop_original(ready[0].id, reason="The redacted copy is enough.")
    [step] = part.row_steps(SCOPE)
    assert (step.start, step.left) == (8, 4)
    assert part.lost_items(SCOPE, step.id, DocumentState.EXCLUDED, after=None, limit=10) == []


def test_an_unknown_code_counts_under_its_state(world: World, tmp_path: Path) -> None:
    fill(world, tmp_path)
    part = world.service.of_a_project
    with world.session() as session:
        for row in session.query(DocumentRow).filter(DocumentRow.name.in_(["b.txt", "c.txt"])):
            row.state = DocumentState.EXCLUDED
            row.state_code = "from a later version" if row.name == "b.txt" else None
            row.state_reason = "Not for training."
    [step] = part.row_steps(SCOPE)
    assert step.left == 2
    by_person = part.lost_items(SCOPE, step.id, DocumentState.EXCLUDED, after=None, limit=10)
    assert [(item.name, item.reasons) for item in by_person] == [
        ("b.txt", ["Not for training"]),
        ("c.txt", ["Not for training"]),
    ]


def test_an_archive_that_did_not_open_is_a_lost_file(world: World, tmp_path: Path) -> None:
    (tmp_path / "bad.zip").write_bytes(samples.zip_file({"in.txt": b"made up"})[:-30])
    source = world.service.create_source(
        "project-1", "Shared", "local_folder", {"folder": str(tmp_path)}
    )
    world.service.start_sync(source.id)
    world.work()
    part = world.service.of_a_project
    [step] = part.row_steps(SCOPE)
    assert (step.start, step.left) == (1, 0)
    [item] = part.lost_items(SCOPE, step.id, step.losses[0].id, after=None, limit=10)
    assert item.name == "bad.zip"


def test_each_problem_has_words() -> None:
    # A document is not lost when nobody knows who may see it.
    assert set(ProblemCode) - {ProblemCode.PERMISSIONS} <= losses._BY_CODE.keys()
    assert set(DocumentState) - {DocumentState.READY, DocumentState.DELETED} == set(
        losses._BY_STATE
    )
    assert not any(words.endswith(".") for words in losses._REASONS.values())
