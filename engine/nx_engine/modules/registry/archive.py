"""One ZIP file: written while it is sent, and read back with every check.

The list of the content, ``export.json``, comes last, and a ZIP file has its own directory at
the end. A file that was cut off has neither, so it can never pass as a complete export.
"""

from __future__ import annotations

import hashlib
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, cast

from nx_engine.contracts.registry import NotAnExportError, RegistryError
from nx_engine.modules.registry.ports import is_plain_path

LIST_NAME = "export.json"
MAX_LIST_BYTES = 50_000_000
_BLOCK = 1024 * 1024
_ZIP64_FROM = 2**31 - 1
_PACKED = (".safetensors", ".parquet")
"""These do not get smaller, so they are stored as they are."""


class ExportChangedError(RegistryError):
    code = "registry.export_changed"
    status = 409
    next_step = "Check the files of the version, then make the export again."


@dataclass(frozen=True, slots=True)
class Entry:
    path: str
    """Below the folder of the export, with “/” on every system."""
    digest: str
    size_bytes: int
    open: Callable[[], BinaryIO]


class _Sink:
    """Collects what the ZIP writer produces, until it is sent."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


def zip_stream(entries: Sequence[Entry], at: datetime) -> Iterator[bytes]:
    """Yields the ZIP file. Every file is compared with its digest while it is read. When one
    does not fit, the stream breaks before the directory is written."""
    sink = _Sink()
    archive = zipfile.ZipFile(cast(BinaryIO, sink), "w", allowZip64=True)
    for entry in entries:
        info = zipfile.ZipInfo(entry.path, at.timetuple()[:6])
        info.external_attr = 0o100644 << 16
        info.compress_type = (
            zipfile.ZIP_STORED if entry.path.endswith(_PACKED) else zipfile.ZIP_DEFLATED
        )
        digest, size = hashlib.sha256(), 0
        large = entry.size_bytes >= _ZIP64_FROM
        with entry.open() as source, archive.open(info, "w", force_zip64=large) as target:
            while block := source.read(_BLOCK):
                digest.update(block)
                size += len(block)
                target.write(block)
                yield sink.take()
        if (digest.hexdigest(), size) != (entry.digest, entry.size_bytes):
            raise ExportChangedError(f"The file “{entry.path}” changed on the disk.")
        yield sink.take()
    archive.close()
    yield sink.take()


class Archive:
    """An export from outside. Nothing in it is trusted before it was compared with the list."""

    def __init__(self, file: Path | BinaryIO) -> None:
        """Whoever gives an open file closes it afterwards."""
        try:
            self._zip = zipfile.ZipFile(file)
        except (zipfile.BadZipFile, OSError, ValueError) as error:
            raise NotAnExportError("This is not a complete ZIP file.") from error
        self._infos = {info.filename: info for info in self._zip.infolist()}
        if len(self._infos) != len(self._zip.infolist()):
            self.close()
            raise NotAnExportError("This file holds two files with the same name.")

    def __enter__(self) -> Archive:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._zip.close()

    def read_list(self) -> bytes:
        info = self._infos.get(LIST_NAME)
        if info is None:
            raise NotAnExportError(
                f"The file “{LIST_NAME}” is missing, so this is not an export of a model version.",
                next_step="Choose the ZIP file that the app made.",
            )
        if info.file_size > MAX_LIST_BYTES:
            raise NotAnExportError("The list of the content is far too long.")
        try:
            with self._zip.open(info) as stream:
                return stream.read(MAX_LIST_BYTES)
        except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, ValueError) as error:
            raise NotAnExportError("The list of the content cannot be read.") from error

    def require(self, path: str, size_bytes: int) -> None:
        """The file is there with the size of the list. A name never leaves the folder."""
        if not is_plain_path(path):
            raise NotAnExportError(f"The name “{path[:200]}” is not allowed in an export.")
        info = self._infos.get(path)
        if info is None or info.file_size != size_bytes:
            raise NotAnExportError(f"The file “{path}” is missing, or it is cut off.")

    def extract(self, path: str, digest: str, size_bytes: int, target: Path) -> None:
        """Writes one file, and refuses it when its content is not the one of the list."""
        self.require(path, size_bytes)
        found, size = hashlib.sha256(), 0
        try:
            with self._zip.open(self._infos[path]) as source, target.open("xb") as out:
                while block := source.read(_BLOCK):
                    size += len(block)
                    if size > size_bytes:
                        break
                    found.update(block)
                    out.write(block)
        # A cipher raises a ValueError for a file that was changed on the disk.
        except (
            zipfile.BadZipFile,
            EOFError,
            RuntimeError,
            NotImplementedError,
            ValueError,
        ) as error:
            raise NotAnExportError(f"The file “{path}” cannot be read.") from error
        if size != size_bytes or found.hexdigest() != digest:
            raise NotAnExportError(f"The file “{path}” is not the one that was exported.")
