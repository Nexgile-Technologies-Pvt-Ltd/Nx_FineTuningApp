"""Writes the list of everything inside an installer, as CycloneDX: https://cyclonedx.org/specification/overview/

The Python part is read from the finished engine folder, so it names what is really in there.
The part of the screens comes from the lockfile, because their code is bundled into few files.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from importlib.metadata import Distribution, distributions
from pathlib import Path
from typing import Any

import engine

Component = dict[str, Any]


def write(file: Path, target: str) -> None:
    pnpm = shutil.which("pnpm") or "pnpm"
    command = (pnpm, "sbom", "--prod", "--sbom-format", "cyclonedx", "--sbom-spec-version", "1.6")
    done = subprocess.run(command, cwd=engine.DESKTOP, check=True, stdout=subprocess.PIPE)
    listing: dict[str, Any] = json.loads(done.stdout)
    listing["metadata"]["component"].update(type="application", name="Nx FineTuningApp")
    listing["components"] += [electron(), python(), *python_packages(target)]
    file.write_text(json.dumps(listing, indent=2) + "\n", encoding="utf-8")


def electron() -> Component:
    """Chromium and Node.js are inside. Their own licences are in `LICENSES.chromium.html`, beside the app."""
    package = json.loads((engine.DESKTOP / "package.json").read_text("utf-8"))
    version: str = package["devDependencies"]["electron"]
    return component("electron", version, f"pkg:npm/electron@{version}", "MIT", kind="framework")


def python() -> Component:
    purl = f"pkg:generic/cpython@{engine.PYTHON}"
    return component("cpython", engine.PYTHON, purl, "Python-2.0.1", kind="platform")


def python_packages(target: str) -> list[Component]:
    folder = (
        engine.DESKTOP / "dist" / "engine" / target / "python" / engine.TARGETS[target].packages
    )
    found = [package(item) for item in distributions(path=[str(folder)])]
    if not found:
        raise SystemExit(f"There are no Python packages in {folder}.")
    return sorted(found, key=lambda item: str(item["purl"]))


def package(item: Distribution) -> Component:
    name = item.name.lower().replace("_", "-")
    meta = item.metadata
    licence = meta.get("License-Expression") or meta.get("License") or ""
    if not licence or "\n" in licence:  # Some packages put the whole text there.
        named = [line for line in meta.get_all("Classifier") or [] if line.startswith("License ::")]
        licence = ", ".join(line.rpartition(" :: ")[2] for line in named) or "See the package"
    expression = bool(meta.get("License-Expression"))
    return component(name, item.version, f"pkg:pypi/{name}@{item.version}", licence, expression)


def component(
    name: str, version: str, purl: str, licence: str, expression: bool = True, kind: str = "library"
) -> Component:
    return {
        "type": kind,
        "name": name,
        "version": version,
        "purl": purl,
        "bom-ref": purl,
        "licenses": [{"expression": licence} if expression else {"license": {"name": licence}}],
    }
