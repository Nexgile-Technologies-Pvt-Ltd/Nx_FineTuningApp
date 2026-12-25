"""Reads files out of ZIP and TAR archives, with limits against archive bombs.

Sizes are counted while unpacking. The sizes that an archive claims for itself
are checked first, because that is quick, but they are never trusted.
Nothing is ever unpacked to a path that the archive chose.
"""

from __future__ import annotations

import errno
import stat
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import IO, BinaryIO, cast

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import ReadStream
from nx_engine.modules.sources.filetypes import GZIP, TAR, ZIP, Detected, detect
from nx_engine.modules.sources.problems import Problem

_BLOCK = 1024 * 1024
_SPOOL_BYTES = 64 * 1024 * 1024
_ZIP_ENCRYPTED = 0x1
_SYSTEM_FOLDERS = frozenset(
    {
        "__macosx", "$recycle.bin", "system volume information", "dfsrprivate", "lost+found",
        "#recycle", "#snapshot", "@eadir",  # Synology
        "@recycle", "@recently-snapshot",  # QNAP
        "~snapshot",  # NetApp
    }
)  # fmt: skip
_BROKEN = (
    zipfile.BadZipFile,
    tarfile.TarError,
    zlib.error,
    EOFError,
    NotImplementedError,
    OSError,
    ValueError,
)


@dataclass(frozen=True, slots=True)
class ArchiveLimits:
    """Starting values that we chose ourselves (proposed)."""

    depth: int = 3
    """An archive in an archive in an archive is still read."""
    files: int = 10_000
    total_bytes: int = 2 * 1000**3
    file_bytes: int = 500 * 1000**2


@dataclass(slots=True)
class _Budget:
    files: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class ArchiveMember:
    """A file inside an archive, or the reason why one was not read."""

    path: str
    """Inside the outermost archive, for example ``inner.zip/letters/a.pdf``."""
    size: int | None
    modified_at: datetime | None
    problem: Problem | None = None
    detected: Detected | None = None
    file: BinaryIO | None = field(default=None, repr=False)
    """The content, only until the next member is asked for."""


class _LimitReachedError(Exception):
    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.message)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class _Entry:
    path: str
    size: int
    modified_at: datetime | None
    problem: Problem | None
    open: Callable[[], AbstractContextManager[ReadStream]]


def read_archive(
    file: BinaryIO, media_type: str, limits: ArchiveLimits | None = None
) -> Iterator[ArchiveMember]:
    """Yields every file, including those in archives inside this one.

    A member with an empty ``path`` and a problem is about the archive itself.
    """
    chosen = limits or ArchiveLimits()
    budget = _Budget(chosen.files, chosen.total_bytes)
    try:
        yield from _read(file, media_type, chosen, budget, prefix="", depth=1)
    except _LimitReachedError as stop:
        yield ArchiveMember("", None, None, stop.problem)


def _read(
    file: BinaryIO,
    media_type: str,
    limits: ArchiveLimits,
    budget: _Budget,
    prefix: str,
    depth: int,
) -> Iterator[ArchiveMember]:
    try:
        for entry in _entries(file, media_type, limits, budget):
            path = prefix + entry.path
            if entry.problem is not None:
                yield ArchiveMember(path, entry.size, entry.modified_at, entry.problem)
                continue
            budget.files -= 1
            if budget.files < 0:
                raise _LimitReachedError(
                    problems.archive_limit(f"it holds more than {limits.files:,} files")
                )
            yield from _read_entry(entry, path, limits, budget, depth)
    except _BROKEN as error:
        _raise_if_disk_full(error)
        yield ArchiveMember(
            prefix.rstrip("/"),
            None,
            None,
            problems.damaged("The archive is damaged, so not all of its files were read."),
        )


def _read_entry(
    entry: _Entry, path: str, limits: ArchiveLimits, budget: _Budget, depth: int
) -> Iterator[ArchiveMember]:
    with tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES) as spool:
        size = 0
        try:
            with entry.open() as stream:
                while block := stream.read(_BLOCK):
                    size += len(block)
                    budget.total_bytes -= len(block)
                    if budget.total_bytes < 0:
                        raise _LimitReachedError(_too_big(limits))
                    if size > limits.file_bytes:
                        break
                    spool.write(block)
        except _BROKEN as error:
            _raise_if_disk_full(error)
            problem = problems.damaged("The archive is damaged at this file.")
            yield ArchiveMember(path, entry.size, entry.modified_at, problem)
            return
        if size > limits.file_bytes:
            problem = problems.too_large(max(size, entry.size), limits.file_bytes)
            yield ArchiveMember(path, entry.size, entry.modified_at, problem)
            return
        content = cast(BinaryIO, spool)
        detected = detect(content, path)
        content.seek(0)
        if not detected.is_archive:
            yield ArchiveMember(
                path, size, entry.modified_at, detected.problem, detected, file=content
            )
        elif depth >= limits.depth:
            problem = problems.archive_limit(f"archives are nested more than {limits.depth} deep")
            yield ArchiveMember(path, size, entry.modified_at, problem, detected)
        else:
            yield from _read(
                content, detected.media_type, limits, budget, prefix=path + "/", depth=depth + 1
            )


