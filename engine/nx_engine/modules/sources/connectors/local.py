"""A folder on this computer, or on a drive that is mounted here."""

from __future__ import annotations

import errno
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from urllib.parse import quote_from_bytes, unquote_to_bytes

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.archives import is_system_name
from nx_engine.modules.sources.connectors.base import (
    ConnectionProblemError,
    ItemChangedError,
    ItemProblemError,
    ReadStream,
    Scan,
    SourceItem,
)
from nx_engine.modules.sources.problems import Problem

# Windows marks a OneDrive file that is only online with one of these. See
# https://learn.microsoft.com/en-us/windows/win32/fileio/file-attribute-constants
_ATTRIBUTE_OFFLINE = 0x1000
_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_WINDOWS_ONLINE_ONLY = (
    _ATTRIBUTE_OFFLINE | _ATTRIBUTE_RECALL_ON_OPEN | _ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
# macOS marks a file whose content is only in iCloud with SF_DATALESS. See
# https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/stat.h
_MACOS_DATALESS = 0x40000000
_WINDOWS_IN_USE = (32, 33)
_SYSTEM_FOLDERS = frozenset({"$recycle.bin", "system volume information", "__macosx"})
_RAW_PREFIX = "raw:"


class LocalFolderConnector:
    """Lists and reads a folder. It opens files for reading and does nothing else."""

    kind: ClassVar[str] = "local_folder"

    def __init__(self, folder: str | Path, *, download_online_files: bool = False) -> None:
        self._folder = Path(folder)
        self._download_online_files = download_online_files

    def check(self) -> None:
        root = self._root()
        try:
            with os.scandir(root) as entries:
                next(iter(entries), None)
        except PermissionError:
            raise ConnectionProblemError(
                f"The app is not allowed to open the folder {self._folder}.",
                "Allow access to the folder in the settings of your computer, then try again.",
                code="no_permission",
            ) from None

    def list_items(self) -> Iterator[SourceItem]:
        # Links are never followed. Every real file below the folder is found at its
        # own place, so a loop is impossible and each file is read once.
        root = self._root()
        waiting: list[tuple[str, str]] = [(str(root), "")]
        visited: set[tuple[int, int]] = set()
        while waiting:
            folder, prefix = waiting.pop()
            try:
                info = os.stat(folder)  # noqa: PTH116
                # The same folder can be mounted twice without being a link.
                if info.st_ino and (info.st_dev, info.st_ino) in visited:
                    continue
                visited.add((info.st_dev, info.st_ino))
                with os.scandir(folder) as found:
                    entries = sorted(found, key=lambda entry: entry.name)
            except OSError as error:
                if not prefix:
                    raise self._lost() from error
                problem = problems.no_permission("open this folder")
                yield SourceItem(id=encode_id(prefix), path=readable(prefix), problem=problem)
                continue
            folders = []
            for entry in entries:
                path = f"{prefix}/{entry.name}" if prefix else entry.name
                if self._is_folder(entry):
                    if entry.name.lower() in _SYSTEM_FOLDERS or entry.name.startswith("."):
                        yield self._skipped(path, problems.system_file())
                    elif self._is_online_only(entry):
                        yield self._skipped(path, problems.online_only())
                    else:
                        folders.append((entry.path, path))
                else:
                    item = self._describe(entry, path, root)
                    if item is not None:
                        yield item
            waiting.extend(reversed(folders))

    def list_changes(self, marker: str | None) -> Scan:
        """Looking at names, sizes and dates is quick, so this always lists everything."""
        return Scan(self.list_items(), full=True)

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        path = self._real_path(item)
        try:
            return self._from_stat(item.path, item.id, os.lstat(path))
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as error:
            raise ItemProblemError(_problem_for(error)) from error

    @contextmanager
    def open_item(self, item: SourceItem) -> Iterator[ReadStream]:
        path = self._real_path(item)
        try:
            before = os.lstat(path)
            if not stat.S_ISREG(before.st_mode):
                # It was a file when it was listed. Opening a pipe would wait forever.
                raise ItemChangedError(item.path)
            with open(path, "rb") as file:  # noqa: PTH123
                opened = os.fstat(file.fileno())
                yield file
                after = os.fstat(file.fileno())
            now = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError) as error:
            raise ItemProblemError(problems.gone()) from error
        except OSError as error:
            if error.errno in (errno.ENOSPC, errno.EDQUOT):
                raise
            raise ItemProblemError(_problem_for(error)) from error
        states = {_state(info) for info in (before, opened, after, now)}
        if len(states) > 1 or (item.version is not None and item.version != _version(now)):
            raise ItemChangedError(item.path)

    def close(self) -> None:
        """Nothing stays open between the calls."""

    # Inside

    def _root(self) -> Path:
        try:
            root = self._folder.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise self._lost() from error
        if not root.is_dir():
            raise ConnectionProblemError(
                f"{self._folder} is a file, not a folder.",
                "Choose a folder, or add the file as an upload.",
                code="not_a_folder",
            )
        return _long_path(root)

    def _lost(self) -> ConnectionProblemError:
        return ConnectionProblemError(
            f"The folder {self._folder} cannot be found.",
            "Check whether its drive is connected, or choose the folder again.",
            code="folder_not_found",
        )

    def _real_path(self, item: SourceItem) -> str:
        parts = decode_id(item.id).split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ItemProblemError(problems.gone())
        return os.path.join(self._root(), *parts)  # noqa: PTH118 - keeps undecodable names

    @staticmethod
    def _is_folder(entry: os.DirEntry[str]) -> bool:
        try:
            return entry.is_dir(follow_symlinks=False) and not entry.is_junction()
        except OSError:
            return False

    def _describe(self, entry: os.DirEntry[str], path: str, root: Path) -> SourceItem | None:
        try:
            info = entry.stat(follow_symlinks=False)
            if sys.platform == "win32":
                # A directory listing on Windows can hold an old size and has no file ID.
                info = os.lstat(entry.path)
        except FileNotFoundError:
            return None
        except OSError as error:
            return self._skipped(path, _problem_for(error))
        if entry.is_symlink() or entry.is_junction():
            return self._skipped(path, self._link_problem(entry, root))
        return self._from_stat(readable(path), encode_id(path), info)

    def _from_stat(self, path: str, item_id: str, info: os.stat_result) -> SourceItem:
        name = path.rpartition("/")[2]
        problem: Problem | None = None
        if not stat.S_ISREG(info.st_mode):
            problem = problems.not_a_file()
        elif name.startswith(".") and name.endswith(".icloud"):
            # Older versions of macOS leave ".name.pdf.icloud" in place of the file.
            problem = problems.online_only()
        elif is_system_name(name):
            problem = problems.system_file()
        elif not self._download_online_files and _is_dataless(info):
            problem = problems.online_only()
        elif info.st_size == 0:
            problem = problems.empty()
        return SourceItem(
            id=item_id,
            path=path,
            size=info.st_size,
            version=_version(info),
            created_at=_created(info),
            modified_at=_utc(info.st_mtime),
            problem=problem,
        )

    def _is_online_only(self, entry: os.DirEntry[str]) -> bool:
        """Even looking into an online-only folder would make macOS download its list."""
        if self._download_online_files or sys.platform == "win32":
            return False
        try:
            return _is_dataless(entry.stat(follow_symlinks=False))
        except OSError:
            return False

    @staticmethod
    def _skipped(path: str, problem: Problem) -> SourceItem:
        return SourceItem(id=encode_id(path), path=readable(path), problem=problem)

    @staticmethod
    def _link_problem(entry: os.DirEntry[str], root: Path) -> Problem:
        try:
            target = Path(entry.path).resolve(strict=True)
        except (OSError, RuntimeError):
            return problems.link_broken()
        inside = Path(os.path.realpath(root))
        if target == inside:
            return problems.link("the chosen folder")
        if inside in target.parents:
            return problems.link(readable(target.relative_to(inside).as_posix()))
        return problems.link_outside()


