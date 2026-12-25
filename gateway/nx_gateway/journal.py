"""The entries of the log on disk, until the engine has stored them.

Each start of the gateway writes files of its own, one line for each fact:

    H <started>              the first line of a file
    O <entry ID> <JSON>      a request that is still open
    E <number> <ID> <JSON>   an entry
    C                        the gateway stopped in the normal way

A file can end in the middle of a line when the computer lost its power. Such a line does
not count. When the last file of a start has no ``C``, that gateway ended without a
warning, and entries of its last moment can be missing.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import FileIO
from pathlib import Path

logger = logging.getLogger(__name__)

#: A file is deleted when the engine has stored everything in it, so files stay small.
MAX_FILE_BYTES = 4 * 1024 * 1024

_NAME = re.compile(r"(\d{8,})-([0-9a-f-]{36})\.log")


@dataclass(slots=True)
class Before:
    """What an earlier start of the gateway has left behind."""

    instance: str
    entries: dict[int, bytes] = field(default_factory=dict)
    open: dict[str, bytes] = field(default_factory=dict)
    """Requests without an end, by their ID."""
    closed: bool = False
    last_sign: datetime | None = None
    """The last time that this gateway showed that it was running."""


@dataclass(slots=True)
class _File:
    path: Path
    last: int
    """The highest number in it."""


class Journal:
    """Not safe for several threads at once. The log takes care of that."""

    def __init__(self, folder: Path, instance: str) -> None:
        self._folder = folder
        self._instance = instance
        self._older: list[tuple[str, Path]] = []
        self._full: list[_File] = []
        self._file: FileIO | None = None
        self._current: _File | None = None
        self._size = 0
        self._count = 0

    def read(self) -> list[Before]:
        """What earlier starts have left, the oldest first. Raises OSError."""
        self._folder.mkdir(parents=True, exist_ok=True)
        found = [(m, p) for p in self._folder.iterdir() if (m := _NAME.fullmatch(p.name))]
        starts: dict[str, Before] = {}
        for match, path in sorted(found, key=lambda pair: int(pair[0][1])):
            self._count = max(self._count, int(match[1]))
            before = starts.setdefault(match[2], Before(match[2]))
            self._older.append((match[2], path))
            _read_file(path, before)
        return list(starts.values())

    def write(self, lines: Iterable[bytes], last: int) -> None:
        """Add lines and wait until the disk has them. Raises OSError."""
        data = b"".join(lines)
        try:
            if self._file is None:
                self._begin()
            assert self._file is not None
            _write_all(self._file, data)
            os.fsync(self._file.fileno())
        except OSError:
            # Part of a line can be in the file now, so the next try gets a new one.
            self._end_file()
            raise
        assert self._current is not None
        self._current.last = max(self._current.last, last)
        self._size += len(data)

    @property
    def is_full(self) -> bool:
        return self._size >= MAX_FILE_BYTES

    def next_file(self) -> None:
        self._end_file()

    def show_life(self) -> None:
        """So that a gap after a crash does not look longer than it was."""
        if self._current is not None:
            os.utime(self._current.path)

    def forget(self, instance: str, up_to: int) -> None:
        """The engine has stored this. ``instance`` is the start that it reads now."""
        names = [name for name, _ in self._older]
        if instance == self._instance:
            gone, self._older = self._older, []
        else:
            first = names.index(instance) if instance in names else 0
            gone, self._older = self._older[:first], self._older[first:]
        for _, path in gone:
            _delete(path)
        if instance == self._instance:
            for file in [f for f in self._full if f.last <= up_to]:
                _delete(file.path)
                self._full.remove(file)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def _begin(self) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        self._count += 1
        path = self._folder / f"{self._count:08d}-{self._instance}.log"
        file = open(path, "xb", buffering=0, opener=_private)  # noqa: SIM115
        self._file, self._current, self._size = file, _File(path, 0), 0
        _write_all(file, f"H {datetime.now(UTC).isoformat()}\n".encode())

    def _end_file(self) -> None:
        self.close()
        if self._current is not None:
            self._full.append(self._current)
            self._current = None


def entry_line(number: int, entry_id: str, content: bytes) -> bytes:
    return b"E %d %s %s\n" % (number, entry_id.encode(), content)


def open_line(entry_id: str, content: bytes) -> bytes:
    return b"O %s %s\n" % (entry_id.encode(), content)


CLOSED_LINE = b"C\n"


def _read_file(path: Path, into: Before) -> None:
    into.closed = False
    *lines, _torn = path.read_bytes().split(b"\n")
    for line in lines:
        kind, _, rest = line.partition(b" ")
        if kind == b"E":
            number, _, rest = rest.partition(b" ")
            entry_id, _, content = rest.partition(b" ")
            if number.isdigit() and content.endswith(b"}"):
                into.entries[int(number)] = content
                into.open.pop(entry_id.decode(), None)
        elif kind == b"O":
            entry_id, _, content = rest.partition(b" ")
            if content.endswith(b"}"):
                into.open[entry_id.decode()] = content
        elif kind == b"C":
            into.closed = True
    into.last_sign = datetime.fromtimestamp(path.stat().st_mtime, UTC)


def _write_all(file: FileIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[file.write(view) :]


def _delete(path: Path) -> None:
    for wait in (0, 0.05, 0.2):
        time.sleep(wait)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            # On Windows another program, such as a virus scanner, can hold the file.
            continue
        return
    logger.warning("An old file of the log could not be deleted. The next start tries again.")


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)
