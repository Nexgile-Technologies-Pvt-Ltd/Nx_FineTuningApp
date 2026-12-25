"""The look at a source before its first sync."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from nx_engine.modules.sources import preview
from nx_engine.modules.sources.connectors.base import ReadStream, SourceItem
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.models import PreviewRow
from nx_engine.modules.sources.preview import Scope
from nx_engine.modules.sources.previews import NoPreviewError, PreviewState
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.service import NotAllowedHereError
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standins import World

PDF = "application/pdf"
PNG = "image/png"
ZIP = "application/zip"


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The paths of all files whose content was read."""
    paths = []
    real = LocalFolderConnector.open_item

    @contextmanager
    def noted(self: LocalFolderConnector, item: SourceItem) -> Iterator[ReadStream]:
        paths.append(item.path)
        with real(self, item) as stream:
            yield stream

    monkeypatch.setattr(LocalFolderConnector, "open_item", noted)
    return paths


def fill(folder: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        place = folder / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)


def connect(world: World, folder: Path, rules: Rules | None = None) -> str:
    return world.service.create_source(
        "project-1", "Shared", "local_folder", {"folder": str(folder)}, rules=rules
    ).id


def look(world: World, source_id: str) -> PreviewRow:
    world.service.start_preview(source_id)
    world.work()
    row = world.service.get_preview(source_id)
    assert row is not None
    return row


MIXED = {
    "report.pdf": samples.pdf(["Enough letters to be text."]),
    "scan.pdf": samples.scan(),
    "photo.png": samples.png(),
    "HR/plan.docx": samples.office("docx"),
    "HR/old.doc": samples.ole("WordDocument"),
    "all.zip": samples.zip_file({"in.txt": b"in", "side.txt": b"side"}),
    "empty.txt": b"",
    "Archive/note.txt": b"left out",
}


def test_the_count_is_the_one_of_the_first_sync(world: World, tmp_path: Path) -> None:
    fill(tmp_path, MIXED)
    source_id = connect(world, tmp_path, Rules(exclude=("Archive/",)))
    row = look(world, source_id)
    assert (row.state, row.found) == (PreviewState.FINISHED, 8)
    assert world.service.list_syncs(source_id).items == ()
    scope = world.service.count_scope(source_id)
    assert (scope.files, scope.left_out, scope.left_out_examples) == (7, 1, ["Archive/note.txt"])
    assert scope.size_bytes == sum(len(MIXED[name]) for name in MIXED if name[:7] != "Archive")
    assert (scope.types[PDF].files, scope.types[PNG].files, scope.archives) == (2, 1, 1)
    assert scope.skipped == {"empty": 1}
    assert (scope.sampled, scope.scans) == (2, 2), "one PDF without text, and one picture"

    world.service.start_sync(source_id)
    [sync_id] = world.work()
    counts = world.service.get_sync(sync_id).counts
    assert counts["found"] == scope.files
    assert counts["left_out"] == scope.left_out


def test_only_a_few_pdf_files_are_opened(
    world: World, tmp_path: Path, opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preview, "SAMPLE", 5)
    monkeypatch.setattr(preview, "SAMPLE_BYTES", 100_000)
    pdf = samples.pdf(["Enough letters to be text."])
    fill(tmp_path, {f"{n % 7}/{n}.pdf": pdf for n in range(60)})
    fill(tmp_path, {"large.pdf": pdf + b" " * 200_000, "a.txt": b"a", "b.docx": b"b"})
    source_id = connect(world, tmp_path)
    look(world, source_id)
    first = sorted(opened)
    assert len(first) == 5
    assert len({path.partition("/")[0] for path in first}) > 1, "from more than one folder"
    opened.clear()
    look(world, source_id)
    assert sorted(opened) == first, "the same files each time"
    opened.clear()
    for n in range(7):
        assert world.service.count_scope(source_id, Rules(include=(f"{n}/",))).files > 0
    assert opened == [], "other rules are counted from the list"


def test_the_choice_of_files_follows_the_rules(
    world: World, tmp_path: Path, opened: list[str]
) -> None:
    fill(tmp_path, {"a/1.pdf": samples.scan(), "b/2.pdf": samples.pdf(["Enough letters."])})
    source_id = connect(world, tmp_path, Rules(include=("a/",)))
    look(world, source_id)
    assert opened == ["a/1.pdf"]
    assert world.service.count_scope(source_id).scans == 1
    outside = world.service.count_scope(source_id, Rules(include=("b/",)))
    assert (outside.files, outside.sampled, outside.scans) == (1, 0, None), "nobody has looked"


def test_a_lost_folder_is_a_failed_look_with_a_next_step(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path / "gone")
    row = look(world, source_id)
    assert row.state == PreviewState.FAILED
    assert row.error
    assert row.error_next_step
    with pytest.raises(NoPreviewError):
        world.service.count_scope(source_id)


def test_a_look_can_be_stopped(world: World, tmp_path: Path) -> None:
    fill(tmp_path, {f"{n}.txt": b"x" for n in range(9)})
    source_id = connect(world, tmp_path)
    started = world.service.start_preview(source_id)
    payload = {"source_id": source_id, "preview_id": started.id}
    looks = iter(range(100))
    row = world.service.run_preview(payload, should_stop=lambda: next(looks) >= 3)
    assert row is not None
    assert row.state == PreviewState.CANCELLED


def test_a_look_whose_job_was_ended_does_not_run_for_ever(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path)
    started = world.service.start_preview(source_id)
    assert world.service.start_preview(source_id).id == started.id, "one look at a time"
    assert started.job_id is not None
    world.jobs.cancel(started.job_id)
    row = world.service.get_preview(source_id)
    assert row is not None
    assert row.state == PreviewState.CANCELLED
    assert world.service.start_preview(source_id).id != started.id


def test_only_the_last_list_is_kept(world: World, tmp_path: Path) -> None:
    fill(tmp_path, {"a.txt": b"a"})
    source_id = connect(world, tmp_path)
    look(world, source_id)
    fill(tmp_path, {"b.txt": b"b"})
    look(world, source_id)
    assert world.service.count_scope(source_id).files == 2
    assert len(world.artifacts.uses) == 1
    other = tmp_path / "other"
    other.mkdir()
    world.service.update_source(source_id, settings={"folder": str(other)})
    assert world.service.get_preview(source_id) is None, "it was the list of another folder"
    assert world.artifacts.uses == {}


def test_uploads_have_nothing_to_look_at(world: World) -> None:
    source_id, _ = world.service.start_uploads("project-1")
    with pytest.raises(NotAllowedHereError):
        world.service.start_preview(source_id)


def test_the_estimate_of_scans() -> None:
    scope = Scope()
    assert scope.scans == 0, "an empty source has none"
    listed = [preview.Listed(f"{n}.pdf", 10, None) for n in range(200)]
    listed += [preview.Listed("a.png", None, None)]
    sample = {f"{n}.pdf": n < 5 for n in range(20)}
    scope = preview.measure(listed, sample, Rules())
    assert (scope.sampled, scope.sampled_scans, scope.scans) == (20, 5, 51)
    assert scope.without_size == 1