def encode_id(path: str) -> str:
    """A path as text that every database can store.

    Linux allows names that are not valid text. Those are stored as escaped bytes,
    so that the file can still be opened.
    """
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return _RAW_PREFIX + quote_from_bytes(os.fsencode(path))
    return _RAW_PREFIX + quote_from_bytes(path.encode()) if path.startswith(_RAW_PREFIX) else path


def decode_id(item_id: str) -> str:
    if item_id.startswith(_RAW_PREFIX):
        return os.fsdecode(unquote_to_bytes(item_id.removeprefix(_RAW_PREFIX)))
    return item_id


def readable(path: str) -> str:
    """The path for people. An invalid character is shown as a replacement mark."""
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _long_path(path: Path) -> Path:
    r"""Windows allows more than 260 characters only after ``\\?\``. See
    https://learn.microsoft.com/en-us/windows/win32/fileio/maximum-file-path-limitation
    """
    text = str(path)
    if sys.platform != "win32" or text.startswith("\\\\?\\"):
        return path
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


def _is_dataless(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    flags = getattr(info, "st_flags", 0) if sys.platform == "darwin" else 0
    return bool(attributes & _WINDOWS_ONLINE_ONLY or flags & _MACOS_DATALESS)


def _state(info: os.stat_result) -> tuple[int, int]:
    return info.st_size, info.st_mtime_ns


def _version(info: os.stat_result) -> str:
    return f"{info.st_size}-{info.st_mtime_ns}"


def _created(info: os.stat_result) -> datetime | None:
    # Linux has no birth time in Python 3.12, and its st_ctime means something else.
    seconds = getattr(info, "st_birthtime", None)
    return _utc(seconds) if seconds else None


def _utc(seconds: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _problem_for(error: OSError) -> Problem:
    if getattr(error, "winerror", None) in _WINDOWS_IN_USE or error.errno in (
        errno.EBUSY,
        errno.ETXTBSY,
        errno.EAGAIN,
    ):
        return problems.locked()
    if isinstance(error, PermissionError):
        return problems.no_permission()
    return problems.damaged("The computer reported an error while reading the file.")
