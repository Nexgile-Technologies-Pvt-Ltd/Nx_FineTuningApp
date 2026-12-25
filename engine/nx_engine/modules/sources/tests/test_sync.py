from __future__ import annotations

import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.archives import ArchiveLimits
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.models import DocumentRow, SyncEntryRow, SyncRow, VersionRow
from nx_engine.modules.sources.sync import Limits, Syncer
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standins import World


class Folder:
    """A folder on disk, connected as a source."""

    def __init__(self, path: Path, world: World | None = None, **values: Any) -> None:
        self.path = path
        self.world = world or World()
        self.source = self.world.add_source(settings={"folder": str(path)}, **values)
        self.limits = Limits()

    def write(self, name: str, data: bytes | str = "made up") -> Path:
        place = self.path / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data.encode() if isinstance(data, str) else data)
        return place

    def sync(self, **options: Any) -> SyncRow:
        connector = options.pop("connector", None) or LocalFolderConnector(self.path)
        syncer = Syncer(self.world.ports, self.source, connector, limits=self.limits, **options)
        sync_id = syncer.run()
        with self.world.session() as session:
            return session.get_one(SyncRow, sync_id)

    def documents(self) -> dict[str, DocumentRow]:
        found = select(DocumentRow).where(
            DocumentRow.source_id == self.source.id, DocumentRow.is_archive.is_(False)
        )
        with self.world.session() as session:
            rows = session.scalars(found).all()
        assert len({row.path for row in rows if row.state != "deleted"}) == len(
            [row for row in rows if row.state != "deleted"]
        )
        return {row.path: row for row in rows}

    def report(self, sync: SyncRow) -> list[SyncEntryRow]:
        with self.world.session() as session:
            return list(
                session.scalars(select(SyncEntryRow).where(SyncEntryRow.sync_id == sync.id))
            )


@pytest.fixture
def folder(tmp_path: Path) -> Folder:
    return Folder(tmp_path)


def test_first_sync_stores_and_reports(folder: Folder) -> None:
    folder.write("a.pdf", samples.pdf())
    folder.write("HR/b.txt", "two")
    folder.write("empty.docx", b"")
    folder.write("locked.pdf", samples.pdf(password="x"))
    folder.write("wrong name.docx", samples.png())
    sync = folder.sync()
    assert (sync.state, sync.error) == ("finished", None)
    assert sync.counts["found"] == 5
    assert sync.counts["added"] == 3
    assert sync.counts["skipped"] == 2
    assert sync.counts["skipped_by_reason"] == {"empty": 1, "password": 1}
    documents = folder.documents()
    assert documents["a.pdf"].state == DocumentState.STORED
    assert documents["a.pdf"].version == 1
    assert documents["HR/b.txt"].folder == "HR"
    assert documents["wrong name.docx"].media_type == "image/png"
    assert documents["empty.docx"].state == DocumentState.SKIPPED
    assert documents["locked.pdf"].state_reason == "The file is protected with a password."
    assert documents["a.pdf"].digest in folder.world.artifacts.files
    skipped = {entry.path: entry for entry in folder.report(sync) if entry.kind == "skipped"}
    assert set(skipped) == {"empty.docx", "locked.pdf"}
    assert all(entry.message and entry.next_step for entry in skipped.values())


def test_a_folder_of_1000_mixed_files(folder: Folder) -> None:
    expected: Counter[str] = Counter()
    for n in range(1000):
        kind = n % 10
        place = f"team {n % 7}/{n}"
        if kind < 3:
            folder.write(f"{place}.pdf", samples.pdf([f"Made-up page {n}"]))
        elif kind == 3:
            folder.write(f"{place}.docx", samples.office("docx", f"text {n}"))
        elif kind == 4:
            folder.write(f"{place}.xlsx", samples.office("xlsx", f"text {n}"))
        elif kind == 5:
            folder.write(f"{place}.html", f"<html>{n}</html>")
        elif kind == 6:
            folder.write(f"{place}.txt", f"note {n}")
        elif kind == 7:
            folder.write(f"{place}.pdf", b"")
            expected["empty"] += 1
        elif kind == 8:
            folder.write(f"{place}.doc", samples.ole("WordDocument"))
            expected["unsupported"] += 1
        else:
            folder.write(f"{place}.pdf", samples.pdf([str(n)], password="x"))
            expected["password"] += 1
    sync = folder.sync()
    assert sync.state == "finished"
    assert sync.counts["found"] == 1000
    assert sync.counts["added"] == 700
    assert sync.counts["skipped_by_reason"] == dict(expected)
    assert len(folder.documents()) == 1000
    report = folder.report(sync)
    assert Counter(entry.code for entry in report if entry.kind == "skipped") == expected


