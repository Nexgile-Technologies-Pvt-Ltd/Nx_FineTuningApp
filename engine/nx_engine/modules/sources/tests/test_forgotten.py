"""A document that loses its name as well, because the name can name a person."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from nx_engine.contracts.sources import Document, DocumentFilter, DocumentState
from nx_engine.modules.sources.connectors.base import SourceItem
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.models import Base, SyncEntryRow
from nx_engine.modules.sources.review import DecisionKind
from nx_engine.modules.sources.tests.standins import World

NAME = "Anna Example"
LETTER = f"Letter of {NAME}.txt"
WORDS = "A made-up letter about a roof."


@pytest.fixture
def world() -> World:
    return World()


class Place:
    """A folder that is connected, with one letter in it that has to go."""

    def __init__(self, world: World, folder: Path) -> None:
        self.world = world
        self.folder = folder
        (folder / LETTER).write_text(WORDS)
        (folder / "tariff.txt").write_text("Made-up prices.")
        self.source_id = world.service.create_source(
            "project-1", "Shared", "local_folder", {"folder": str(folder)}
        ).id
        self.sync()
        self.letter = self.documents()[LETTER]

    def sync(self) -> dict[str, object]:
        self.world.service.start_sync(self.source_id)
        self.world.work()
        [report] = self.world.service.list_syncs(self.source_id, limit=1).items
        assert report.state == "finished", report.error
        return report.counts

    def documents(self) -> dict[str, Document]:
        wanted = DocumentFilter(project_id="project-1", states=())
        return {doc.path: doc for doc in self.world.service.list_documents(wanted).items}

    def forget(self) -> None:
        self.world.service.drop_original(
            self.letter.id, reason="A person asked for it.", forget_name=True
        )


@pytest.fixture
def place(world: World, tmp_path: Path) -> Place:
    return Place(world, tmp_path)


def traces_of(world: World, *words: str) -> list[str]:
    """Where a word still is: in the tables, in the files or in the activity log."""
    found = []
    with world.ports.read_session() as session:
        for table in Base.metadata.sorted_tables:
            for row in session.execute(select(table)):
                text = " ".join(str(value) for value in row).casefold()
                found += [f"{table.name}: {text}" for word in words if word.casefold() in text]
    for data in world.artifacts.files.values():
        found += [f"file: {data!r}" for word in words if word.encode() in data]
    for entry in world.security.audit.entries:
        found += [f"log: {entry}" for word in words if word in str(entry)]
    for event in world.events.published:
        found += [f"event: {event}" for word in words if word in str(event)]
    return found


def test_the_name_goes_from_every_table(place: Place) -> None:
    world, folder = place.world, place.folder
    (folder / LETTER).rename(folder / f"Old letter of {NAME}.txt")
    place.sync()
    (folder / f"Old letter of {NAME}.txt").write_text("Another made-up letter.")
    place.sync()
    world.service.review.exclude(place.letter.id, f"{NAME} wrote this at home.")
    world.service.start_preview(place.source_id)
    world.work()
    tables = {where.partition(":")[0] for where in traces_of(world, NAME)}
    assert tables >= {
        "sources_document",
        "sources_version",
        "sources_sync_entry",
        "sources_decision",
    }, "the search finds it"

    place.forget()
    left = traces_of(world, NAME)
    # What a person wrote as their reason was logged, and the log cannot be changed.
    assert [where for where in left if not where.startswith(("log", "event"))] == []
    after = world.service.get_document(place.letter.id)
    assert (after.name, after.path, after.folder) == ("Removed document", "Removed document", "")
    assert (after.state, after.original_dropped) == (DocumentState.EXCLUDED, True)
    assert after.state_reason == "A person asked for it."
    assert place.documents()["tariff.txt"].state is DocumentState.READY
    history = world.service.review.history(place.letter.id)
    assert DecisionKind.EXCLUDE in [decision.kind for decision in history], "what was done stays"


def _changes(folder: Path) -> None:
    (folder / LETTER).write_text("The same place, and another made-up letter.")


def _is_renamed(folder: Path) -> None:
    (folder / LETTER).rename(folder / f"{NAME}, last letter.txt")


def _is_renamed_and_changes_later(folder: Path) -> Iterator[None]:
    _is_renamed(folder)
    yield
    (folder / f"{NAME}, last letter.txt").write_text("Changed after it got another name.")


def _is_copied(folder: Path) -> None:
    (folder / f"Copy for {NAME}.txt").write_text(WORDS)


def _is_away_for_a_while(folder: Path) -> Iterator[None]:
    (folder / LETTER).unlink()
    yield
    (folder / LETTER).write_text(WORDS)


@pytest.mark.parametrize(
    "happens",
    [
        lambda _: None,
        _changes,
        _is_renamed,
        _is_renamed_and_changes_later,
        _is_copied,
        _is_away_for_a_while,
    ],
)
def test_no_sync_takes_it_in_again(
    place: Place, happens: Callable[[Path], Iterator[None] | None]
) -> None:
    place.forget()
    before = place.documents()
    steps = happens(place.folder) or iter([None])
    for _ in steps:
        place.sync()
    counts = place.sync()
    assert counts["put_aside"] == len(list(place.folder.iterdir())) - 1
    assert counts.get("added", 0) == 0
    assert traces_of(place.world, NAME) == []
    assert place.documents().keys() == before.keys()


def test_another_file_comes_in_as_before(place: Place) -> None:
    place.forget()
    (place.folder / "Reply.txt").write_text("Another made-up letter.")
    place.sync()
    assert place.documents()["Reply.txt"].state is DocumentState.READY


def test_a_new_connection_to_the_same_place_leaves_the_content_out(place: Place) -> None:
    place.forget()
    place.world.service.remove_source(place.source_id)
    again = place.world.service.create_source(
        "project-1", "Again", "local_folder", {"folder": str(place.folder)}
    )
    place.source_id = again.id
    assert place.sync()["added"] == 1, "only the other file"
    assert traces_of(place.world, NAME) == []


def test_the_list_of_a_preview_does_not_name_it(place: Place) -> None:
    place.forget()
    preview = place.world.service.start_preview(place.source_id)
    place.world.work()
    now = place.world.service.get_preview(place.source_id)
    assert now is not None and (now.id, now.state, now.found) == (preview.id, "finished", 1)
    scope = place.world.service.count_scope(place.source_id)
    assert scope.files == 1


def test_an_upload_says_why_it_does_not_come_in(world: World) -> None:
    def upload(path: str, words: str) -> str:
        source_id, batch_id = world.service.start_uploads("project-1")
        world.service.upload(source_id, batch_id, path, io.BytesIO(words.encode()))
        world.service.finish_uploads(source_id, batch_id)
        world.work()
        return source_id

    source_id = upload(LETTER, WORDS)
    wanted = DocumentFilter(project_id="project-1", states=())
    [letter] = world.service.list_documents(wanted).items
    world.service.drop_original(letter.id, reason="A person asked for it.", forget_name=True)
    for path, words in ((LETTER, "Changed."), ("New name.txt", WORDS), ("New name.txt", "Other.")):
        upload(path, words)
        [report] = world.service.list_syncs(source_id, limit=1).items
        [entry] = world.service.list_sync_entries(report.id).items
        assert (entry.kind, entry.path) == ("skipped", "Removed document")
        assert entry.message is not None and "does not take it in again" in entry.message
        assert entry.next_step is not None and "another name" in entry.next_step
        assert traces_of(world, NAME, "New name") == []
    assert world.artifacts.files == {}, "what was left out does not stay in the store"
    upload("Reply.txt", "Another made-up letter.")
    assert len(world.service.list_documents(wanted).items) == 2


def _zip(folder: Path, *files: tuple[str, str]) -> None:
    with zipfile.ZipFile(folder / "letters.zip", "w") as archive:
        for path, words in files:
            archive.writestr(path, words)


def test_a_file_in_an_archive(world: World, tmp_path: Path) -> None:
    reply = ("Reply.txt", "Another made-up letter.")
    _zip(tmp_path, (f"in/{LETTER}", WORDS), reply)
    place = Place(world, tmp_path)
    place.forget()
    place.letter = place.documents()[f"letters.zip/in/{LETTER}"]
    place.forget()
    assert traces_of(world, NAME) == []
    for name, files in (
        ("letters.zip", [(f"in/{LETTER}", "Changed.")]),
        ("letters.zip", [(f"in/{NAME}.txt", WORDS)]),
        ("letters.zip", [(f"in/{NAME}.txt", "Changed after it got another name.")]),
        ("moved.zip", None),
        ("moved.zip", [(f"in/{NAME}.txt", "Changed after the archive got another name.")]),
    ):
        if files is None:
            (tmp_path / "letters.zip").rename(tmp_path / name)
        else:
            _zip(tmp_path, *files, reply)
            (tmp_path / "letters.zip").rename(tmp_path / name)
        place.sync()
        assert traces_of(world, NAME) == [], (name, files)
        ready = {doc.path for doc in place.documents().values() if doc.state == "ready"}
        assert ready == {"tariff.txt", f"{name}/Reply.txt"}


@pytest.mark.parametrize("happens", [_changes, _is_renamed])
def test_a_name_that_goes_while_a_sync_runs(
    place: Place, monkeypatch: pytest.MonkeyPatch, happens: Callable[[Path], None]
) -> None:
    real = LocalFolderConnector.list_items

    def slow(self: LocalFolderConnector) -> Iterator[SourceItem]:
        for item in real(self):
            place.forget()
            yield item

    happens(place.folder)
    with monkeypatch.context() as patch:
        patch.setattr(LocalFolderConnector, "list_items", slow)
        place.sync()
    assert traces_of(place.world, NAME) == []
    place.sync()
    assert traces_of(place.world, NAME) == []


def test_a_name_can_go_after_the_original(place: Place) -> None:
    drop = place.world.service.drop_original
    drop(place.letter.id, reason="The redacted copy is enough.")
    assert place.documents()[LETTER].original_dropped
    place.forget()
    place.forget()
    assert traces_of(place.world, NAME) == []
    place.sync()
    assert traces_of(place.world, NAME) == []


def test_the_names_of_missing_files_go_from_the_question(world: World, tmp_path: Path) -> None:
    for number in range(30):
        (tmp_path / f"{number:02} {NAME}.txt").write_text(f"Letter {number}")
    place = Place(world, tmp_path)
    for file in tmp_path.iterdir():
        file.unlink()
    world.service.start_sync(place.source_id)
    world.work()
    source = world.service.get_source(place.source_id)
    assert source.question is not None and len(source.question["examples"]) > 1
    one = source.question["examples"][0]
    place.letter = replace(place.letter, id=place.documents()[one].id)
    place.forget()
    left = world.service.get_source(place.source_id).question
    assert left is not None and one not in left["examples"] and left["gone"] == 32
    with world.ports.read_session() as session:
        assert one not in session.scalars(select(SyncEntryRow.path)).all()
