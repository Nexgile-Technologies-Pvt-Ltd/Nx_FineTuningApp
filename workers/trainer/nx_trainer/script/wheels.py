"""The dependencies of a custom script, from the wheels in its package. The script has no
network, so nothing is downloaded, and nothing of a wheel runs while it is put in place.

A wheel is unpacked as the wheel format says (PEP 427): the files at its top and those in
`<name>.data/purelib` and `<name>.data/platlib` go into one folder, which the script finds after
the libraries of the worker. Scripts, headers and data files of a wheel are left out. `.pth` files
are never read, because that folder is not a site folder.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from nx_engine.contracts.training import ScriptManifest, package_name

from nx_trainer.failures import WorkerFailure

DONE = "nx_installed.json"


def install(
    package: Path, manifest: ScriptManifest, target: Path, worker: Mapping[str, str]
) -> dict[str, str]:
    """Unpacks the wheels that the worker does not have yet into `target`. `worker` is every
    package of the worker, by its name as `package_name` writes it, with its version. Gives the
    packages that were added. A wheel that would replace a package of the worker with another
    version is refused, so that the record says what really ran."""
    added: dict[str, str] = {}
    for wheel in manifest.wheels:
        name = package_name(wheel.name)
        have = worker.get(name)
        if have is None:
            added[name] = wheel.version
        elif have != wheel.version:
            raise WorkerFailure(
                "script_dependency_conflict",
                f"The package brings {wheel.name} {wheel.version}, and the worker has "
                f"{wheel.name} {have}. A script cannot replace what the worker uses.",
                f"Take {wheel.name} {have} out of the package, or use version {have}.",
            )
    wanted = json.dumps(added, sort_keys=True)
    marker = target / DONE
    if marker.is_file() and marker.read_text(encoding="utf-8") == wanted:
        return added
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for wheel in manifest.wheels:
        if package_name(wheel.name) in added:
            _unpack(package / wheel.file, target)
    marker.write_text(wanted, encoding="utf-8")
    return added


def _unpack(wheel: Path, target: Path) -> None:
    try:
        archive = zipfile.ZipFile(wheel)
    except (zipfile.BadZipFile, OSError):
        raise WorkerFailure(
            "script_dependency_damaged",
            f"{wheel.name} is not a wheel.",
            "Build the package again with the wheel from PyPI.",
        ) from None
    with archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            parts = PurePosixPath(member.filename).parts
            if not parts or parts[0] == "/" or ".." in parts or "\\" in member.filename:
                raise WorkerFailure(
                    "script_dependency_damaged",
                    f"{wheel.name} would write outside its folder.",
                    "Use the wheel from PyPI.",
                )
            if parts[0].endswith(".data"):
                if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                    continue
                parts = parts[2:]
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, path.open("wb") as out:
                shutil.copyfileobj(source, out)
