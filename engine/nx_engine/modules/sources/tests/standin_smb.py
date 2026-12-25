"""A made-up file server in memory. The connector talks to it in place of ``smb_share.py``."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from nx_engine.contracts.security import EgressPurpose, EgressRefusedError
from nx_engine.modules.sources.connectors.base import Access
from nx_engine.modules.sources.connectors.smb import Entry, LineBrokenError, RefusedError, Status
from nx_engine.modules.sources.connectors.web import refused

SETTINGS: dict[str, Any] = {"address": r"\\files\claims", "user": r"COMPANY\reader"}
PASSWORD = "made-up"
BLOCK = 16
"""So few bytes come in one answer that a small file needs many."""


@dataclass
class Stored:
    entry: Entry
    content: bytes = b""


@dataclass
class StandInSmb:
    files: dict[str, Stored] = field(default_factory=dict)
    folders: dict[str, Entry] = field(default_factory=dict)
    refused: dict[str, int] = field(default_factory=dict)
    """What the server answers for a path in place of opening it."""
    breaks: list[tuple[str, int]] = field(default_factory=list)
    """The connection breaks once when somebody reads this file at or behind this place, or lists
    this folder. Then the place is -1."""
    before_connecting: list[Exception | None] = field(default_factory=list)
    """What happens at the next attempts to connect."""
    changes: dict[str, bytes] = field(default_factory=dict)
    """Somebody writes this into the file just before the app opens it."""
    is_down: bool = False
    asked: list[str] = field(default_factory=list)
    """``connect``, ``list <folder>``, ``open <path>`` and ``read <path> <offset>``."""
    encrypted: list[bool] = field(default_factory=list)
    _clock: datetime = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
    _number: int = 1

    def put(self, path: str, content: bytes, **entry: Any) -> None:
        folder, _, name = path.rpartition("/")
        self.add_folder(folder)
        now, number = self._next()
        known = Entry(name, False, len(content), now, created_at=now, number=number)
        self.files[path] = Stored(replace(known, **entry), content)

    def add_folder(self, path: str, **entry: Any) -> None:
        while path and (path not in self.folders or entry):
            folder, _, name = path.rpartition("/")
            now, number = self._next()
            known = Entry(name, True, 0, now, created_at=now, number=number)
            self.folders[path] = replace(known, **entry)
            path, entry = folder, {}

    def delete(self, path: str) -> None:
        del self.files[path]

    def move(self, old: str, new: str) -> None:
        stored = self.files.pop(old)
        self.add_folder(new.rpartition("/")[0])
        name = new.rpartition("/")[2]
        self.files[new] = Stored(replace(stored.entry, name=name), stored.content)

    def connect(self, access: Access, **values: Any) -> StandInShare:
        self.asked.append("connect")
        values["password"]()
        address = f"smb://{values['host']}:{values['port']}"
        try:
            access.security.egress.check(address, EgressPurpose.SOURCE_SYNC)
        except EgressRefusedError as error:
            raise refused(error) from None
        self.encrypted.append(values["must_encrypt"])
        trouble = self.before_connecting.pop(0) if self.before_connecting else None
        if trouble is not None:
            raise trouble
        if self.is_down:
            raise LineBrokenError
        return StandInShare(self)

    def breaks_now(self, path: str, place: int) -> bool:
        for planned in self.breaks:
            wanted, at = planned
            if wanted == path and (at <= place if at >= 0 else at == place):
                self.breaks.remove(planned)
                return True
        return False

    def _next(self) -> tuple[datetime, int]:
        self._clock += timedelta(minutes=1)
        self._number += 1
        return self._clock, self._number


class StandInShare:
    def __init__(self, server: StandInSmb) -> None:
        self._server = server
        self._is_broken = False

    def entries(self, folder: str) -> Sequence[Entry]:
        server = self._server
        with self._connected(folder, -1):
            server.asked.append(f"list {folder}")
            if folder and folder not in server.folders:
                raise RefusedError(Status.OBJECT_NAME_NOT_FOUND)
            # The numbers of the folders are what a real server gives them, also in a loop.
            itself = replace(server.folders.get(folder, Entry("", True, 0, None)), name=".")
            stored = {path: file.entry for path, file in server.files.items()}
            found = [
                entry
                for path, entry in {**server.folders, **stored}.items()
                if path.rpartition("/")[0] == folder
            ]
            return [itself, replace(itself, name=".."), *reversed(found)]

    def open(self, path: str, *, to_read: bool) -> StandInFile:
        self._server.asked.append(f"open {path}" if to_read else f"look at {path}")
        if to_read and path in self._server.changes:
            self._server.put(path, self._server.changes.pop(path))
        with self._connected(path if to_read else "", 0):
            if path not in self._server.files:
                raise RefusedError(Status.OBJECT_NAME_NOT_FOUND)
            return StandInFile(self, self._server, path)

    def close(self) -> None:
        self._is_broken = True

    @contextmanager
    def _connected(self, path: str, place: int) -> Iterator[None]:
        """``path`` is what the caller wants to have now."""
        server = self._server
        if server.is_down or self._is_broken or server.breaks_now(path, place):
            self._is_broken = True
            raise LineBrokenError
        if path in server.refused:
            raise RefusedError(server.refused[path])
        yield


class StandInFile:
    def __init__(self, share: StandInShare, server: StandInSmb, path: str) -> None:
        self._share = share
        self._server = server
        self._path = path
        self._stored = server.files[path]

    @property
    def entry(self) -> Entry:
        return self._stored.entry

    def read(self, offset: int, size: int) -> bytes:
        with self._share._connected(self._path, offset):
            self._server.asked.append(f"read {self._path} {offset}")
            return self._stored.content[offset : offset + min(size, BLOCK)]

    def close(self) -> Entry:
        with self._share._connected("", 0):
            return self._server.files.get(self._path, self._stored).entry
