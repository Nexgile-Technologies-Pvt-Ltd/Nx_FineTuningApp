"""Everything from outside that we use, read from the lockfiles, the packs and the catalogue."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[5]
PYTHON = "https://github.com/python/cpython"
ENGINE_BUILD = Path("apps/desktop/build/engine.py")
PACKS = Path("engine/nx_engine/modules/compute/packs/lists")
CATALOGUE = Path("engine/nx_engine/modules/catalogue/data/catalogue.json")


class Kind(StrEnum):
    PYPI = "pypi"
    NPM = "npm"
    GIT = "git"
    """A program built from a public repository. The name is the address of the repository."""
    OTHER = "other"


class Product(StrEnum):
    APP = "the app"
    TRAINING = "the training pack"
    MODEL_SERVER = "the model server"


@dataclass(frozen=True, slots=True, kw_only=True)
class Part:
    kind: Kind
    name: str
    version: str
    ships_in: frozenset[Product] = frozenset()
    """Empty: we only build or test with it."""
    licence: str = ""
    """As its own data names it. Empty when the source here does not say."""
    digests: tuple[str, ...] = ()
    uploaded: datetime | None = None
    """When the newest file of this version appeared, if the source says so."""
    url: str = ""
    listed_in: tuple[str, ...] = field(default=(), compare=False)

    @property
    def key(self) -> str:
        """The name in `decisions.toml`, such as `npm:react`."""
        return f"{self.kind}:{self.name}"

    @property
    def purl(self) -> str:
        """https://github.com/package-url/purl-spec"""
        version = self.version.replace("+", "%2B")
        if self.kind is Kind.GIT:
            return f"pkg:github/{self.name.removeprefix('https://github.com/')}@{version}"
        if self.kind is Kind.OTHER:
            return f"pkg:generic/{self.name}@{version}"
        return f"pkg:{self.kind}/{self.name.replace('@', '%40', 1)}@{version}"

    def __str__(self) -> str:
        return f"{self.name.removeprefix('https://github.com/')} {self.version}"


def all_parts(root: Path = ROOT) -> list[Part]:
    """Each version of each part once, with everything that uses it."""
    found = [
        *python_lock(root, Path("uv.lock"), {"nx-engine": Product.APP, "nx-gateway": Product.APP}),
        *npm_lock(root),
        *packs(root),
        *bundled_python(root),
    ]
    for lock in sorted(root.glob("workers/*/uv.lock")):
        found += python_lock(
            root, lock.relative_to(root), {f"nx-{lock.parent.name}": Product.TRAINING}
        )
    return merged(found)


def merged(parts: Iterable[Part]) -> list[Part]:
    result: dict[tuple[str, str], Part] = {}
    for part in parts:
        known = result.get((part.key, part.version))
        if known is not None:
            part = replace(
                known,
                ships_in=known.ships_in | part.ships_in,
                licence=known.licence or part.licence,
                digests=tuple(dict.fromkeys((*known.digests, *part.digests))),
                uploaded=known.uploaded or part.uploaded,
                url=known.url or part.url,
                listed_in=tuple(dict.fromkeys((*known.listed_in, *part.listed_in))),
            )
        result[part.key, part.version] = part
    return sorted(result.values(), key=lambda part: (part.key, part.version))


def python_lock(root: Path, file: Path, ours: Mapping[str, Product]) -> Iterator[Part]:
    """`uv.lock`. What our own packages need, step by step, ships. The rest is for tests."""
    data = tomllib.loads((root / file).read_text("utf-8"))
    packages: list[dict[str, Any]] = data["package"]
    ships: dict[int, set[Product]] = {}
    for name, product in ours.items():
        waiting = [(item, None) for item in packages if item["name"] == name]
        seen: set[tuple[int, str | None]] = set()
        while waiting:
            item, extra = waiting.pop()
            if (id(item), extra) in seen:
                continue
            seen.add((id(item), extra))
            ships.setdefault(id(item), set()).add(product)
            needs = item.get("dependencies", [])
            if extra is not None:
                needs = item.get("optional-dependencies", {}).get(extra, [])
            for need in needs:
                for other in packages:
                    if other["name"] == need["name"] and _same_version(other, need):
                        waiting += [(other, None), *((other, it) for it in need.get("extra", ()))]
    for item in packages:
        if set(item["source"]) & {"editable", "virtual", "directory"}:
            continue  # our own
        files = [*item.get("wheels", ()), *([item["sdist"]] if "sdist" in item else ())]
        times = [datetime.fromisoformat(it["upload-time"]) for it in files if "upload-time" in it]
        yield Part(
            kind=Kind.PYPI,
            name=item["name"],
            version=item["version"],
            ships_in=frozenset(ships.get(id(item), ())),
            digests=tuple(it["hash"] for it in files) if all("hash" in it for it in files) else (),
            uploaded=max(times, default=None),
            url=str(item["source"].get("registry", "")),
            listed_in=(file.as_posix(),),
        )


def _same_version(item: Mapping[str, Any], need: Mapping[str, Any]) -> bool:
    """Names the version only when the lockfile holds more than one."""
    return "version" not in need or need["version"] == item["version"]


