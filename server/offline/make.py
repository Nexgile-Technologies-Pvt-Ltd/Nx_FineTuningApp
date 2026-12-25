"""Makes a bundle. Runs on our side, in the release build. The customer never needs it.

    uv run python -m server.offline.make bundle.toml --to dist/bundle

`bundle.toml` says what goes in:

    version = "1.0.0"
    server = "nx-server:1.0.0"               # an image that docker has
    packs = ["dist/gpu_server-linux-x86_64.nxpack"]
    licences = ["dist/licences"]             # files and folders

    [[models]]
    id = "qwen3-8b"                          # its ID in the catalogue
    role = "base model"                      # or teacher, judge
    folder = "dist/models/qwen3-8b"          # safetensors, never code

The key for the signature comes from `NX_RELEASE_KEY` and `NX_RELEASE_KEY_PASSWORD`, as for every release
(docs/decisions/E20.5.md). Without them this is a test build, and the tool of the customer says so.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipapp
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from nx_engine.modules.security.supply import release, signing

from .nx_bundle.bundle import BLOCK, LIST, SCHEMA, SIGNATURE, digest_of
from .nx_bundle.registry import IMAGES, INDEX, INDEXES, NAME

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
TOOL = "nx-bundle.pyz"
MODELS = "nx-models"
INSIDE = "bundle"
"""The folder in the image with the models."""
ALLOWED = (".safetensors", ".json", ".txt", ".md", ".jinja", ".model", ".vocab", ".merges")
"""NFR-10: no code and no pickle files. `LICENSE` and `NOTICE` have no ending."""
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
LAYER = "application/vnd.oci.image.layer.v1.tar"


class MakeError(Exception):
    """The bundle cannot be made."""


@dataclass(frozen=True)
class Model:
    """A model for the bundle."""

    id: str
    role: str
    folder: Path

    def files(self) -> list[Path]:
        """Its files. Raises MakeError when one of them may not be shipped."""
        found = sorted(it for it in self.folder.rglob("*") if it.is_file())
        for file in found:
            if file.suffix and file.suffix.lower() not in ALLOWED:
                raise MakeError(
                    f"{file} is not allowed in a bundle: only safetensors, JSON and text."
                )
        if not any(file.suffix == ".safetensors" for file in found):
            raise MakeError(f"There are no safetensors in {self.folder}.")
        return found


class Layout:
    """The folder `images/`: every file under its digest, so two images share what is the same."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.blobs = folder / "blobs/sha256"
        self.blobs.mkdir(parents=True)
        self.about: dict[str, str] = {}
        self._images: list[dict[str, Any]] = []

    def path(self, digest: str) -> Path:
        """The file with this content."""
        return self.blobs / digest.removeprefix("sha256:")

    def read(self, digest: str) -> Any:
        """A list or a configuration."""
        return json.loads(self.path(digest).read_bytes())

    def add(self, content: bytes, about: str) -> dict[str, Any]:
        """Store something small."""
        name = hashlib.sha256(content).hexdigest()
        (self.blobs / name).write_bytes(content)
        self.about.setdefault(name, about)
        return {"digest": f"sha256:{name}", "size": len(content)}

    def add_file(self, file: Path, name: str, about: str) -> dict[str, Any]:
        """Store a file as a layer of its own, at this place in the image."""
        partial = self.blobs / "partial"
        with file.open("rb") as content, partial.open("wb") as target:
            _write_layer(target, name, content, file.stat().st_size)
        digest = digest_of(partial)
        partial.rename(self.blobs / digest)
        self.about[digest] = about
        return {
            "mediaType": LAYER,
            "digest": f"sha256:{digest}",
            "size": self.path(digest).stat().st_size,
        }

    def take(self, image: str) -> dict[str, Any]:
        """Take an image over from docker, for Linux only. Returns its entry for the index."""
        with tempfile.TemporaryDirectory(dir=self.folder) as scratch:
            archive = Path(scratch, "image.tar")
            subprocess.run(["docker", "save", image, "-o", str(archive)], check=True)
            with tarfile.open(archive) as saved:
                saved.extractall(scratch, filter="data")
            there = Path(scratch, "blobs/sha256")
            [saved_as] = json.loads(Path(scratch, "index.json").read_text(encoding="utf-8"))[
                "manifests"
            ]
            for file in there.iterdir():
                if not (self.blobs / file.name).exists():
                    shutil.move(file, self.blobs / file.name)
        entry: dict[str, Any] = {key: saved_as[key] for key in ("mediaType", "digest", "size")}
        if entry["mediaType"] in INDEXES:
            # What docker keeps names other systems as well, and notes about the build. They are not in the file.
            kept = [
                one
                for one in self.read(entry["digest"])["manifests"]
                if one.get("platform", {}).get("os") == "linux"
                and self.path(one["digest"]).exists()
            ]
            if not kept:
                raise MakeError(f"{image} has nothing for Linux.")
            entry = kept[0]
            if len(kept) > 1:
                index = {"schemaVersion": 2, "mediaType": INDEX, "manifests": kept}
                entry = {"mediaType": INDEX, **self.add(json.dumps(index).encode(), image)}
        return entry

    def name(self, entry: Mapping[str, Any], repository: str, tag: str) -> dict[str, str]:
        """Give an image its name."""
        named = {**entry, "annotations": {NAME: f"{repository}:{tag}"}}
        self._images.append(named)
        return {"repository": repository, "tag": tag, "digest": entry["digest"]}

    def finish(self) -> None:
        """Write the index, and remove what no image uses."""
        index = {"schemaVersion": 2, "mediaType": INDEX, "manifests": self._images}
        (self.folder / "index.json").write_text(
            json.dumps(index, indent=2) + "\n", encoding="utf-8"
        )
        (self.folder / "oci-layout").write_text(
            '{"imageLayoutVersion": "1.0.0"}\n', encoding="utf-8"
        )
        used: set[str] = set()
        for entry in self._images:
            self._walk(entry, entry["annotations"][NAME], used)
        for file in self.blobs.iterdir():
            if file.name not in used:
                file.unlink()

    def _walk(self, entry: Mapping[str, Any], image: str, used: set[str]) -> None:
        def note(digest: str, what: str) -> None:
            used.add(digest.removeprefix("sha256:"))
            self.about.setdefault(digest.removeprefix("sha256:"), f"{what} of {image}")

        note(entry["digest"], "the list")
        data = self.read(entry["digest"])
        for one in data.get("manifests", ()):
            self._walk(one, image, used)
        if "config" in data:
            note(data["config"]["digest"], "the settings")
            for number, layer in enumerate(data["layers"], 1):
                note(layer["digest"], f"layer {number}")


