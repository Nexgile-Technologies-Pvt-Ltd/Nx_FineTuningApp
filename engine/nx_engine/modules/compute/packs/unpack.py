"""Unpacks the parts into one folder. No archive can write outside of it."""

from __future__ import annotations

import os
import tarfile
import zipfile
from collections.abc import Collection, Iterator
from pathlib import Path, PurePosixPath
from shutil import copyfileobj
from typing import IO

from nx_engine.contracts.compute import PackError
from nx_engine.modules.compute.packs.files import native, patiently
from nx_engine.modules.compute.packs.manifest import Manifest, Part, safe_relative


def unpack(
    manifest: Manifest, part: Part, source: Path, root: Path, *, wanted: Collection[str] = ()
) -> list[str]:
    """Write the files of one part below `root` and return their paths inside the pack.

    With `wanted`, only these files are written. "Repair" uses that.
    """
    written = []
    for name, stream, executable in _entries(part, source):
        target = _place(manifest, part, name)
        if target is None or (wanted and target not in wanted):
            continue
        _write(root / target, stream, executable)
        written.append(target)
    return written


def _entries(part: Part, source: Path) -> Iterator[tuple[str, IO[bytes], bool]]:
    try:
        if part.format == "file":
            with open(native(source), "rb") as file:
                yield PurePosixPath(part.name).name, file, True
        elif part.format == "tar":
            yield from _tar_entries(source)
        else:
            yield from _zip_entries(source)
    except (tarfile.TarError, zipfile.BadZipFile, EOFError) as error:
        raise PackError(f"“{part.name}” cannot be unpacked ({error}).") from None


def _zip_entries(source: Path) -> Iterator[tuple[str, IO[bytes], bool]]:
    with zipfile.ZipFile(native(source)) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            mode = entry.external_attr >> 16
            if mode and (mode & 0o170000) == 0o120000:
                raise PackError(f"The archive holds a link, which is not allowed: {entry.filename}")
            with archive.open(entry) as stream:
                yield entry.filename, stream, bool(mode & 0o111)


def _tar_entries(source: Path) -> Iterator[tuple[str, IO[bytes], bool]]:
    """Links are written as copies, so that the pack also works where links are not allowed."""
    with tarfile.open(native(source)) as archive:
        for entry in archive:
            if not (entry.isfile() or entry.issym() or entry.islnk()):
                continue
            try:
                stream = archive.extractfile(entry)
            except KeyError:
                stream = None
            if stream is None:
                continue  # A link to a folder, or to nothing.
            with stream:
                yield entry.name, stream, bool(entry.mode & 0o111)


def _place(manifest: Manifest, part: Part, name: str) -> str | None:
    """Where a file goes inside the pack. None when it is not needed."""
    try:
        path = PurePosixPath(safe_relative(name.removeprefix("./")))
    except ValueError:
        raise PackError(
            f"“{part.name}” tries to write outside its folder, so it was refused."
        ) from None
    if part.format == "wheel":
        return _wheel_place(manifest, path)
    if len(path.parts) <= part.strip:
        return None
    inner = PurePosixPath(*path.parts[part.strip :])
    if part.only and not any(inner.is_relative_to(folder) for folder in part.only):
        return None
    return str(PurePosixPath(part.to) / inner) if part.to else str(inner)


def _wheel_place(manifest: Manifest, path: PurePosixPath) -> str | None:
    """The layout from the packaging documentation, "Binary distribution format"."""
    site, prefix = PurePosixPath(manifest.site or ""), PurePosixPath(manifest.prefix or "")
    if not path.parts[0].endswith(".data"):
        return str(site / path)
    if len(path.parts) < 3:
        return None
    kind, inner = path.parts[1], PurePosixPath(*path.parts[2:])
    if kind in ("purelib", "platlib"):
        return str(site / inner)
    if kind == "data":
        return str(prefix / inner)
    return None  # Scripts and headers. Programs are started with `python -m`.


def _write(target: Path, stream: IO[bytes], executable: bool) -> None:
    text = native(target)
    os.makedirs(os.path.dirname(text), exist_ok=True)

    def write() -> None:
        with open(text, "wb") as file:
            copyfileobj(stream, file, 1024 * 1024)

    if os.path.lexists(text):
        patiently(lambda: os.remove(text))
    write()
    os.chmod(text, 0o755 if executable else 0o644)
