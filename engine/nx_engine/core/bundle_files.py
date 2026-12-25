"""Base models and add-on packs that came with the bundle for a network without internet (E02.4).

An image of the bundle has them in a folder, with a list. Before the engine starts, its pod copies them to the
volume of the server. There an admin adds them to the catalogue and to the packs. Then nobody needs the image any
more: the copy goes away when `offline.image` is empty at the next start.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .errors import StorageError

FOLDER: Final = "bundle"
CONTENTS: Final = "contents.json"
_BLOCK = 4 * 1024 * 1024


class BundleFileError(StorageError):
    """The image with the models cannot be used."""

    code = "core.bundle_damaged"
    title = "The models of the bundle could not be copied"


@dataclass(frozen=True, slots=True)
class BundleModel:
    """A model, with the folder to load it from."""

    id: str
    role: str
    folder: Path


@dataclass(frozen=True, slots=True)
class BundlePack:
    """An add-on pack, with the file to install it from."""

    kind: str
    file: Path


@dataclass(frozen=True, slots=True)
class Contents:
    """What the bundle brought."""

    models: tuple[BundleModel, ...] = ()
    packs: tuple[BundlePack, ...] = ()


def _list(folder: Path) -> dict[str, Any]:
    try:
        found: dict[str, Any] = json.loads((folder / CONTENTS).read_text(encoding="utf-8"))
        return found
    except (OSError, ValueError) as error:
        raise BundleFileError(
            f"{folder / CONTENTS} cannot be read.",
            next_step="Check `offline.image` in the values of the Helm chart.",
        ) from error


def bring(source: Path, data_dir: Path) -> int:
    """Copy the files to the volume, and compare each one with its digest. Returns how many were copied.

    What is there from an earlier start stays. The list comes last, so that a copy that stopped is not used."""
    contents, target = _list(source), data_dir / FOLDER
    text = json.dumps(contents)
    if (target / CONTENTS).is_file() and json.dumps(_list(target)) == text:
        return 0
    needed = 0
    for entry in contents["files"]:
        file = target / entry["path"]
        needed += 0 if file.is_file() and file.stat().st_size == entry["size"] else entry["size"]
    target.mkdir(parents=True, exist_ok=True)
    (target / CONTENTS).unlink(missing_ok=True)
    known = {target / entry["path"] for entry in contents["files"]}
    for old in [it for it in target.rglob("*") if it.is_file() and it not in known]:
        old.unlink()  # from the bundle of an older version
    if needed > (free := shutil.disk_usage(target).free):
        raise BundleFileError(
            f"The models need {needed / 1e9:.1f} GB, and the volume of the server has {free / 1e9:.1f} GB left.",
            next_step="Set a larger `data.size` in the values of the Helm chart.",
        )
    copied = 0
    for entry in contents["files"]:
        copied += _copy(source / entry["path"], target / entry["path"], entry)
    (target / CONTENTS).write_text(text, encoding="utf-8")
    return copied


def _copy(source: Path, target: Path, entry: dict[str, Any]) -> int:
    if target.is_file() and target.stat().st_size == entry["size"]:
        with target.open("rb") as content:
            if hashlib.file_digest(content, "sha256").hexdigest() == entry["sha256"]:
                return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with source.open("rb") as content, target.open("wb") as written:
        while block := content.read(_BLOCK):
            digest.update(block)
            written.write(block)
    if digest.hexdigest() != entry["sha256"]:
        target.unlink()
        raise BundleFileError(
            f"{entry['path']} is not the file of the bundle.",
            next_step="Load the bundle into your registry again: `nx-bundle load`.",
        )
    return 1


def there(data_dir: Path) -> Contents:
    """Return what is ready to be added."""
    folder = data_dir / FOLDER
    if not (folder / CONTENTS).is_file():
        return Contents()
    found = _list(folder)
    return Contents(
        models=tuple(
            BundleModel(it["id"], it["role"], folder / it["folder"]) for it in found["models"]
        ),
        packs=tuple(BundlePack(it["kind"], folder / it["path"]) for it in found["packs"]),
    )


def forget(data_dir: Path) -> None:
    """Remove the copy. What was added to the catalogue and to the packs stays."""
    shutil.rmtree(data_dir / FOLDER, ignore_errors=True)
