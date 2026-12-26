"""Does every package of the app also run on the oldest systems that we promise?

A new version of a package sometimes comes only for newer systems. On the computer of a developer it still works, and
only later nobody can make the installer for macOS any more, or the app does not start at a customer's.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from .shell import ROOT

MACOS = (14, 0)
GLIBC = 34
"""RHEL 9 has glibc 2.34. These two are also in `apps/desktop/build/engine.py`, which makes the installers."""
SYSTEMS = {
    "macOS 14": {
        "sys_platform": "darwin",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
    },
    "RHEL 9": {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64"},
    "Windows": {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "AMD64"},
}


def check(lockfile: Path = ROOT / "uv.lock") -> str:
    """Return one line for each package of the engine that one of the systems cannot install."""
    lock = tomllib.loads(lockfile.read_text(encoding="utf-8"))
    packages = {package["name"]: package for package in lock["package"]}
    return "\n".join(line for system in SYSTEMS for line in _missing(packages, system))


def _missing(packages: Mapping[str, Any], system: str) -> Iterator[str]:
    from packaging.utils import parse_wheel_filename

    fitting = _fitting(system)
    for name in _needed(packages, system):
        package = packages[name]
        if "editable" in package["source"]:
            continue  # It is ours.
        files = [wheel["url"].rsplit("/", 1)[-1] for wheel in package.get("wheels", ())]
        if not any(parse_wheel_filename(file)[3] & fitting for file in files):
            yield (
                f"{name} {package['version']} does not run on {system}. Ask for an older version in "
                "`engine/pyproject.toml`, and say there why."
            )


def _needed(packages: Mapping[str, Any], system: str) -> list[str]:
    """The engine and everything that it needs on this system."""
    from packaging.markers import Marker

    there = {
        **SYSTEMS[system],
        "python_full_version": "3.12.0",
        "python_version": "3.12",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
    }
    seen: set[tuple[str, str]] = set()
    waiting = [("nx-engine", "")]
    while waiting:
        name, extra = here = waiting.pop()
        if here in seen:
            continue
        seen.add(here)
        package = packages[name]
        more = package.get("optional-dependencies", {}).get(extra, ())
        for link in more if extra else package.get("dependencies", ()):
            if "marker" not in link or Marker(link["marker"]).evaluate(there):
                waiting += [(link["name"], each) for each in ("", *link.get("extra", ()))]
    return sorted({name for name, _ in seen})


def _fitting(system: str) -> set[Any]:
    """The marks of all files that this system can install. See https://packaging.pypa.io/en/stable/tags.html."""
    from packaging import tags

    platforms = {
        "macOS 14": [*tags.mac_platforms(MACOS, "arm64")],
        "RHEL 9": [
            *(f"manylinux_2_{version}_x86_64" for version in range(5, GLIBC + 1)),
            *("manylinux1_x86_64", "manylinux2010_x86_64", "manylinux2014_x86_64", "linux_x86_64"),
        ],
        "Windows": ["win_amd64"],
    }[system]
    python = (3, 12)
    return {
        *tags.cpython_tags(python, platforms=platforms),
        *tags.compatible_tags(python, "cp312", platforms),
    }