def _entries(
    file: BinaryIO, media_type: str, limits: ArchiveLimits, budget: _Budget
) -> Iterator[_Entry]:
    file.seek(0)
    if media_type == ZIP:
        yield from _zip_entries(file, limits, budget)
    elif media_type in (TAR, GZIP):
        yield from _tar_entries(file, limits)
    else:
        raise ValueError(f"{media_type} is not an archive")


def _zip_entries(file: BinaryIO, limits: ArchiveLimits, budget: _Budget) -> Iterator[_Entry]:
    with zipfile.ZipFile(file) as archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > budget.files:
            raise _LimitReachedError(
                problems.archive_limit(f"it holds more than {limits.files:,} files")
            )
        if sum(info.file_size for info in infos) > budget.total_bytes:
            raise _LimitReachedError(_too_big(limits))
        for info in infos:
            path = clean_path(info.filename)
            problem = _name_problem(path)
            if stat.S_ISLNK(info.external_attr >> 16):
                problem = problems.link("another file")
            elif problem is None and info.flag_bits & _ZIP_ENCRYPTED:
                problem = problems.password()
            yield _Entry(
                path,
                info.file_size,
                _zip_time(info),
                problem,
                lambda info=info: archive.open(info),  # type: ignore[misc]
            )


def _tar_entries(file: BinaryIO, limits: ArchiveLimits) -> Iterator[_Entry]:
    try:
        archive = tarfile.open(fileobj=file, mode="r:*")  # noqa: SIM115 - closed below
    except tarfile.ReadError:
        raise _LimitReachedError(
            problems.unsupported("compressed file that is not a TAR archive", "Unpack it.")
        ) from None
    claimed = 0
    with archive:
        for info in archive:
            if info.isdir():
                continue
            # Going to the next entry unpacks this one, even when nobody reads it.
            claimed += info.size
            if claimed > limits.total_bytes:
                raise _LimitReachedError(_too_big(limits))
            path = clean_path(info.name)
            problem = _name_problem(path)
            if info.issym() or info.islnk():
                problem = problems.link(info.linkname)
            elif not info.isfile():
                problem = problems.not_a_file()
            yield _Entry(
                path,
                info.size,
                _utc(info.mtime),
                problem,
                lambda info=info: cast(IO[bytes], archive.extractfile(info)),  # type: ignore[misc]
            )


def clean_path(path: str) -> str:
    """A path for people to read. ``..``, drive letters and roots are dropped."""
    parts = path.replace("\\", "/").split("/")
    return "/".join(part for part in parts if part not in ("", ".", "..") and part[1:] != ":")


def is_system_name(name: str) -> bool:
    """Files that programs leave behind, which nobody wrote as a document."""
    lower = name.lower()
    return (
        name.startswith((".", "~$"))
        or lower in {"thumbs.db", "desktop.ini", "icon\r"}
        or lower.endswith((".tmp", ".part", ".crdownload"))
    )


def is_system_folder(name: str) -> bool:
    """Folders of the computer or the file server itself. Many hold deleted files, or a copy of
    everything as it was on each of the last days."""
    return name.startswith(".") or name.lower() in _SYSTEM_FOLDERS


def _name_problem(path: str) -> Problem | None:
    parts = path.split("/")
    if parts[0] == "__MACOSX" or is_system_name(parts[-1]):
        return problems.system_file()
    return None


def _too_big(limits: ArchiveLimits) -> Problem:
    size = problems.readable_size(limits.total_bytes)
    return problems.archive_limit(f"its files together have more than {size}")


def _raise_if_disk_full(error: Exception) -> None:
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
        raise error


def _zip_time(info: zipfile.ZipInfo) -> datetime | None:
    try:
        # ZIP stores local time without a zone, so this is a hint and nothing more.
        return datetime(*info.date_time, tzinfo=UTC)
    except ValueError:
        return None


def _utc(seconds: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (ValueError, OverflowError, OSError):
        return None
