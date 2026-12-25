"""SRC-7: the app never changes or deletes a file at the source."""

from __future__ import annotations

import inspect
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from nx_engine.modules.sources.connectors.azure_blob import AzureBlobConnector
from nx_engine.modules.sources.connectors.base import (
    ALLOWED_METHODS,
    ALLOWED_WITH_PLACES,
    Connector,
    HasPlaces,
    ReadStream,
)
from nx_engine.modules.sources.connectors.confluence import ConfluenceConnector
from nx_engine.modules.sources.connectors.google_drive import GoogleDriveConnector
from nx_engine.modules.sources.connectors.google_storage import GoogleStorageConnector
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.connectors.permissions import (
    ALLOWED_FOR_PERMISSIONS,
    TellsPermissions,
)
from nx_engine.modules.sources.connectors.s3 import S3Connector
from nx_engine.modules.sources.connectors.sharepoint import SharePointConnector
from nx_engine.modules.sources.connectors.smb import SmbConnector
from nx_engine.modules.sources.connectors.uploads import UploadsConnector
from nx_engine.modules.sources.connectors.web import Web
from nx_engine.modules.sources.sharing import TELLING_KINDS
from nx_engine.modules.sources.sync import Syncer
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standins import World

CONNECTORS: list[type[Any]] = [
    LocalFolderConnector,
    UploadsConnector,
    SharePointConnector,
    S3Connector,
    AzureBlobConnector,
    ConfluenceConnector,
    GoogleDriveConnector,
    GoogleStorageConnector,
    SmbConnector,
]

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_CHANGING_CALLS = (
    "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate",
    "os.utime", "os.link", "os.symlink", "os.setxattr", "os.removexattr", "shutil.",
)  # fmt: skip
_watched: list[str] = []
_changes: list[str] = []


def _watch(event: str, args: tuple[Any, ...]) -> None:
    if not _watched:
        return
    if event == "open":
        path, _mode, flags = args
        writes = isinstance(flags, int) and flags & _WRITE_FLAGS
        if writes and str(path).startswith(_watched[0]):
            _changes.append(f"open for writing: {path}")
    elif event.startswith(_CHANGING_CALLS) and any(
        str(arg).startswith(_watched[0]) for arg in args
    ):
        _changes.append(f"{event}: {args}")


def public_methods(kind: type[Any]) -> set[str]:
    return {name for name, _ in inspect.getmembers(kind, callable) if not name.startswith("_")}


def test_the_interface_has_only_reading_calls() -> None:
    assert public_methods(Connector) == ALLOWED_METHODS
    assert public_methods(HasPlaces) == ALLOWED_WITH_PLACES - ALLOWED_METHODS
    assert public_methods(ReadStream) == {"read"}
    assert public_methods(TellsPermissions) == ALLOWED_FOR_PERMISSIONS
    for name in ALLOWED_WITH_PLACES | ALLOWED_FOR_PERMISSIONS:
        for word in ("write", "put", "delete", "remove", "move", "update", "create", "set"):
            assert word not in name


@pytest.mark.parametrize("kind", CONNECTORS)
def test_each_connector_offers_nothing_more(kind: type[Any]) -> None:
    tells = ALLOWED_FOR_PERMISSIONS if kind.kind in TELLING_KINDS else frozenset()
    assert public_methods(kind) in (ALLOWED_METHODS | tells, ALLOWED_WITH_PLACES | tells)


def test_what_a_connector_asks_over_the_internet_only_reads() -> None:
    """``Web`` has no call that sends anything, and no connector has its own way out."""
    assert public_methods(Web) == {"get", "stream", "close"}
    folder = Path(inspect.getfile(Web)).parent
    for path in folder.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        ways_out = text.count("egress.client(")
        # The others ask the services for signing in, and never a source.
        signs_in = {"microsoft", "aws", "google"}
        assert ways_out == (1 if path.stem in {"web", *signs_in} else 0), path.name
    assert inspect.getsource(Web).count("build_request(") == 1
    assert 'build_request("GET"' in inspect.getsource(Web)


def test_a_new_connector_cannot_be_forgotten_here() -> None:
    import nx_engine.modules.sources.connectors as package

    folder = Path(str(package.__file__)).parent
    files = {path.stem for path in folder.glob("*.py")} - {"__init__", "base"}
    tested = {kind.__module__.rpartition(".")[2] for kind in CONNECTORS}
    assert tested <= files
    for name in files:
        module = __import__(f"{package.__name__}.{name}", fromlist=["x"])
        for found in vars(module).values():
            if (
                inspect.isclass(found)
                and found.__module__ == module.__name__
                and isinstance(vars(found).get("kind"), str)
            ):
                assert found in CONNECTORS, f"add {found.__name__} to CONNECTORS"


def test_a_whole_sync_changes_nothing_in_the_folder(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "a.pdf").write_bytes(samples.pdf())
    (tmp_path / "in" / "b.txt").write_text("made up")
    (tmp_path / "in" / "c.zip").write_bytes(samples.zip_file({"d.txt": b"made up too"}))
    (tmp_path / "empty.txt").touch()

    def state() -> dict[str, tuple[int, int, int, bytes]]:
        return {
            str(path): (
                path.stat().st_size,
                path.stat().st_mtime_ns,
                path.stat().st_mode,
                path.read_bytes() if path.is_file() else b"",
            )
            for path in [tmp_path, *tmp_path.rglob("*")]
        }

    before = state()
    world = World()
    source = world.add_source()
    sys.addaudithook(_watch)
    _changes.clear()
    _watched.append(str(tmp_path))
    try:
        for _ in range(2):
            Syncer(world.ports, source, LocalFolderConnector(tmp_path)).run()
    finally:
        _watched.clear()
    assert _changes == []
    assert state() == before


def test_the_watch_itself_works(tmp_path: Path) -> None:
    sys.addaudithook(_watch)
    _changes.clear()
    _watched.append(str(tmp_path))
    try:
        (tmp_path / "a.txt").write_text("x")
        (tmp_path / "a.txt").rename(tmp_path / "b.txt")
        (tmp_path / "b.txt").unlink()
    finally:
        _watched.clear()
    assert len(_changes) >= 3
