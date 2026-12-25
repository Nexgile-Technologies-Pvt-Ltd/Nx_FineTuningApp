from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path

import pytest

from nx_engine.modules.registry.files import FolderFiles
from nx_engine.modules.registry.ports import FileState


@pytest.fixture
def files(tmp_path: Path) -> FolderFiles:
    return FolderFiles(lambda: tmp_path / "Dateien für Prüfung")


def test_a_file_is_kept_once_under_its_digest(files: FolderFiles, tmp_path: Path) -> None:
    digest = files.put(BytesIO(b"weights"), "weights")
    assert digest == hashlib.sha256(b"weights").hexdigest()
    assert files.put(BytesIO(b"weights"), "weights") == digest
    assert files.open(digest).read() == b"weights"
    assert files.check(digest) is FileState.OK
    assert len([path for path in tmp_path.rglob("*") if path.is_file()]) == 1


def test_a_lost_and_a_changed_file_are_told_apart(files: FolderFiles, tmp_path: Path) -> None:
    digest = files.put(BytesIO(b"weights"), "weights")
    path = next(tmp_path.rglob(digest))
    path.write_bytes(b"Weights")
    assert files.check(digest) is FileState.CHANGED
    path.unlink()
    assert files.check(digest) is FileState.MISSING
    assert not files.exists(digest)


def test_a_write_that_fails_leaves_nothing_behind(files: FolderFiles, tmp_path: Path) -> None:
    class Broken(BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            raise OSError("The disk is full.")

    with pytest.raises(OSError, match="full"):
        files.put(Broken(), "weights")
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


def test_a_digest_is_never_a_path(files: FolderFiles) -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        files.open("../../secret")
