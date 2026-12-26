"""Collects the licence texts of everything that the app contains, for "About"."""

from __future__ import annotations

import html
import json
import re
import sys
import sysconfig
import tomllib
from collections.abc import Callable, Iterable, Iterator
from hashlib import sha256
from importlib.metadata import Distribution, distributions
from pathlib import Path

from nx_tasks.licences import READ_BY_HAND, licence_of

from nx_engine.modules.security.licences import Notice, Notices
from nx_engine.modules.security.supply import parts
from nx_engine.modules.security.supply.parts import ROOT, Kind, Part, Product

APP = "The app"
CHROMIUM = "Chromium, in the app"
PACKS = {Product.TRAINING: "Training pack", Product.MODEL_SERVER: "Model server"}
ELECTRON = Path("apps/desktop/node_modules/electron")

_HERE = Path(__file__).parent
_IS_LICENCE = re.compile(r"(?i)licen[cs]e|copying|notice|copyright")
_PRODUCT = re.compile(
    r'<span class="title">(?P<name>.*?)</span>\s*'
    r'(?:<span class="homepage"><a href="(?P<url>[^"]*)">.*?</a></span>\s*)?'
    r'.*?<div class="license">\s*<pre>(?P<text>.*?)</pre>',
    re.DOTALL,
)


class CollectError(Exception):
    """The list would not be complete."""


def notices(root: Path = ROOT, packages: Path | None = None, *, window: bool = True) -> Notices:
    """What this source checkout runs, or what the build put into the folder `packages`.

    Only a build insists on every file: a computer that never started the window has no Electron.
    A team server has no window at all, and runs with the Python that calls this.
    """
    texts = _Texts()
    found = [
        *_python(root, packages, texts, own=not window),
        *_python_packages(root, packages, texts),
        *(_npm_packages(root, packages is not None, texts) if window else ()),
        *(_electron(root, packages is not None, texts) if window else ()),
        *_built_in(texts),
        *_packs(root),
    ]
    groups = [APP, CHROMIUM, *PACKS.values()]
    found.sort(key=lambda it: (groups.index(it.found_in), it.name.lower(), it.version))
    return Notices(found, texts.all)


class _Texts:
    """Each text once: hundreds of parts bring the same one."""

    def __init__(self) -> None:
        self.all: dict[str, str] = {}

    def add(self, text: str) -> str:
        text = text.replace("\r\n", "\n").strip("\n")
        key = sha256(text.encode()).hexdigest()[:16]
        self.all[key] = text
        return key

    def files(self, files: Iterable[Path]) -> tuple[str, ...]:
        read = [file.read_bytes().decode("utf-8", "replace") for file in sorted(files)]
        return tuple(dict.fromkeys(self.add(text) for text in read if text.strip()))


def _python(
    root: Path, packages: Path | None, texts: _Texts, *, own: bool = False
) -> Iterator[Notice]:
    # On Windows, the text is beside the program. On the others, it is in the standard library.
    if packages is None or own:
        places = [Path(sysconfig.get_path("stdlib")), Path(sys.base_prefix)]
        version = ".".join(map(str, sys.version_info[:3]))
    else:
        places = [packages.parent, packages.parents[1]]
        version = next(parts.bundled_python(root)).version.removeprefix("v")
    file = next((it / "LICENSE.txt" for it in places if (it / "LICENSE.txt").is_file()), None)
    if file is None and packages is not None:
        raise CollectError(f"There is no licence of Python in {places[0]} or {places[1]}.")
    yield Notice(
        name="Python",
        version=version,
        licence="PSF-2.0",
        found_in=APP,
        url="https://www.python.org/",
        texts=texts.files([file] if file else []),
    )


def _python_packages(root: Path, packages: Path | None, texts: _Texts) -> Iterator[Notice]:
    if packages is None:
        ours = {"nx-engine": Product.APP, "nx-gateway": Product.APP}
        locked = parts.python_lock(root, Path("uv.lock"), ours)
        shipped = {part.name for part in locked if part.ships_in}
        found = [it for it in distributions() if _name(it) in shipped]
    else:
        found = [
            it for it in distributions(path=[str(packages)]) if not _name(it).startswith("nx-")
        ]
        if not found:
            raise CollectError(f"There are no Python packages in {packages}.")
    for package in found:
        yield Notice(
            name=package.name,
            version=package.version,
            licence=READ_BY_HAND.get(package.name.lower()) or licence_of(package),
            found_in=APP,
            url=f"https://pypi.org/project/{_name(package)}/{package.version}/",
            texts=texts.files(_licence_files(package)),
        )


