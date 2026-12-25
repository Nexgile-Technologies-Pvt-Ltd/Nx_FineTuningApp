"""The bundle: a folder with everything, and a signed list of what is in it.

| Path | What |
| --- | --- |
| `bundle.json`, `bundle.json.sig` | the list: each file with its size and SHA-256, and what it is |
| `images/` | all images, as an OCI image layout. One of them brings the models and the add-on packs |
| `chart/` | the Helm chart |
| `licences/` | the licences of everything |
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import signature

SCHEMA = "nx.bundle/v1"
LIST = "bundle.json"
SIGNATURE = "bundle.json.sig"
BLOCK = 4 * 1024 * 1024

Progress = Callable[[str, int, int], None]
"""What is going on, how many bytes are done, and how many there are."""


def silent(what: str, done: int, total: int) -> None:
    """Tell nobody."""


class BundleError(Exception):
    """The bundle cannot be used. The text says why, and what to do."""


@dataclass(frozen=True)
class Entry:
    """One file of the bundle."""

    path: str
    size: int
    sha256: str
    about: str = ""
    """What it is, when its name does not say it."""

    @property
    def name(self) -> str:
        """The name for a message."""
        return f"“{self.path}”" + (f" ({self.about})" if self.about else "")


@dataclass(frozen=True)
class Bundle:
    """A bundle whose list was signed with a key that we trust."""

    folder: Path
    version: str
    key: str | None
    """None for a test build, which nobody signed."""
    files: tuple[Entry, ...]
    data: Mapping[str, Any] = field(repr=False, default_factory=dict)

    @property
    def size(self) -> int:
        """All bytes."""
        return sum(entry.size for entry in self.files)


def safe(path: str) -> bool:
    """Return whether a path stays inside its folder, on every system."""
    parts = PurePosixPath(path).parts
    return bool(parts) and not (
        path.startswith("/") or "\\" in path or ":" in path or ".." in parts or "." in parts
    )


def digest_of(file: Path, told: Callable[[int], None] = lambda _size: None) -> str:
    """Read a whole file, and return its SHA-256."""
    found = hashlib.sha256()
    with file.open("rb") as stream:
        while block := stream.read(BLOCK):
            found.update(block)
            told(len(block))
    return found.hexdigest()


def open_bundle(folder: Path, keys: Mapping[str, str], *, allow_test: bool = False) -> Bundle:
    """Check the signature of the list, and read it."""
    try:
        content = (folder / LIST).read_bytes()
    except OSError as error:
        raise BundleError(
            f"There is no bundle in {folder}: {LIST} cannot be read ({error.strerror})."
        ) from None
    key = None
    if (folder / SIGNATURE).exists():
        try:
            key = signature.check(content, (folder / SIGNATURE).read_bytes(), keys)
        except signature.SignatureError as error:
            raise BundleError(f"Do not use this bundle. {error}") from None
    try:
        data = json.loads(content)
        if data["schema"] != SCHEMA:
            raise BundleError(
                f"This tool does not know the format {data['schema']}. Take the one of this bundle."
            )
        files = tuple(
            Entry(str(it["path"]), int(it["size"]), str(it["sha256"]), str(it.get("about", "")))
            for it in data["files"]
        )
        version, is_test = str(data["version"]), bool(data["test_build"])
    except (ValueError, KeyError, TypeError):
        raise BundleError(f"{LIST} has another form than expected.") from None
    if key is None and not (is_test and allow_test):
        raise BundleError(
            "Do not use this bundle. Its list is not signed."
            + (
                " It is a test build: add --allow-test-build if that is what you want."
                if is_test
                else ""
            )
        )
    if not all(safe(entry.path) for entry in files):
        raise BundleError("Do not use this bundle. Its list names files outside of its folder.")
    return Bundle(folder, version, key, files, data)


def verify(bundle: Bundle, progress: Progress = silent) -> None:
    """Read every file and compare it with the list. Raises BundleError, which names all files that are wrong."""
    wrong = [f"{name} does not belong to this bundle. Remove it." for name in _strangers(bundle)]
    done = 0

    def told(size: int) -> None:
        nonlocal done
        done += size
        progress("Checking the files", done, bundle.size)

    for entry in bundle.files:
        file = bundle.folder / entry.path
        if not file.is_file():
            wrong.append(f"{entry.name} is missing. Copy it again.")
        elif file.stat().st_size != entry.size or digest_of(file, told) != entry.sha256:
            wrong.append(f"{entry.name} is not the file that was packed. Copy it again.")
    if wrong:
        raise BundleError("Do not use this bundle.\n" + "\n".join(wrong))


def _strangers(bundle: Bundle) -> Iterator[str]:
    known = {LIST, SIGNATURE, *(entry.path for entry in bundle.files)}
    for file in sorted(bundle.folder.rglob("*")):
        name = file.relative_to(bundle.folder).as_posix()
        if file.is_symlink():
            yield f"“{name}” is a link and"
        elif not file.is_dir() and name not in known:
            yield f"“{name}”"
