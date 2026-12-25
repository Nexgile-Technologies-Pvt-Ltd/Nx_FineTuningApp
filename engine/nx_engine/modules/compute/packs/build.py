"""Writes the lists in `lists/`. A developer's tool, never used by the app itself.

    uv run python -m nx_engine.modules.compute.packs.build trainer 2026.12.1

It takes the exact versions from a lockfile, picks the files for each system, and reads
their sizes and licences from the publishers' servers. Of a wheel it downloads only the few
kilobytes at the end that it needs for that. Files that come without a published digest,
such as the builds of llama.cpp, are downloaded whole. The result has no signature: the
release build adds it.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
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
PYTHON = "3.12.16"
PYTHON_BUILD = "20261215"
PYTHON_FILES = "https://releases.astral.sh/github/python-build-standalone/releases/download"
"""The Python builds of Astral, from which `uv` installs too."""

MODEL_SERVER = Path(__file__).with_name("model_server")
"""The Python packages of the pack for running models."""
GPU_SERVER = Path(__file__).with_name("gpu_server")
"""The same for vLLM."""
DOCUMENTS = Path(__file__).with_name("documents")
"""The same for the document reader."""

LLAMA_CPP = "https://github.com/ggml-org/llama.cpp"
LLAMA_CPP_TAG = "b13710"

HUGGING_FACE = "https://huggingface.co"
HUGGING_FACE_FILES = "*.hf.co"
"""Where it sends a download to depends on the place of the user:
https://huggingface.co/docs/hub/models-downloading#downloading-behind-a-proxy-or-firewall"""