def _name(package: Distribution) -> str:
    return re.sub(r"[-_.]+", "-", package.name).lower()


def _licence_files(package: Distribution) -> list[Path]:
    """https://packaging.python.org/en/latest/specifications/recording-installed-packages/"""
    named = [
        file
        for file in package.files or []
        if _IS_LICENCE.search(file.name) or ".dist-info/licenses/" in file.as_posix()
        if file.suffix not in {".py", ".pyc", ".pyi", ".so", ".pyd"}
    ]
    official = [file for file in named if ".dist-info/" in file.as_posix()]
    located = [Path(str(file.locate())) for file in official or named]
    return [file for file in located if file.is_file()]


def _npm_packages(root: Path, complete: bool, texts: _Texts) -> Iterator[Notice]:
    for part in parts.npm_lock(root):
        if not part.ships_in or part.name == "electron":
            continue
        store = root / "node_modules" / ".pnpm"
        folder = next(
            (
                place / "node_modules" / part.name
                for place in store.glob(f"{part.name.replace('/', '+')}@{part.version}*")
                if re.fullmatch(r"(_.*)?", place.name.partition(f"@{part.version}")[2])
            ),
            None,
        )
        if folder is None or not (folder / "package.json").is_file():
            if complete:
                raise CollectError(f"{part} is not installed. Run `uv run nx setup`.")
            continue
        yield Notice(
            name=part.name,
            version=part.version,
            licence=str(
                json.loads((folder / "package.json").read_text("utf-8")).get("license", "")
            ),
            found_in=APP,
            url=f"https://www.npmjs.com/package/{part.name}/v/{part.version}",
            texts=texts.files(
                it for it in folder.iterdir() if it.is_file() and _IS_LICENCE.search(it.name)
            ),
        )


def _electron(root: Path, complete: bool, texts: _Texts) -> Iterator[Notice]:
    package = root / ELECTRON / "package.json"
    listing = root / ELECTRON / "dist" / "LICENSES.chromium.html"
    if not listing.is_file():
        if complete:
            raise CollectError(f"{listing} is missing. Run `uv run nx setup`.")
        return
    data = json.loads(package.read_text("utf-8"))
    yield Notice(
        name="Electron",
        version=data["version"],
        licence=data["license"],
        found_in=APP,
        url="https://www.electronjs.org/",
        texts=texts.files([listing.with_name("LICENSE")]),
    )
    yield from chromium(listing.read_text("utf-8"), texts.add)


def chromium(page: str, add: Callable[[str], str]) -> list[Notice]:
    """The parts of Chromium and Node.js, from the page that comes with Electron."""
    found = [
        Notice(
            name=html.unescape(item["name"]),
            found_in=CHROMIUM,
            url=url if (url := html.unescape(item["url"] or "")).startswith("https://") else "",
            texts=(add(html.unescape(item["text"])),),
        )
        for item in _PRODUCT.finditer(page)
    ]
    expected = page.count('class="product"')
    if not found or len(found) != expected:
        raise CollectError(f"Read {len(found)} of {expected} parts of Chromium.")
    return found


def _built_in(texts: _Texts) -> Iterator[Notice]:
    data = tomllib.loads((_HERE / "built_in.toml").read_text("utf-8"))
    for part in data["part"]:
        yield Notice(
            name=f"{part['name']}, in {part['inside']}",
            licence=part["licence"],
            found_in=APP,
            url=part["url"],
            texts=texts.files([_HERE / "notices" / f"{part['text']}.txt"]),
        )


def _packs(root: Path) -> Iterator[Notice]:
    """The packs come later, from their publishers, and bring their own texts."""
    listed: dict[tuple[Product, str, str], Part] = {}
    for part in parts.packs(root):
        for product in part.ships_in:
            listed.setdefault((product, part.key, part.version), part)
    for (product, _, version), part in listed.items():
        yield Notice(
            name=part.name.removeprefix("https://github.com/"),
            version=version.removeprefix("v"),
            licence=part.licence,
            found_in=PACKS[product],
            url=part.name if part.kind is Kind.GIT else _page(part),
        )


def _page(part: Part) -> str:
    return f"https://pypi.org/project/{part.name}/" if part.kind is Kind.PYPI else ""