def test_second_sync_reads_nothing(folder: Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    folder.write("a.txt")
    folder.write("b.zip", samples.zip_file({"c.txt": b"inside"}))
    folder.write("empty.txt", b"")
    folder.sync()
    monkeypatch.setattr(LocalFolderConnector, "open_item", None)
    sync = folder.sync()
    assert sync.state == "finished"
    assert sync.counts["unchanged"] == 2
    assert sync.counts["skipped"] == 1
    assert "added" not in sync.counts
    assert folder.report(sync) == []


def test_changed_file_gets_a_new_version(folder: Folder) -> None:
    folder.write("a.txt", "one")
    folder.sync()
    before = folder.documents()["a.txt"]
    folder.write("a.txt", "two, longer")
    sync = folder.sync()
    after = folder.documents()["a.txt"]
    assert sync.counts["changed"] == 1
    assert (after.id, after.version) == (before.id, 2)
    with folder.world.session() as session:
        versions = session.scalars(select(VersionRow).order_by(VersionRow.version)).all()
    assert [version.digest for version in versions] == [before.digest, after.digest]
    assert folder.world.events.kinds() == ["added", "changed"]


def test_moved_file_keeps_its_history(folder: Folder) -> None:
    place = folder.write("a.txt", "one")
    folder.write("b.txt", "other")
    folder.sync()
    before = folder.documents()["a.txt"]
    (folder.path / "Archive").mkdir()
    place.rename(folder.path / "Archive" / "renamed.txt")
    sync = folder.sync()
    after = folder.documents()["Archive/renamed.txt"]
    assert (after.id, after.version, after.state) == (before.id, 1, before.state)
    assert sync.counts["moved"] == 1
    assert "added" not in sync.counts
    assert "deleted" not in sync.counts
    [entry] = folder.report(sync)
    assert (entry.previous_path, entry.path) == ("a.txt", "Archive/renamed.txt")


def test_same_content_in_two_places_is_stored_once(folder: Folder, tmp_path: Path) -> None:
    other = Folder(tmp_path.parent / f"{tmp_path.name}-two", folder.world, name="Second")
    folder.write("a.pdf", samples.pdf())
    folder.write("copy/a.pdf", samples.pdf())
    other.write("b.pdf", samples.pdf())
    folder.sync()
    other.sync()
    rows = [*folder.documents().values(), *other.documents().values()]
    assert len(rows) == 3
    assert len({row.digest for row in rows}) == 1
    assert len(folder.world.artifacts.files) == 1


def test_deleted_and_restored(folder: Folder) -> None:
    for n in range(5):
        folder.write(f"{n}.txt", str(n))
    folder.sync()
    (folder.path / "0.txt").unlink()
    sync = folder.sync()
    assert sync.counts["deleted"] == 1
    row = folder.documents()["0.txt"]
    assert row.state == DocumentState.DELETED
    assert row.digest in folder.world.artifacts.files
    folder.write("0.txt", "0")
    sync = folder.sync()
    assert sync.counts["restored"] == 1
    after = folder.documents()["0.txt"]
    assert (after.id, after.version, after.state) == (row.id, 1, DocumentState.STORED)


def test_names_in_both_unicode_forms_are_one_document(folder: Folder) -> None:
    composed = unicodedata.normalize("NFC", "Übersicht é.txt")
    decomposed = unicodedata.normalize("NFD", composed)
    folder.write(composed, "one")
    folder.sync()
    before = next(iter(folder.documents().values()))
    (folder.path / composed).unlink()
    folder.write(decomposed, "one")
    folder.sync()
    [after] = folder.documents().values()
    assert after.id == before.id


def test_two_files_whose_names_look_the_same(folder: Folder) -> None:
    composed = unicodedata.normalize("NFC", "é.txt")
    folder.write(composed, "one")
    folder.write(unicodedata.normalize("NFD", composed), "two")
    if len(list(folder.path.iterdir())) == 1:
        pytest.skip("this file system treats both names as one file")
    assert folder.sync().counts["added"] == 2
    assert folder.sync().counts["unchanged"] == 2


def test_archive_members_are_documents(folder: Folder) -> None:
    folder.write(
        "box.zip",
        samples.zip_file({"in/a.txt": b"one", "b.pdf": samples.pdf(), "c.txt": b""}),
    )
    sync = folder.sync()
    documents = folder.documents()
    assert set(documents) == {"box.zip/in/a.txt", "box.zip/b.pdf", "box.zip/c.txt"}
    assert documents["box.zip/in/a.txt"].folder == "box.zip/in"
    assert sync.counts["found"] == 1
    assert sync.counts["in_archives"] == 3
    before = documents["box.zip/b.pdf"].id

    folder.write("box.zip", samples.zip_file({"moved/b.pdf": samples.pdf(), "new.txt": b"n"}))
    sync = folder.sync()
    documents = folder.documents()
    assert documents["box.zip/moved/b.pdf"].id == before
    assert documents["box.zip/in/a.txt"].state == DocumentState.DELETED
    assert sync.counts["moved"] == 1
    assert sync.counts["added"] == 1

    (folder.path / "box.zip").rename(folder.path / "chest.zip")
    folder.sync()
    assert folder.documents()["chest.zip/moved/b.pdf"].id == before

    folder.write("keep.txt")
    folder.sync()
    (folder.path / "chest.zip").unlink()
    folder.sync()
    assert folder.documents()["chest.zip/moved/b.pdf"].state == DocumentState.DELETED


def test_archive_bomb_is_reported_and_the_rest_continues(folder: Folder) -> None:
    folder.limits = Limits(archive=ArchiveLimits(total_bytes=1000))
    folder.write("bomb.zip", samples.zip_file({"a.txt": b"0" * 100_000}))
    folder.write("z.txt", "fine")
    sync = folder.sync()
    assert sync.counts["skipped_by_reason"] == {"archive_limit": 1}
    assert folder.documents()["z.txt"].state == DocumentState.STORED


def test_large_file_is_read_after_the_limit_is_raised(folder: Folder) -> None:
    folder.limits = Limits(file_bytes=10)
    folder.write("big.txt", "x" * 100)
    folder.write("small.txt", "x")
    assert folder.sync().counts["skipped_by_reason"] == {"too_large": 1}
    assert folder.sync().counts["skipped_by_reason"] == {"too_large": 1}
    folder.limits = Limits(file_bytes=1000)
    folder.sync()
    row = folder.documents()["big.txt"]
    assert (row.state, row.version, row.state_reason) == (DocumentState.STORED, 1, None)


def test_last_readable_version_stays_when_a_file_turns_bad(folder: Folder) -> None:
    folder.write("a.pdf", samples.pdf())
    folder.sync()
    before = folder.documents()["a.pdf"]
    folder.write("a.pdf", samples.pdf(password="x"))
    sync = folder.sync()
    after = folder.documents()["a.pdf"]
    assert (after.digest, after.version, after.state) == (before.digest, 1, before.state)
    [entry] = folder.report(sync)
    assert "stays in use" in str(entry.message)
    assert folder.report(folder.sync()) == [], "it is reported once, not at every sync"


def test_rules_leave_files_out(folder: Folder) -> None:
    folder.source.rules = {"include": ["*.pdf", "*.txt"], "exclude": ["Old/"]}
    for name in ("a.pdf", "b.txt", "c.docx", "Old/d.txt", "x/old/e.pdf"):
        folder.write(name, samples.pdf() + name.encode())
    sync = folder.sync()
    assert set(folder.documents()) == {"a.pdf", "b.txt"}
    assert sync.counts["left_out"] == 3


def test_lost_folder_fails_and_deletes_nothing(folder: Folder) -> None:
    folder.write("a.txt")
    folder.sync()
    sync = folder.sync(connector=LocalFolderConnector(folder.path / "gone"))
    assert sync.state == "failed"
    assert sync.error
    assert sync.error_next_step
    assert folder.documents()["a.txt"].state == DocumentState.STORED


def test_stopped_sync_keeps_what_it_has_and_continues_later(folder: Folder) -> None:
    for n in range(10):
        folder.write(f"{n}.txt", str(n))
    looks = iter(range(100))
    sync = folder.sync(should_stop=lambda: next(looks) >= 14)
    assert sync.state == "cancelled"
    stored = len(folder.documents())
    assert 0 < stored < 10
    sync = folder.sync()
    assert sync.counts["unchanged"] == stored
    assert sync.counts["added"] == 10 - stored


def test_activity_log_and_events(folder: Folder) -> None:
    folder.write("a.txt")
    sync = folder.sync()
    audit = folder.world.security.audit
    assert audit.actions() == ["sources.sync_started", "sources.sync_finished"]
    assert audit.entries[-1].details["added_count"] == 1
    assert folder.world.events.published[-1][1]["sync_id"] == sync.id


def test_without_activity_log_nothing_changes(folder: Folder) -> None:
    folder.write("a.txt")
    folder.world.security.audit.available = False
    with pytest.raises(Exception, match="activity log"):
        folder.sync()
    assert folder.documents() == {}


def test_progress_goes_up_to_the_total(folder: Folder) -> None:
    for n in range(3):
        folder.write(f"{n}.txt", str(n))
    seen: list[tuple[int, int | None]] = []
    folder.sync(progress=lambda p: seen.append((p.done, p.total)))
    assert seen[-1] == (3, 3)


def test_a_running_sync_shows_its_counts(folder: Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nx_engine.modules.sources.sync._SHOW_EVERY_SECONDS", 0.0)
    for number in range(3):
        folder.write(f"{number}.txt")
    seen: list[dict[str, Any]] = []

    def look() -> bool:
        with folder.world.session() as session:
            seen.append(session.scalars(select(SyncRow)).one().counts)
        return False

    folder.sync(should_stop=look)
    assert (seen[-1]["found"], seen[-1]["read"], seen[-1]["to_read"]) == (3, 2, 3)


def test_a_sync_that_was_cut_off_does_not_run_for_ever(folder: Folder) -> None:
    with folder.world.session() as session:
        session.add(
            SyncRow(
                id="cut-off",
                source_id=folder.source.id,
                project_id=folder.source.project_id,
                trigger="manual",
                state="running",
                started_at=folder.world.ports.now(),
                counts={},
            )
        )
    folder.sync()
    with folder.world.session() as session:
        old = session.get_one(SyncRow, "cut-off")
        assert old.state == "cancelled"
        assert old.finished_at is not None
        assert old.error is not None