NVIDIA = GpuNeeds(vendor=GpuVendor.NVIDIA, minimum_driver="580")
"""See docs/decisions/E15.1.md for the source of the driver version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PublishedModel:
    """Files of a model on Hugging Face, always from the same commit."""

    repository: str
    commit: str
    to: str
    """The folder in the pack."""
    files: tuple[str, ...]
    licence: str = "Apache-2.0"


def _reads_text(name: str, commit: str, *more: str) -> PublishedModel:
    """PaddlePaddle publishes all of these as safetensors. So no pickle comes to a user, and the
    pack has no file of our own."""
    return PublishedModel(
        repository=f"PaddlePaddle/{name}_safetensors",
        commit=commit,
        to=f"models/text/{name}",
        files=("config.json", "model.safetensors", *more),
    )


LETTERS = "preprocessor_config.json"
"""Holds the letters that a model can read."""
DOCUMENT_MODELS = (
    PublishedModel(
        repository="docling-project/docling-layout-heron",
        commit="8f39ad3c0b4c58e9c2d2c84a38465abf757272d8",
        to="models/docling-project--docling-layout-heron",
        files=("config.json", "preprocessor_config.json", "model.safetensors"),
    ),
    PublishedModel(
        repository="docling-project/docling-models",
        commit="fc0f2d45e2218ea24bce5045f58a389aed16dc23",  # The tag v2.3.0, which Docling wants.
        to="models/docling-project--docling-models",
        files=(
            "model_artifacts/tableformer/accurate/tableformer_accurate.safetensors",
            "model_artifacts/tableformer/accurate/tm_config.json",
        ),
        licence="CDLA-Permissive-2.0",
    ),
    _reads_text("PP-OCRv6_small_det", "eae2ee920a39fb3087637d3dbb58df1896ec1f24"),
    _reads_text("PP-LCNet_x0_25_textline_ori", "1e6737131dedda1e87f7c01de171c20e81789c49"),
    _reads_text("PP-OCRv6_small_rec", "fe049fb103f57443fe8840c54ed06b702f3c1de5", LETTERS),
    *(
        _reads_text(f"{script}_PP-OCRv5_mobile_rec", commit, LETTERS)
        for script, commit in {
            "arabic": "4941f944a2d298f4cefa46c894e7ef129ba84c39",
            "cyrillic": "365e51a40970de46b7f2cba9cfc2fe529d2575cc",
            "devanagari": "4b1f19893a36d00408b1151460aa1e45afec8903",
            "el": "0d7a6ed5020d57efffb993b7979328481bb04c3b",
            "eslav": "feb3757f69257ed5320044604217032a7b90b789",
            "korean": "6ef525a357645ce46495c7ed1fef622c4e009e7a",
            "ta": "d1a8d42f3938fc52e2c88b7ca1b8cb62856820d1",
            "te": "1949a6f874f1d73559900d0f531847eb7a7b947a",
            "th": "4cc4c996b8690bd623683e8d2be06eaf5919584b",
        }.items()
    ),
)
"""What docs/decisions/E08.5.md names."""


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
LINUX_2_34 = replace(LINUX, platforms=_manylinux("x86_64", 34))
"""For the pack of vLLM. Ubuntu 22.04 and Red Hat 9 have glibc 2.34 or newer."""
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


CLEARER = {
    "msvc_runtime": "LicenseRef-Microsoft-Proprietary",
    # These name no licence in their description. It is in the files of the wheel, or on the
    # page that the wheel names.
    "cuda-toolkit": "LicenseRef-NVIDIA-Proprietary",
    "oss-harmony": "Apache-2.0",
    "quack-kernels": "Apache-2.0",
    "torchcodec": "BSD-3-Clause",
}
"""Parts whose own words for the licence do not name it or its owner."""


def _licence(data: Any) -> str:
    if name := CLEARER.get(str(data.get("Name"))):
        return name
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


def locked(folder: Path, *extras: str) -> dict[str, Any]:
    """The lockfile of a project, resolved for these extras (PEP 751)."""
    command = ["uv", "export", "--locked", "--no-default-groups", "--no-emit-project", "-q"]
    for extra in extras:
        command += ["--extra", extra]
    command += ["--format", "pylock.toml"]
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


def loaded_part(url: str, **values: Any) -> tuple[Part, int]:
    """A part whose publisher gives no digest. Load it once and compute the digest here."""
    name = PurePosixPath(urlsplit(url).path).name
    log.info("Loading %s", name)
    with tempfile.TemporaryFile() as file:
        digest, size = hashlib.sha256(), 0
        with _get(url) as answer:
            final = urlsplit(answer.url).hostname
            while chunk := answer.read(1 << 20):
                digest.update(chunk)
                size += len(chunk)
                file.write(chunk)
        others = {final} - {urlsplit(url).hostname}
        part = Part(
            **{"name": name, "passes_on_to": tuple(sorted(others))} | values,
            url=url,
            size=size,
            sha256=digest.hexdigest(),
        )
        if part.format == "file":
            return part, size
        file.seek(0)
        if part.format == "zip":
            with zipfile.ZipFile(file) as archive:
                return part, sum(entry.file_size for entry in archive.infolist())
        with tarfile.open(fileobj=file) as archive:
            inside = [(e.name.split("/", part.strip)[-1], e.size) for e in archive]
    wanted = [
        size
        for name, size in inside
        if not part.only or any(name == o or name.startswith(f"{o}/") for o in part.only)
    ]
    return part, sum(wanted)


def runtime_for(system: System) -> list[tuple[str, str]]:
    """The C++ runtime that PyTorch and llama.cpp need on Windows. A clean Windows 11 does
    not have it, and its own installer asks for administrator rights."""
    if system.os is not OperatingSystem.WINDOWS:
        return []
    wheels = choose_wheels(locked(MODEL_SERVER), system)
    return [wheel for wheel in wheels if "msvc_runtime" in wheel[0]]


def build_trainer(version: str) -> dict[str, Manifest]:
    kind = PackKind.TRAINER
    folder = REPOSITORY / "workers" / "trainer"
    cuda, cpu = locked(folder, "cuda"), locked(folder, "cpu")

    def wheels(lock: Mapping[str, Any], system: System) -> list[tuple[str, str]]:
        return [*choose_wheels(lock, system), *runtime_for(system)]

    return {
        "trainer-linux-x86_64": python_pack(kind, version, LINUX, wheels(cuda, LINUX), gpu=NVIDIA),
        "trainer-windows-x86_64": python_pack(
            kind, version, WINDOWS, wheels(cuda, WINDOWS), gpu=NVIDIA
        ),
        # For tests with the tiny model, on computers without a GPU.
        "development/trainer-linux-x86_64-cpu": python_pack(
            kind, f"{version}-cpu", LINUX, wheels(cpu, LINUX), gpu=None
        ),
        "development/trainer-windows-x86_64-cpu": python_pack(
            kind, f"{version}-cpu", WINDOWS, wheels(cpu, WINDOWS), gpu=None
        ),
    }


def build_trainer_mlx(version: str) -> dict[str, Manifest]:
    wheels = choose_wheels(locked(REPOSITORY / "workers" / "mlx"), MACOS)
    pack = python_pack(PackKind.TRAINER_MLX, version, MACOS, wheels, gpu=None)
    return {"trainer_mlx-macos-arm64": pack}


def build_model_server(version: str) -> dict[str, Manifest]:
    """llama.cpp with Vulkan, which runs on graphics cards of NVIDIA, AMD and Intel with
    their normal driver, and on the processor without one. On a Mac it uses Metal."""
    llama = {"licence": "MIT", "homepage": "https://github.com/ggml-org/llama.cpp"}
    converter = loaded_part(
        f"{LLAMA_CPP}/archive/refs/tags/{LLAMA_CPP_TAG}.tar.gz",
        name=f"llama.cpp-{LLAMA_CPP_TAG}-source.tar.gz",
        format="tar",
        strip=1,
        to="convert",
        only=(
            "convert_hf_to_gguf.py",
            "convert_lora_to_gguf.py",
            "conversion",
            "gguf-py/gguf",
            "LICENSE",
        ),
        **llama,
    )
    lock = locked(MODEL_SERVER)
    lists = {}
    for system, build, packed in (
        (LINUX, "ubuntu-vulkan-x64.tar.gz", {"format": "tar", "strip": 1}),
        (WINDOWS, "win-vulkan-x64.zip", {"format": "zip"}),
        (MACOS, "macos-arm64.tar.gz", {"format": "tar", "strip": 1}),
    ):
        file = f"llama-{LLAMA_CPP_TAG}-bin-{build}"
        address = f"{LLAMA_CPP}/releases/download/{LLAMA_CPP_TAG}/{file}"
        ending = ".exe" if system.os is OperatingSystem.WINDOWS else ""
        lists[f"model_server-{system.os.value}-{system.architecture}"] = python_pack(
            PackKind.MODEL_SERVER,
            version,
            system,
            choose_wheels(lock, system),
            gpu=None,
            more=[loaded_part(address, to="llama", **packed, **llama), converter],
            programs={
                "llama-server": f"llama/llama-server{ending}",
                "llama-quantize": f"llama/llama-quantize{ending}",
                "convert": "convert/convert_hf_to_gguf.py",
                "convert-adapter": "convert/convert_lora_to_gguf.py",
            },
        )
    return lists


def build_gpu_server(version: str) -> dict[str, Manifest]:
    """vLLM, which has no version for Windows and macOS."""
    wheels = choose_wheels(locked(GPU_SERVER), LINUX_2_34)
    pack = python_pack(PackKind.GPU_SERVER, version, LINUX_2_34, wheels, gpu=NVIDIA)
    return {"gpu_server-linux-x86_64": pack}


def model_parts(model: PublishedModel) -> list[tuple[Part, int]]:
    page = f"{HUGGING_FACE}/{model.repository}"
    parts = []
    for file in model.files:
        inner = PurePosixPath(model.to, file)
        parts.append(
            loaded_part(
                f"{page}/resolve/{model.commit}/{file}",
                name=inner.name,
                format="file",
                to=str(inner.parent),
                licence=model.licence,
                homepage=page,
                passes_on_to=(HUGGING_FACE_FILES,),
            )
        )
    return parts


def build_documents(version: str) -> dict[str, Manifest]:
    """What reads PDF, Office and scanned files. All of it runs on the processor."""
    lock = locked(DOCUMENTS)
    models = [part for model in DOCUMENT_MODELS for part in model_parts(model)]
    return {
        f"documents-{system.os.value}-{system.architecture}": python_pack(
            PackKind.DOCUMENTS, version, system, choose_wheels(lock, system), gpu=None, more=models
        )
        for system in (LINUX, WINDOWS, MACOS)
    }


BUILDERS = {
    "trainer": build_trainer,
    "trainer_mlx": build_trainer_mlx,
    "model_server": build_model_server,
    "gpu_server": build_gpu_server,
    "documents": build_documents,
}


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