def npm_lock(root: Path, file: Path = Path("pnpm-lock.yaml")) -> Iterator[Part]:
    """`pnpm-lock.yaml`. Ships: what the desktop app and our packages in it import, and Electron."""
    documents = list(yaml.load_all((root / file).read_text("utf-8"), yaml.CSafeLoader))
    data = documents[-1]  # The first one holds pnpm itself.
    snapshots: dict[str, dict[str, Any]] = data["snapshots"]
    ships: set[str] = set()
    projects, seen = ["apps/desktop"], set()
    waiting: list[str] = []
    while projects:
        project = projects.pop()
        if project in seen:
            continue
        seen.add(project)
        needs = dict(data["importers"][project].get("dependencies", {}))
        development = data["importers"][project].get("devDependencies", {})
        needs |= {name: it for name, it in development.items() if name == "electron"}
        for name, need in needs.items():
            version = need["version"]
            if version.startswith("link:"):
                projects.append(_linked(project, version.removeprefix("link:")))
            else:
                waiting.append(_snapshot(name, version, snapshots))
    while waiting:
        key = waiting.pop()
        if key in ships:
            continue
        ships.add(key)
        # Electron's own packages only load its files while we build.
        if key.startswith("electron@"):
            continue
        item = snapshots[key]
        for group in ("dependencies", "optionalDependencies"):
            waiting += [_snapshot(n, v, snapshots) for n, v in item.get(group, {}).items()]
    shipped = {key.partition("(")[0] for key in ships}
    for document in documents:
        for key, item in document["packages"].items():
            name, _, version = key.rpartition("@")
            digest = item["resolution"].get("integrity")
            yield Part(
                kind=Kind.NPM,
                name=name,
                version=version,
                ships_in=frozenset({Product.APP}) if key in shipped else frozenset(),
                digests=(digest,) if digest else (),
                listed_in=(file.as_posix(),),
            )


def _snapshot(name: str, version: str, snapshots: Mapping[str, Any]) -> str:
    """An alias names another package: `string-width-cjs: string-width@4.2.3`."""
    return version if version in snapshots else f"{name}@{version}"


def _linked(project: str, way: str) -> str:
    parts = project.split("/")
    for step in way.split("/"):
        if step == "..":
            parts.pop()
        elif step != ".":
            parts.append(step)
    return "/".join(parts)


_WHEEL = re.compile(r"(?P<name>[^-]+)-(?P<version>[^-]+)-.+\.whl")
_PYTHON = re.compile(r"cpython-(?P<version>\d+\.\d+\.\d+)\+")
_REPOSITORY = re.compile(r"https://github\.com/[^/]+/[^/]+")
_TAG = re.compile(r"/releases/download/(?P<a>[^/]+)/|/archive/refs/tags/(?P<b>.+)\.tar\.gz$")


def packs(root: Path) -> Iterator[Part]:
    """The lists of the add-on packs (docs/decisions/E15.2.md). They ship under our signature."""
    for file in sorted((root / PACKS).glob("*-*.json")):
        data = json.loads(file.read_text("utf-8"))
        product = Product.TRAINING if data["kind"] == "trainer" else Product.MODEL_SERVER
        where = file.relative_to(root).as_posix()
        for item in data["parts"]:
            kind, name, version = pack_part(item)
            yield Part(
                kind=kind,
                name=name,
                version=version,
                ships_in=frozenset({product}),
                licence="" if item["licence"] == "unknown" else item["licence"],
                digests=(f"sha256:{item['sha256']}",),
                url=item["url"],
                listed_in=(where,),
            )


def bundled_python(root: Path) -> Iterator[Part]:
    """The Python that the installer brings (docs/decisions/E03.2.md)."""
    file = root / ENGINE_BUILD
    found = (
        re.search(r'^PYTHON = "([\d.]+)"', file.read_text("utf-8"), re.M)
        if file.is_file()
        else None
    )
    if found is None:
        raise ValueError(f"{ENGINE_BUILD} does not say which Python the app brings.")
    yield Part(
        kind=Kind.GIT,
        name=PYTHON,
        version=f"v{found[1]}",
        ships_in=frozenset({Product.APP}),
        licence="PSF-2.0",
        # uv holds the digest of each build: https://docs.astral.sh/uv/concepts/python-versions/
        digests=("checked by uv",),
        listed_in=(ENGINE_BUILD.as_posix(),),
    )


def pack_part(item: Mapping[str, Any]) -> tuple[Kind, str, str]:
    if wheel := _WHEEL.fullmatch(item["name"]):
        return Kind.PYPI, re.sub(r"[-_.]+", "-", wheel["name"]).lower(), wheel["version"]
    if python := _PYTHON.match(item["name"]):
        return Kind.GIT, PYTHON, f"v{python['version']}"
    if repository := _REPOSITORY.match(item["homepage"]):
        tag = _TAG.search(item["url"])
        return Kind.GIT, repository[0], (tag["a"] or tag["b"]) if tag else item["name"]
    return Kind.OTHER, item["name"], item["sha256"][:12]


def models(root: Path = ROOT) -> list[dict[str, Any]]:
    """The models that the app offers. Their weights never travel in a release."""
    found: list[dict[str, Any]] = json.loads((root / CATALOGUE).read_text("utf-8"))["models"]
    return found
