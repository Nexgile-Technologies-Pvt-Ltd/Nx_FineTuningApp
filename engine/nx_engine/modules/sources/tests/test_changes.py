"""A source that changes between two syncs, in every way that a real one does."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.sources import Document, DocumentFilter, DocumentState
from nx_engine.modules.sources.connectors.base import RemovedItem, Scan, SourceItem
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.models import DocumentRow, SourceRow, SyncRow
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.service import KnownFiles, KnownFilesError
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standins import World

EVERYTHING = DocumentFilter(states=())


class Source:
    """A folder that is synced through the service, with its documents read."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.world = World()
        self.service = self.world.service
        self.id = self.service.create_source(
            "project-1", "Shared", "local_folder", {"folder": str(folder)}
        ).id

    def write(self, name: str, text: str | bytes) -> Path:
        place = self.folder / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(text.encode() if isinstance(text, str) else text)
        return place

    def sync(self, *, accept_gone: int = 0) -> SyncRow:
        self.service.start_sync(self.id, accept_gone=accept_gone)
        [sync_id] = self.world.work()
        return self.service.get_sync(sync_id)

    def documents(self) -> dict[str, Document]:
        return {doc.path: doc for doc in self.service.list_documents(EVERYTHING).items}

    def states(self) -> dict[str, str]:
        return {path: doc.state.value for path, doc in self.documents().items()}

    def row(self) -> SourceRow:
        return self.service.get_source(self.id)

    def set_rules(self, known_files: KnownFiles | None = None, **rules: Any) -> None:
        self.service.update_source(self.id, rules=Rules(**rules), known_files=known_files)

    def forbid_reading(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(*_: object) -> None:
            raise AssertionError("no content may be read")

        monkeypatch.setattr(LocalFolderConnector, "open_item", refuse)


@pytest.fixture
def source(tmp_path: Path) -> Source:
    return Source(tmp_path)


# Versions


def test_a_file_that_changes_back_gets_its_earlier_version_back(source: Source) -> None:
    source.write("a.txt", "first")
    source.sync()
    source.write("a.txt", "second!")
    source.sync()
    assert source.documents()["a.txt"].version == 2
    source.write("a.txt", "first")
    sync = source.sync()
    document = source.documents()["a.txt"]
    assert (document.version, document.state) == (1, DocumentState.READY)
    assert source.service.get_text(document.id).text == "first"
    assert source.service.get_text(document.id, version=2).text == "second!"
    assert source.world.parser.calls == 2, "the earlier text is still there"
    [entry] = source.service.list_sync_entries(sync.id).items
    assert (entry.kind, entry.message) == (
        "changed",
        "The file is the same as in version 1 again.",
    )
    event = source.world.events.published[-2][1]
    assert (event["version"], event["previous_version"]) == (1, 2)
    source.write("a.txt", "a third text")
    source.sync()
    assert source.documents()["a.txt"].version == 3, "a number is never used twice"


def test_a_change_and_back_between_two_syncs_is_no_change(source: Source) -> None:
    place = source.write("a.txt", "first")
    source.sync()
    place.write_text("second")
    place.write_text("first")
    os.utime(place, (1, 1))
    sync = source.sync()
    assert (sync.counts["unchanged"], source.documents()["a.txt"].version) == (1, 1)
    assert source.service.list_sync_entries(sync.id).items == ()


def test_the_content_decides_when_dates_are_wrong_or_missing(
    source: Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    source.write("same.txt", "same")
    changed = source.write("changed.txt", "before")
    real = LocalFolderConnector.list_items

    def without_dates(self: LocalFolderConnector) -> Any:
        for item in real(self):
            yield SourceItem(id=item.id, path=item.path, size=item.size, version=None)

    monkeypatch.setattr(LocalFolderConnector, "list_items", without_dates)
    source.sync()
    changed.write_text("behind")
    os.utime(changed, (0, 0))  # As if it had not been touched since 1970.
    sync = source.sync()
    assert (sync.counts["unchanged"], sync.counts["changed"]) == (1, 1)
    assert source.documents()["changed.txt"].version == 2
    assert source.documents()["changed.txt"].modified_at is None


# Many files missing


def test_the_sync_asks_when_half_of_the_files_are_missing(source: Source) -> None:
    for n in range(10):
        source.write(f"{n}.txt", f"text {n}")
    source.sync()
    for n in range(5):
        (source.folder / f"{n}.txt").unlink()
    source.write("new.txt", "a file of another size")
    sync = source.sync()
    assert sync.state == "waiting"
    assert "5 of the 10 documents of “Shared” are missing" in str(sync.error)
    assert set(source.states().values()) == {"ready"}, "nothing was marked as deleted"
    question = source.row().question
    assert question is not None
    assert (question["gone"], question["known"], question["examples"][0]) == (5, 10, "0.txt")

    sync = source.sync(accept_gone=5)
    assert (sync.state, sync.counts["deleted"], sync.counts["added"]) == ("finished", 5, 1)
    assert source.row().question is None
    assert source.states()["0.txt"] == "deleted"


def test_the_question_goes_away_when_the_files_are_back(source: Source, tmp_path: Path) -> None:
    for n in range(3):
        source.write(f"disk/{n}.txt", f"text {n}")
    source.sync()
    (source.folder / "disk").rename(source.folder.parent / "away")
    assert source.sync().state == "waiting", "an empty folder in place of a network drive"
    (source.folder.parent / "away").rename(source.folder / "disk")
    sync = source.sync()
    assert (sync.state, sync.counts["unchanged"]) == ("finished", 3)
    assert source.row().question is None


def test_the_answer_counts_only_for_the_number_that_was_shown(source: Source) -> None:
    for n in range(12):
        source.write(f"{n}.txt", f"text {n}")
    source.sync()
    for n in range(6):
        (source.folder / f"{n}.txt").unlink()
    source.sync()
    (source.folder / "6.txt").unlink()
    sync = source.sync(accept_gone=6)
    assert sync.state == "waiting"
    assert source.row().question is not None
    assert source.row().question["gone"] == 7  # type: ignore[index]


def test_a_folder_with_a_new_name_is_no_reason_to_ask(source: Source) -> None:
    for n in range(8):
        source.write(f"old/{n}.txt", f"text number {n}")
    source.sync()
    (source.folder / "old").rename(source.folder / "new")
    sync = source.sync()
    assert (sync.state, sync.counts["moved"]) == ("finished", 8)
    assert source.world.parser.calls == 8


def test_other_files_of_the_same_sizes_do_not_hide_the_missing_ones(source: Source) -> None:
    for n in range(6):
        source.write(f"old/{n}.txt", f"text number {n}")
    source.sync()
    for n in range(6):
        (source.folder / f"old/{n}.txt").unlink()
        source.write(f"new/{n}.txt", f"TEXT NUMBER {n}")
    sync = source.sync()
    assert sync.state == "waiting"
    assert sync.counts["added"] == 6, "what is new is kept"
    assert source.states()["old/0.txt"] == "ready"
    assert source.sync(accept_gone=6).state == "finished"
    assert source.states()["old/0.txt"] == "deleted"


def test_a_source_that_names_what_was_deleted_is_asked_about_too(
    source: Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(6):
        source.write(f"{n}.txt", f"text {n}")
    source.sync()
    removed = [RemovedItem(item.id) for item in LocalFolderConnector(source.folder).list_items()]
    monkeypatch.setattr(
        LocalFolderConnector, "list_changes", lambda self, marker: Scan(removed, full=False)
    )
    assert source.sync().state == "waiting"
    assert source.sync(accept_gone=6).counts["deleted"] == 6


# Rules


def test_new_rules_ask_what_happens_to_known_files(source: Source) -> None:
    source.write("a.txt", "a")
    source.write("Drafts/b.txt", "b")
    source.write("Drafts/c.txt", "c")
    source.sync()
    with pytest.raises(KnownFilesError, match="leave out 2 documents"):
        source.set_rules(exclude=("Drafts/",))
    assert source.row().rules["exclude"] == [], "nothing is saved before the answer"

    source.set_rules(KnownFiles.EXCLUDE, exclude=("Drafts/",))
    assert source.states() == {
        "a.txt": "ready",
        "Drafts/b.txt": "excluded",
        "Drafts/c.txt": "excluded",
    }
    document = source.documents()["Drafts/b.txt"]
    assert document.state_reason == "The rules of its source leave this file out."
    assert source.service.get_text(document.id, version=1).text == "b", "old pairs can open it"
    assert source.world.events.kinds()[-2:] == ["excluded", "excluded"]
    log = source.world.security.audit.entries[-1]
    assert (log.action, log.details["excluded_document_count"]) == ("sources.source_changed", 2)
    sync = source.sync()
    assert (sync.counts["left_out"], sync.counts.get("deleted", 0)) == (2, 0)


def test_known_files_outside_the_rules_can_stay_as_they_are(source: Source) -> None:
    place = source.write("Drafts/b.txt", "b")
    source.write("a.txt", "a")
    source.sync()
    source.set_rules(KnownFiles.KEEP, exclude=("Drafts/",))
    place.write_text("changed later")
    source.sync()
    document = source.documents()["Drafts/b.txt"]
    assert (document.state, document.version) == (DocumentState.READY, 1)
    source.set_rules(exclude=("Drafts/", "*.tmp"))  # Not asked again about the same file.


def test_files_that_the_rules_let_in_again_come_back_without_reading(
    source: Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    source.write("a.txt", "a")
    source.write("b.md", "b")
    source.sync()
    source.set_rules(KnownFiles.EXCLUDE, include=("*.txt",))
    source.sync()
    source.set_rules()
    source.forbid_reading(monkeypatch)
    sync = source.sync()
    assert (sync.counts["restored"], source.states()["b.md"]) == (1, "ready")
    assert source.world.events.kinds()[-1] == "included"
    assert source.world.parser.calls == 2


def test_a_file_that_changed_while_the_rules_left_it_out(source: Source) -> None:
    source.write("a.txt", "a")
    place = source.write("b.txt", "before")
    source.sync()
    source.set_rules(KnownFiles.EXCLUDE, exclude=("b.txt",))
    place.write_text("afterwards")
    source.sync()
    source.set_rules()
    source.sync()
    document = source.documents()["b.txt"]
    assert (document.version, document.state) == (2, DocumentState.READY)


def test_skipped_files_outside_the_rules_need_no_answer(source: Source) -> None:
    source.write("a.txt", "a")
    source.write("empty.log", "")
    source.write("scan.xyz", bytes(range(256)))
    source.sync()
    assert source.states()["scan.xyz"] == "skipped"
    source.set_rules(include=("*.txt",))
    assert source.states() == {"a.txt": "ready", "empty.log": "excluded", "scan.xyz": "excluded"}
    source.set_rules()
    source.sync()
    assert source.states() == {"a.txt": "ready", "empty.log": "skipped", "scan.xyz": "skipped"}


def test_rules_reach_into_archives(source: Source) -> None:
    source.write("all.zip", samples.zip_file({"a.txt": b"a", "HR/b.txt": b"b", "HR/c.md": b"c"}))
    source.set_rules(include=("*.zip",), exclude=("*.md",))
    sync = source.sync()
    assert set(source.states()) == {"all.zip/a.txt", "all.zip/HR/b.txt"}
    assert sync.counts["left_out"] == 1
    with pytest.raises(KnownFilesError, match="leave out 1 document that"):
        source.set_rules(include=("*.zip",), exclude=("all.zip/HR/",))
    source.set_rules(KnownFiles.EXCLUDE, include=("*.zip",), exclude=("all.zip/HR/",))
    assert source.states() == {"all.zip/a.txt": "ready", "all.zip/HR/b.txt": "excluded"}
    source.set_rules()
    source.sync()
    assert set(source.states().values()) == {"ready"}
    assert set(source.states()) == {"all.zip/a.txt", "all.zip/HR/b.txt", "all.zip/HR/c.md"}


def test_an_archive_outside_the_rules_takes_its_files_with_it(source: Source) -> None:
    source.write("a.txt", "a")
    source.write("all.zip", samples.zip_file({"b.txt": b"b", "c.txt": b"c"}))
    source.sync()
    source.set_rules(KnownFiles.EXCLUDE, exclude=("*.zip",))
    assert source.states() == {
        "a.txt": "ready",
        "all.zip/b.txt": "excluded",
        "all.zip/c.txt": "excluded",
    }
    source.set_rules()
    source.sync()
    assert set(source.states().values()) == {"ready"}


# What a person excluded


def test_a_document_that_a_person_excluded_stays_excluded(
    source: Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    source.write("a.txt", "a")
    place = source.write("private.txt", "nobody may use this")
    source.sync()
    row_id = source.documents()["private.txt"].id
    with source.world.session() as session:
        row = session.get_one(DocumentRow, row_id)
        row.state, row.state_code = DocumentState.EXCLUDED, "excluded_by_person"
    moved = source.folder / "sub" / "renamed.txt"
    moved.parent.mkdir()
    place.rename(moved)
    source.sync()
    document = source.documents()["sub/renamed.txt"]
    assert (document.id, document.state) == (row_id, DocumentState.EXCLUDED)
    moved.write_text("changed")
    source.sync()
    assert source.documents()["sub/renamed.txt"].version == 1, "its content is not taken in"
    moved.unlink()
    source.sync()
    moved.write_text("back again")
    source.sync()
    assert source.states() == {"a.txt": "ready", "sub/renamed.txt": "excluded"}


# Stopping


def test_an_archive_that_was_only_half_read_is_read_again(source: Source) -> None:
    source.write("all.zip", samples.zip_file({f"{n}.txt": str(n).encode() for n in range(6)}))
    looks = iter(range(100))
    source.service.run_sync({"source_id": source.id}, should_stop=lambda: next(looks) >= 5)
    assert 0 < len(source.documents()) < 6
    source.sync()
    assert len(source.documents()) == 6


def test_old_reports_keep_their_numbers_and_lose_their_list(source: Source) -> None:
    source.write("a.txt", "a")
    first = source.sync()
    assert len(source.service.list_sync_entries(first.id).items) == 1
    source.world.clock.time = source.world.clock.time.replace(year=2027)
    source.sync()
    assert source.service.list_sync_entries(first.id).items == ()
    assert source.service.get_sync(first.id).counts["added"] == 1
