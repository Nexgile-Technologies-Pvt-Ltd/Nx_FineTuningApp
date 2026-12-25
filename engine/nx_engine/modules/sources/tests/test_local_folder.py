from __future__ import annotations

import errno
import os
import socket
import sys
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from nx_engine.modules.sources.connectors import local
from nx_engine.modules.sources.connectors.base import (
    ConnectionProblemError,
    ItemChangedError,
    ItemProblemError,
    SourceItem,
)
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.intake import fetch
from nx_engine.modules.sources.problems import ProblemCode

BIG = 10**9


def listed(folder: Path, **options: Any) -> dict[str, SourceItem]:
    items = list(LocalFolderConnector(folder, **options).list_items())
    assert len({item.path for item in items}) == len(items)
    return {item.path: item for item in items}


def good(items: dict[str, SourceItem]) -> set[str]:
    return {path for path, item in items.items() if item.problem is None}


def code(item: SourceItem) -> ProblemCode | None:
    return item.problem.code if item.problem else None


def link(place: Path, target: Path, *, folder: bool = False) -> None:
    try:
        place.symlink_to(target, target_is_directory=folder)
    except OSError:
        pytest.skip("this Windows user may not create links")


def test_lists_every_folder(tmp_path: Path) -> None:
    (tmp_path / "HR" / "Old files").mkdir(parents=True)
    (tmp_path / "a.txt").write_text("one")
    (tmp_path / "HR" / "b.txt").write_text("two")
    (tmp_path / "HR" / "Old files" / "c d é.txt").write_text("three")
    items = listed(tmp_path)
    assert {unicodedata.normalize("NFC", path) for path in items} == {
        "a.txt",
        "HR/b.txt",
        "HR/Old files/c d é.txt",
    }
    assert items["a.txt"].size == 3
    assert items["a.txt"].modified_at is not None


def test_links_never_lead_in_a_circle_or_outside(tmp_path: Path) -> None:
    folder = tmp_path / "chosen"
    outside = tmp_path / "outside"
    (folder / "real").mkdir(parents=True)
    outside.mkdir()
    (folder / "real" / "a.txt").write_text("one")
    (outside / "secret.txt").write_text("not chosen")
    link(folder / "real" / "loop", folder, folder=True)
    link(folder / "again", folder / "real", folder=True)
    link(folder / "again.txt", folder / "real" / "a.txt")
    link(folder / "out", outside, folder=True)
    link(folder / "broken", folder / "nothing")
    items = listed(folder)
    assert good(items) == {"real/a.txt"}, "each real file is read once"
    assert code(items["real/loop"]) is ProblemCode.LINK
    assert code(items["again"]) is ProblemCode.LINK
    assert code(items["again.txt"]) is ProblemCode.LINK
    assert "real/a.txt" in str(items["again.txt"].problem)
    assert code(items["out"]) is ProblemCode.LINK_OUTSIDE
    assert "does not exist" in str(items["broken"].problem)


def test_chosen_folder_may_be_a_link(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "a.txt").write_text("one")
    link(tmp_path / "chosen", tmp_path / "real", folder=True)
    assert good(listed(tmp_path / "chosen")) == {"a.txt"}


def test_files_that_are_no_documents(tmp_path: Path) -> None:
    for name in (".DS_Store", "Thumbs.db", "~$Report.docx", "x.tmp"):
        (tmp_path / name).write_text("x")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x")
    (tmp_path / "empty.pdf").touch()
    items = listed(tmp_path)
    assert good(items) == set()
    assert code(items["empty.pdf"]) is ProblemCode.EMPTY
    others = {code(item) for path, item in items.items() if path != "empty.pdf"}
    assert others == {ProblemCode.SYSTEM_FILE}
    assert ".git/config" not in items


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such files in folders")
def test_pipes_and_sockets_are_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(tmp_path / "pipe")
    assert code(listed(tmp_path)["pipe"]) is ProblemCode.NOT_A_FILE
    with socket.socket(socket.AF_UNIX) as server:
        # The address of a socket may be only about 100 characters long.
        monkeypatch.chdir(tmp_path)
        server.bind("s")
        assert code(listed(tmp_path)["s"]) is ProblemCode.NOT_A_FILE


def test_long_paths_and_unusual_names(tmp_path: Path) -> None:
    connector = LocalFolderConnector(tmp_path)
    deep = connector._root()
    for _ in range(6):
        deep = deep / ("long folder name " * 3).strip()
    deep.mkdir(parents=True)
    (deep / "日本語 #100%.txt").write_text("found", encoding="utf-8")
    [item] = connector.list_items()
    assert len(str(tmp_path / item.path)) > 260
    with fetch(connector, item, max_bytes=BIG) as content:
        assert content.file.read() == b"found"


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux allows names that are no text")
def test_name_that_is_not_valid_text(tmp_path: Path) -> None:
    with open(os.fsencode(tmp_path) + b"/caf\xe9.txt", "wb") as file:
        file.write(b"found")
    connector = LocalFolderConnector(tmp_path)
    [item] = connector.list_items()
    assert item.path == "caf\ufffd.txt"
    item.id.encode("utf-8")
    with fetch(connector, item, max_bytes=BIG) as content:
        assert content.file.read() == b"found"