def _write_layer(target: BinaryIO, name: str, content: BinaryIO, size: int) -> None:
    """One file, and the folders above it. The same file gives the same layer on every day."""
    with tarfile.open(
        mode="w|", fileobj=target, bufsize=BLOCK, format=tarfile.PAX_FORMAT
    ) as archive:
        folders = Path(name).parents
        for folder in reversed(folders[:-1]):
            info = tarfile.TarInfo(folder.as_posix())
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            archive.addfile(info)
        info = tarfile.TarInfo(name)
        info.size, info.mode = size, 0o644
        archive.addfile(info, content)


def _with_models(
    layout: Layout, server: Mapping[str, Any], models: Sequence[Model], packs: Sequence[Path]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """An image like that of the server, with the models and packs in it. The nodes share what is the same."""
    if server["mediaType"] in INDEXES:
        raise MakeError(
            "The image of the server is for more than one processor. Make a bundle for each."
        )
    manifest = layout.read(server["digest"])
    config = layout.read(manifest["config"]["digest"])
    contents: dict[str, Any] = {"models": [], "packs": [], "files": []}
    layers = []

    def add(file: Path, name: str, about: str) -> None:
        layers.append(layout.add_file(file, f"{INSIDE}/{name}", about))
        size, digest = file.stat().st_size, digest_of(file)
        contents["files"].append({"path": name, "size": size, "sha256": digest})

    for model in models:
        contents["models"].append(
            {"id": model.id, "role": model.role, "folder": f"models/{model.id}"}
        )
        for file in model.files():
            name = file.relative_to(model.folder).as_posix()
            add(file, f"models/{model.id}/{name}", f"{model.id}: {name}")
    for pack in packs:
        contents["packs"].append({"kind": _kind_of(pack), "path": f"packs/{pack.name}"})
        add(pack, f"packs/{pack.name}", f"the add-on pack {pack.name}")
    with tempfile.TemporaryDirectory() as scratch:
        listed = Path(scratch, "contents.json")
        listed.write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")
        layers.append(layout.add_file(listed, f"{INSIDE}/contents.json", "the list of the models"))
    config["rootfs"]["diff_ids"] += [layer["digest"] for layer in layers]
    config["history"] = [
        *config.get("history", ()),
        *({"created_by": "nx-bundle", "comment": "a file of the bundle"} for _ in layers),
    ]
    new = {
        "schemaVersion": 2,
        "mediaType": MANIFEST,
        "config": {
            "mediaType": manifest["config"]["mediaType"],
            **layout.add(json.dumps(config).encode(), "the settings of the image with the models"),
        },
        "layers": [*manifest["layers"], *layers],
    }
    about = "the list of the image with the models"
    return {"mediaType": MANIFEST, **layout.add(json.dumps(new).encode(), about)}, contents


def _kind_of(pack: Path) -> str:
    import zipfile

    with zipfile.ZipFile(pack) as file:
        return str(json.loads(file.read("pack.json"))["kind"])


def make(
    plan: Path, target: Path, *, now: datetime, build: release.Build, key: bytes | None
) -> Path:
    """Write the bundle into a new folder."""
    wanted = tomllib.loads(plan.read_text(encoding="utf-8"))
    version = wanted["version"]
    target.mkdir(parents=True)
    models = [
        Model(it["id"], it["role"], plan.parent / it["folder"]) for it in wanted.get("models", ())
    ]
    layout = Layout(target / IMAGES)
    server = layout.take(wanted["server"])
    images = {"server": layout.name(server, "nx-server", version)}
    packs = [plan.parent / pack for pack in wanted.get("packs", ())]
    contents: dict[str, Any] = {}
    if models or packs:
        entry, contents = _with_models(layout, server, models, packs)
        images["models"] = layout.name(entry, MODELS, version)
    layout.finish()
    chart = [
        "helm",
        "package",
        str(ROOT / "server/chart"),
        "--version",
        version,
        "--app-version",
        version,
    ]
    subprocess.run([*chart, "-d", str(target / "chart")], check=True, stdout=subprocess.DEVNULL)
    _licences(target / "licences", [plan.parent / it for it in wanted.get("licences", ())], models)
    about = {f"{IMAGES}/blobs/sha256/{name}": text for name, text in layout.about.items()}
    files = [
        {
            "path": (name := file.relative_to(target).as_posix()),
            "size": file.stat().st_size,
            "sha256": digest_of(file),
            **({"about": about[name]} if name in about else {}),
        }
        for file in sorted(target.rglob("*"))
        if file.is_file()
    ]
    data = {
        "schema": SCHEMA,
        "product": "Nx FineTuningApp",
        "version": version,
        "test_build": key is None,
        "commit": build.commit,
        "build_run": build.run,
        "made_at": now.isoformat(timespec="seconds"),
        "chart": f"chart/nx-server-{version}.tgz",
        "images": images,
        "models": contents.get("models", []),
        "packs": contents.get("packs", []),
        "files": files,
    }
    content = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()
    (target / LIST).write_bytes(content)
    if key is not None:
        private = signing.open_key(key, os.environ["NX_RELEASE_KEY_PASSWORD"])
        (target / SIGNATURE).write_bytes(signing.sign(content, private, signing.read_keys()))
    return target


def _licences(target: Path, given: Sequence[Path], models: Sequence[Model]) -> None:
    target.mkdir()
    for source in given:
        if source.is_dir():
            shutil.copytree(source, target / source.name)
        else:
            shutil.copy(source, target)
    for model in models:
        texts = [it for it in model.files() if it.name.upper().startswith(("LICEN", "NOTICE"))]
        if not texts:
            raise MakeError(
                f"The licence of {model.id} is missing: add its LICENSE file to {model.folder}."
            )
        for text in texts:
            shutil.copy(text, target / f"{model.id}-{text.name}")


def make_tool(target: Path, keys: Path = signing.TRUSTED) -> Path:
    """Write the tool of the customer as one file. It trusts the keys of our releases."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(
            HERE / "nx_bundle",
            Path(folder, "nx_bundle"),
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copy(keys, Path(folder, "nx_bundle/keys.json"))
        start = "import sys\nfrom nx_bundle.__main__ import main\nsys.exit(main())\n"
        Path(folder, "__main__.py").write_text(start, encoding="utf-8")
        with io.BytesIO() as made:
            zipapp.create_archive(folder, made, "/usr/bin/env python3", compressed=True)
            target.write_bytes(made.getvalue())
    target.chmod(0o755)
    return target


def main() -> None:
    """Make the bundle, and the tool beside it."""
    parser = argparse.ArgumentParser(description="Makes a bundle for a network without internet.")
    parser.add_argument("plan", type=Path)
    parser.add_argument("--to", type=Path, required=True, help="a new folder")
    given = parser.parse_args()
    key = os.environ.get("NX_RELEASE_KEY")
    try:
        build = release.this_build()
        folder = make(
            given.plan,
            given.to,
            now=datetime.now(UTC),
            build=build,
            key=key.encode() if key else None,
        )
    except (MakeError, release.ReleaseError, signing.SigningError) as error:
        sys.exit(str(error))
    make_tool(folder.parent / TOOL)


if __name__ == "__main__":
    main()
