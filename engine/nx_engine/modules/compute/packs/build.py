"""Writes the lists in `lists/`. A developer's tool, never used by the app itself.

    uv run python -m nx_engine.modules.compute.packs.build trainer 2026.12.1

It takes the exact versions from the lockfile of the worker, picks the files for each
system, and reads their sizes and licences from the publishers' servers. It downloads only
the few kilobytes at the end of each file that it needs for that. The result has no
signature: the release build adds it.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import unquote, urlsplit

from packaging.markers import Marker
from packaging.tags import Tag, compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

from nx_engine.contracts.compute import GpuVendor, OperatingSystem, PackKind
from nx_engine.modules.compute.packs.lists import FOLDER
from nx_engine.modules.compute.packs.manifest import GpuNeeds, Manifest, Part, Platform
from nx_engine.modules.compute.packs.store import NAMES

log = logging.getLogger("build")

REPOSITORY = Path(__file__).resolve().parents[5]
PYTHON = "3.12.13"
PYTHON_BUILD = "20260718"
PYTHON_FILES = "https://releases.astral.sh/github/python-build-standalone/releases/download"
"""The Python builds of Astral, the same ones that `uv` installs."""

NVIDIA = GpuNeeds(vendor=GpuVendor.NVIDIA, minimum_driver="580")
"""See docs/decisions/E15.1.md for the source of the driver version."""


@dataclass(frozen=True, slots=True)
class System:
    os: OperatingSystem
    architecture: str
    triple: str
    """The name of this system for the builds of Python."""
    markers: Mapping[str, str]
    platforms: tuple[str, ...]
    """What a wheel may be made for, the best first."""

    @property
    def site(self) -> str:
        if self.os is OperatingSystem.WINDOWS:
            return "python/Lib/site-packages"
        return "python/lib/python3.12/site-packages"

    @property
    def program(self) -> str:
        return (
            "python/python.exe" if self.os is OperatingSystem.WINDOWS else "python/bin/python3.12"
        )

    def tags(self) -> list[Tag]:
        names = list(self.platforms)
        return [
            *cpython_tags((3, 12), platforms=names),
            *compatible_tags((3, 12), interpreter="cp312", platforms=names),
        ]


def _manylinux(architecture: str, newest: int) -> tuple[str, ...]:
    """glibc 2.28 is what Red Hat 8 and Ubuntu 20.04 have at least."""
    names = [f"manylinux_2_{minor}_{architecture}" for minor in range(newest, 4, -1)]
    old = {17: "manylinux2014", 12: "manylinux2010", 5: "manylinux1"}
    for minor, name in old.items():
        names.insert(
            names.index(f"manylinux_2_{minor}_{architecture}") + 1, f"{name}_{architecture}"
        )
    return (*names, f"linux_{architecture}")


LINUX = System(
    OperatingSystem.LINUX,
    "x86_64",
    "x86_64-unknown-linux-gnu",
    {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64"}
    | {"os_name": "posix"},
    _manylinux("x86_64", 28),
)
WINDOWS = System(
    OperatingSystem.WINDOWS,
    "x86_64",
    "x86_64-pc-windows-msvc",
    {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "AMD64"}
    | {"os_name": "nt"},
    ("win_amd64",),
)
MACOS = System(
    OperatingSystem.MACOS,
    "arm64",
    "aarch64-apple-darwin",
    {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "arm64"}
    | {"os_name": "posix"},
    tuple(mac_platforms((15, 0), "arm64")),
)


# --- reading the end of a file on a server ---------------------------------


def _get(url: str, headers: Mapping[str, str] | None = None) -> Any:
    # Some of these servers refuse the name that urllib gives itself.
    names = {"User-Agent": "nx-pack-builder"} | dict(headers or {})
    request = urllib.request.Request(url, headers=names)  # noqa: S310
    return urllib.request.urlopen(request, timeout=60)  # noqa: S310


class RemoteFile(io.RawIOBase):
    """Reads parts of a file over HTTPS, enough for the table of contents of a ZIP."""

    def __init__(self, url: str) -> None:
        self.url = url
        with self._open({"Range": "bytes=0-0"}) as answer:
            total = answer.headers.get("Content-Range", "").rpartition("/")[2]
        if not total.isdigit():
            raise ValueError(f"{url} cannot be read in parts")
        self.size = int(total)
        self._place = 0

    def _open(self, headers: Mapping[str, str]) -> Any:
        return _get(self.url, headers)

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._place

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self._place = {0: 0, 1: self._place, 2: self.size}[whence] + offset
        return self._place

    def readinto(self, buffer: Any) -> int:
        end = min(self._place + len(buffer), self.size)
        if end <= self._place:
            return 0
        with self._open({"Range": f"bytes={self._place}-{end - 1}"}) as answer:
            data = answer.read()
        buffer[: len(data)] = data
        self._place += len(data)
        return len(data)


@dataclass(frozen=True, slots=True)
class Facts:
    size: int
    unpacked: int
    licence: str
    homepage: str


def wheel_facts(url: str) -> Facts:
    remote = RemoteFile(url)
    with zipfile.ZipFile(io.BufferedReader(remote, 1 << 18)) as archive:
        unpacked = sum(entry.file_size for entry in archive.infolist())
        name = next(n for n in archive.namelist() if re.fullmatch(r"[^/]+\.dist-info/METADATA", n))
        data = BytesParser().parsebytes(archive.read(name))
    return Facts(remote.size, unpacked, _licence(data), _homepage(data))


def _licence(data: Any) -> str:
    if expression := data.get("License-Expression"):
        return str(expression)
    classes = [
        c.rpartition(" :: ")[2]
        for c in data.get_all("Classifier", [])
        if c.startswith("License :: ") and not c.endswith("OSI Approved")
    ]
    if classes:
        return " AND ".join(sorted(set(classes)))
    text = str(data.get("License", "")).strip().splitlines()
    return text[0][:120] if text else "unknown"


def _homepage(data: Any) -> str:
    if page := data.get("Home-page"):
        return str(page)
    links = dict(link.split(", ", 1) for link in data.get_all("Project-URL", []) if ", " in link)
    lower = {name.lower(): url for name, url in links.items()}
    for name in ("homepage", "home", "repository", "source", "source code", "github"):
        if name in lower:
            return str(lower[name])
    return str(next(iter(links.values()), ""))


# --- choosing files --------------------------------------------------------


def locked(worker: str, *extras: str) -> dict[str, Any]:
    """The lockfile of a worker, resolved for these extras (PEP 751)."""
    command = ["uv", "export", "--locked", "--no-default-groups", "--no-emit-project", "-q"]
    for extra in extras:
        command += ["--extra", extra]
    command += ["--format", "pylock.toml"]
    folder = REPOSITORY / "workers" / worker
    text = subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True).stdout
    return tomllib.loads(text)


def choose_wheels(lock: Mapping[str, Any], system: System) -> list[tuple[str, str]]:
    """Address and SHA-256 of one wheel for each package that this system needs."""
    markers = dict(system.markers) | {
        "python_version": "3.12",
        "python_full_version": PYTHON,
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "implementation_version": PYTHON,
        "platform_release": "",
        "platform_version": "",
        "extra": "",
    }
    rank = {tag: place for place, tag in reversed(list(enumerate(system.tags())))}
    chosen = []
    for package in lock["packages"]:
        marker = package.get("marker")
        if marker and not Marker(marker).evaluate(markers):
            continue
        best: tuple[int, str, str] | None = None
        for wheel in package.get("wheels", ()):
            url = wheel["url"]
            tags = parse_wheel_filename(unquote(PurePosixPath(urlsplit(url).path).name))[3]
            place = min((rank[tag] for tag in tags if tag in rank), default=None)
            if place is not None and (best is None or place < best[0]):
                best = (place, url, wheel["hashes"]["sha256"])
        if best is None:
            raise ValueError(f"{package['name']} has no wheel for {system.os.value}")
        chosen.append((best[1], best[2]))
    return chosen


def python_part(system: System) -> tuple[Part, int]:
    name = f"cpython-{PYTHON}+{PYTHON_BUILD}-{system.triple}-install_only_stripped.tar.gz"
    url = f"{PYTHON_FILES}/{PYTHON_BUILD}/{name.replace('+', '%2B')}"
    with _get(f"{PYTHON_FILES}/{PYTHON_BUILD}/SHA256SUMS") as sums:
        digests = dict(reversed(line.split()) for line in sums.read().decode().splitlines() if line)
    size = RemoteFile(url).size
    part = Part(
        name=name,
        url=url,
        size=size,
        sha256=digests[name],
        format="tar",
        licence="PSF-2.0",
        homepage="https://github.com/astral-sh/python-build-standalone",
    )
    # Unpacked, these builds are about four times as large.
    return part, size * 4


def wheel_parts(wheels: Iterable[tuple[str, str]]) -> list[tuple[Part, int]]:
    def make(wheel: tuple[str, str]) -> tuple[Part, int]:
        url, digest = wheel
        facts = wheel_facts(url)
        name = unquote(PurePosixPath(urlsplit(url).path).name)
        part = Part(
            name=name,
            url=url,
            size=facts.size,
            sha256=digest,
            format="wheel",
            licence=facts.licence,
            homepage=facts.homepage,
        )
        return part, facts.unpacked

    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(make, wheels))


def python_pack(
    kind: PackKind,
    version: str,
    system: System,
    wheels: Iterable[tuple[str, str]],
    *,
    gpu: GpuNeeds | None,
    more: Sequence[tuple[Part, int]] = (),
    programs: Mapping[str, str] | None = None,
) -> Manifest:
    """A Python of its own with these wheels, and other parts if there are any."""
    parts = [python_part(system), *more, *wheel_parts(wheels)]
    return Manifest(
        kind=kind,
        version=version,
        name=NAMES[kind],
        platform=Platform(os=system.os, architecture=cast(Any, system.architecture)),
        gpu=gpu,
        parts=tuple(part for part, _ in parts),
        site=system.site,
        prefix="python",
        programs={"python": system.program, **(programs or {})},
        installed_size=sum(unpacked for _, unpacked in parts),
    )


def build_trainer(version: str) -> dict[str, Manifest]:
    kind = PackKind.TRAINER
    cuda, cpu = locked("trainer", "cuda"), locked("trainer", "cpu")
    return {
        "trainer-linux-x86_64": python_pack(
            kind, version, LINUX, choose_wheels(cuda, LINUX), gpu=NVIDIA
        ),
        "trainer-windows-x86_64": python_pack(
            kind, version, WINDOWS, choose_wheels(cuda, WINDOWS), gpu=NVIDIA
        ),
        # For tests with the tiny model, on computers without a GPU.
        "development/trainer-linux-x86_64-cpu": python_pack(
            kind, f"{version}-cpu", LINUX, choose_wheels(cpu, LINUX), gpu=None
        ),
        "development/trainer-windows-x86_64-cpu": python_pack(
            kind, f"{version}-cpu", WINDOWS, choose_wheels(cpu, WINDOWS), gpu=None
        ),
    }


BUILDERS = {"trainer": build_trainer}


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build", description=__doc__)
    parser.add_argument("pack", choices=sorted(BUILDERS))
    parser.add_argument("version", help="For example 2026.12.1. A new list needs a new version.")
    parser.add_argument("--to", type=Path, default=FOLDER)
    options = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for name, manifest in BUILDERS[options.pack](options.version).items():
        file = options.to / f"{name}.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(manifest.to_bytes())
        licences = sorted({part.licence for part in manifest.parts})
        log.info(
            "%s: %d parts, %.2f GB to load, %.2f GB on the disk. Licences: %s",
            name,
            len(manifest.parts),
            manifest.download_size / 1e9,
            manifest.installed_size / 1e9,
            json.dumps(licences),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