def test_id_survives_the_round_trip() -> None:
    for path in ("a/b.txt", "raw:a.txt", "é/ü.txt"):
        assert local.decode_id(local.encode_id(path)) == path


def test_an_id_cannot_lead_outside(tmp_path: Path) -> None:
    connector = LocalFolderConnector(tmp_path)
    for path in ("../a.txt", "/etc/passwd", "a/../../b"):
        item = SourceItem(id=path, path=path)
        with pytest.raises(ItemProblemError), connector.open_item(item):
            pass


def test_file_that_changes_while_it_is_read_is_read_again(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("first")
    connector = LocalFolderConnector(tmp_path)
    [item] = connector.list_items()
    with (
        pytest.raises(ItemChangedError),
        connector.open_item(item) as stream,
    ):
        stream.read()
        file.write_text("second, longer")
    with fetch(connector, item, max_bytes=BIG) as content:
        assert content.file.read() == b"second, longer"
        assert content.item.size == len("second, longer")


def test_file_that_never_stops_changing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "log.txt"
    file.write_text("x")
    connector = LocalFolderConnector(tmp_path)
    [item] = connector.list_items()
    real = LocalFolderConnector.refresh_item

    def grow(self: LocalFolderConnector, found: SourceItem) -> SourceItem | None:
        current = real(self, found)
        file.write_text(file.read_text() + "x")
        return current

    monkeypatch.setattr(LocalFolderConnector, "refresh_item", grow)
    file.write_text("changed after listing")
    with (
        pytest.raises(ItemProblemError) as caught,
        fetch(connector, item, max_bytes=BIG),
    ):
        pass
    assert caught.value.problem.code is ProblemCode.CHANGING


def test_file_that_disappears(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x")
    connector = LocalFolderConnector(tmp_path)
    [item] = connector.list_items()
    (tmp_path / "a.txt").unlink()
    assert connector.refresh_item(item) is None
    with pytest.raises(ItemProblemError) as caught, fetch(connector, item, max_bytes=BIG):
        pass
    assert caught.value.problem.code is ProblemCode.GONE


def test_too_large_is_refused_before_and_while_reading(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("0123456789")
    connector = LocalFolderConnector(tmp_path)
    [item] = connector.list_items()
    for candidate in (item, SourceItem(id=item.id, path=item.path)):
        with pytest.raises(ItemProblemError) as caught, fetch(connector, candidate, max_bytes=9):
            pass
        assert caught.value.problem.code is ProblemCode.TOO_LARGE


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs a user whose access can be taken away",
)
def test_without_permission(tmp_path: Path) -> None:
    (tmp_path / "closed").mkdir()
    (tmp_path / "closed.txt").write_text("x")
    (tmp_path / "open.txt").write_text("x")
    (tmp_path / "closed.txt").chmod(0)
    (tmp_path / "closed").chmod(0)
    try:
        connector = LocalFolderConnector(tmp_path)
        items = {item.path: item for item in connector.list_items()}
        assert code(items["closed"]) is ProblemCode.NO_PERMISSION
        with pytest.raises(ItemProblemError) as caught, connector.open_item(items["closed.txt"]):
            pass
        assert caught.value.problem.code is ProblemCode.NO_PERMISSION
        with connector.open_item(items["open.txt"]) as stream:
            assert stream.read() == b"x"
    finally:
        (tmp_path / "closed").chmod(0o700)


def test_locked_and_forbidden_have_different_messages() -> None:
    in_use = PermissionError(errno.EACCES, "in use")
    in_use.winerror = 32  # type: ignore[attr-defined]
    assert local._problem_for(in_use).code is ProblemCode.LOCKED
    forbidden = PermissionError(errno.EACCES, "no")
    assert local._problem_for(forbidden).code is ProblemCode.NO_PERMISSION
    assert local._problem_for(OSError(errno.EIO, "disk")).code is ProblemCode.DAMAGED


def test_online_only_files_wait_for_a_yes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "cloud.pdf").write_text("x")
    (tmp_path / ".report.pdf.icloud").write_text("x")
    # The tests cannot make a real one, so this pretends that the system marked it.
    monkeypatch.setattr(local, "_is_dataless", lambda info: info.st_size == 1)
    opened: list[object] = []
    monkeypatch.setattr("builtins.open", lambda *args, **_: opened.append(args))
    assert {code(item) for item in listed(tmp_path).values()} == {ProblemCode.ONLINE_ONLY}
    assert opened == []
    assert good(listed(tmp_path, download_online_files=True)) == {"cloud.pdf"}


@pytest.mark.parametrize("attribute", [0x1000, 0x40000, 0x400000])
def test_windows_marks_for_online_only(attribute: int) -> None:
    class Info:
        st_file_attributes = attribute | 0x20

    assert local._is_dataless(Info())  # type: ignore[arg-type]
    Info.st_file_attributes = 0x20
    assert not local._is_dataless(Info())  # type: ignore[arg-type]


def test_folder_that_is_gone_or_no_folder(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_text("x")
    for place, expected in (("gone", "folder_not_found"), ("file.txt", "not_a_folder")):
        with pytest.raises(ConnectionProblemError) as caught:
            LocalFolderConnector(tmp_path / place).check()
        assert caught.value.reason == expected
        assert caught.value.next_step
