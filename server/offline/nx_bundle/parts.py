"""Cuts a bundle into parts that fit on a disk or through a transfer, and puts them together again."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, BinaryIO

from .bundle import BLOCK, LIST, SIGNATURE, Bundle, BundleError, Progress, digest_of, safe, silent

SCHEMA = "nx.bundle-parts/v1"
PARTS = "parts.json"


class _Cutter(io.RawIOBase):
    """Takes a stream of bytes, and writes them into files of one size."""

    def __init__(self, folder: Path, name: str, size: int) -> None:
        self._folder, self._name, self._size = folder, name, size
        self._file: BinaryIO | None = None
        self._left = 0
        self._digest = hashlib.sha256()
        self.parts: list[dict[str, Any]] = []

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        view = memoryview(data)
        while view:
            if not self._left:
                self._next()
            block, view = view[: self._left], view[self._left :]
            assert self._file
            self._file.write(block)
            self._digest.update(block)
            self._left -= len(block)
        return len(data)

    def _next(self) -> None:
        self.finish()
        name = f"{self._name}.{len(self.parts) + 1:03}"
        self._file = (self._folder / name).open("wb")
        self._left, self._digest = self._size, hashlib.sha256()
        self.parts.append({"name": name})

    def finish(self) -> None:
        """End the part that is open."""
        if self._file:
            size = self._file.tell()
            self._file.close()
            self._file = None
            self.parts[-1].update(size=size, sha256=self._digest.hexdigest())


class _Joiner(io.RawIOBase):
    """Reads files one after the other, as if they were one."""

    def __init__(self, files: Sequence[Path]) -> None:
        self._files = list(files)
        self._open: BinaryIO | None = None

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        while True:
            if self._open is None:
                if not self._files:
                    return b""
                self._open = self._files.pop(0).open("rb")
            if block := self._open.read(size):
                return block
            self._open.close()
            self._open = None


def split(bundle: Bundle, target: Path, size: int, progress: Progress = silent) -> list[Path]:
    """Write the parts, and a list with their digests."""
    if size < 1024 * 1024:
        raise BundleError("A part needs at least 1 MB.")
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise BundleError(f"{target} is not empty. Name a new folder for the parts.")
    needed, free = bundle.size, shutil.disk_usage(target).free
    if needed > free:
        raise BundleError(
            f"The parts need {needed / 1e9:.1f} GB, and {target} has {free / 1e9:.1f} GB left."
        )
    cutter = _Cutter(target, f"nx-bundle-{bundle.version}", size)
    names = [LIST, SIGNATURE, *(entry.path for entry in bundle.files)]
    done = 0
    with tarfile.open(
        mode="w|", fileobj=cutter, bufsize=BLOCK, format=tarfile.PAX_FORMAT
    ) as archive:
        for name in names:
            file = bundle.folder / name
            if not file.exists() and name == SIGNATURE:
                continue  # a test build
            info = tarfile.TarInfo(name)
            info.size = file.stat().st_size
            with file.open("rb") as content:
                archive.addfile(info, content)
            done += info.size
            progress("Writing the parts", done, bundle.size)
    cutter.finish()
    text = json.dumps(
        {"schema": SCHEMA, "version": bundle.version, "parts": cutter.parts}, indent=2
    )
    (target / PARTS).write_text(text + "\n", encoding="utf-8")
    return [target / part["name"] for part in cutter.parts]


def join(folders: Sequence[Path], target: Path, progress: Progress = silent) -> None:
    """Check every part, then write the bundle. Raises BundleError, which names all parts that are wrong.

    The digests of the parts find a transfer that went wrong. Whether the content is ours is what the signature
    of the bundle says, so `verify` comes after this."""
    lists = [folder / PARTS for folder in folders if (folder / PARTS).is_file()]
    if not lists:
        raise BundleError(f"{PARTS} is missing. It belongs to the parts.")
    try:
        data = json.loads(lists[0].read_text(encoding="utf-8"))
        parts = [(str(it["name"]), int(it["size"]), str(it["sha256"])) for it in data["parts"]]
        if data["schema"] != SCHEMA or not all(safe(name) for name, _, _ in parts):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise BundleError(f"{PARTS} is damaged. Copy it again.") from None
    if target.exists() and any(target.iterdir()):
        raise BundleError(f"{target} is not empty. Name a new folder for the bundle.")
    total = sum(size for _, size, _ in parts)
    files, wrong, done = [], [], 0

    def told(size: int) -> None:
        nonlocal done
        done += size
        progress("Checking the parts", done, total)

    for name, size, digest in parts:
        file = next((folder / name for folder in folders if (folder / name).is_file()), None)
        if file is None:
            wrong.append(f"“{name}” is missing.")
        elif file.stat().st_size != size or digest_of(file, told) != digest:
            wrong.append(f"“{name}” is damaged.")
        else:
            files.append(file)
    if wrong:
        raise BundleError(
            f"{len(wrong)} of {len(parts)} parts cannot be used. Copy them again:\n"
            + "\n".join(wrong)
        )
    target.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(target).free
    if total > free:
        raise BundleError(
            f"The bundle needs {total / 1e9:.1f} GB, and {target} has {free / 1e9:.1f} GB left."
        )
    done = 0
    with tarfile.open(mode="r|", fileobj=_Joiner(files), bufsize=BLOCK) as archive:
        for info in archive:
            if not info.isfile() or not safe(info.name):
                raise BundleError(f"“{info.name}” does not belong into a bundle.")
            place = target / info.name
            place.parent.mkdir(parents=True, exist_ok=True)
            content = archive.extractfile(info)
            assert content
            with place.open("wb") as written:
                shutil.copyfileobj(content, written, BLOCK)
            done += info.size
            progress("Writing the bundle", done, total)
