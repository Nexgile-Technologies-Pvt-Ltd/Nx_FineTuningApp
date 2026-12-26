"""The add-on packs for the closed network, as the release build makes them.

A release has a signed list for each pack. The key for that is not made yet (#189), so the tests sign the lists with a
key of their own, and `with_packs.Dockerfile` puts lists and key into the image of the server. The training software
is the one for processors, which our lists have for tests only.
"""

from __future__ import annotations

import base64
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_engine.contracts.compute import PackKind
from nx_engine.modules.compute.packs.bundle import write_bundle
from nx_engine.modules.compute.packs.download import TIMEOUT
from nx_engine.modules.compute.packs.lists import FOLDER, PackLists
from nx_engine.modules.compute.packs.manifest import SignedManifest, sign
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.tests import sample_run

from .cluster import run

KEY = "tests"
MAKE_MODEL = Path(sample_run.__file__).with_name("make_mini_model.py")
"""Only the Python of the training software can run it."""
LISTS = {
    PackKind.TRAINER: "development/trainer-linux-x86_64-cpu.json",
    PackKind.MODEL_SERVER: "model_server-linux-x86_64.json",
}


@dataclass(frozen=True)
class Software:
    """What a release has for training and for running models."""

    lists: Path
    """The folder with the signed lists, for the image of the server."""
    files: list[Path]
    """The packs, for the bundle."""


def prepare(kept: Path, folder: Path, model: Path) -> Software:
    """Load both packs into `folder` and make a tiny model. `kept` keeps what was loaded for the next time."""
    lists = folder / "lists"
    offered = {it.manifest.kind: it for it in sign_lists(lists)}
    packs = store(kept, lists)
    files = [write(packs, signed, folder) for signed in offered.values()]
    make_model(packs, offered[PackKind.TRAINER], model)
    return Software(lists, files)


def build_image(image: str, lists: Path) -> str:
    """The same image with these lists. Returns its name."""
    file = Path(__file__).with_name("with_packs.Dockerfile")
    name = f"{image}-packs"
    run("docker", "build", "-q", "-f", file, "--build-arg", f"FROM={image}", "-t", name, lists)
    return name


def sign_lists(folder: Path) -> list[SignedManifest]:
    """Write the lists with a signature and the key that fits. Returns what is offered."""
    folder.mkdir(parents=True)
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    (folder / "keys.json").write_text(json.dumps({KEY: public}), encoding="utf-8")
    for name in LISTS.values():
        file = Path(shutil.copy(FOLDER / name, folder))
        file.with_name(f"{file.name}.sig").write_bytes(sign(file.read_bytes(), KEY, key))
    return list(PackLists(folder).all())


def store(folder: Path, lists: Path) -> PackStore:
    """Keeps in `folder` what was loaded, so that a second start is quick."""

    def client() -> httpx.Client:
        return httpx.Client(timeout=TIMEOUT, follow_redirects=True)

    return PackStore(folder, client, PackLists(lists).keys)


def write(packs: PackStore, signed: SignedManifest, folder: Path) -> Path:
    """Load a pack from its makers and write it into one file."""
    folder.mkdir(parents=True, exist_ok=True)
    return write_bundle(signed, packs.downloads, folder / f"{signed.manifest.kind.value}.nxpack")


def make_model(packs: PackStore, trainer: SignedManifest, folder: Path) -> None:
    """A tiny model with random weights, made with the training software itself."""
    # Its list has a new signature each time, so an installation of an earlier start does not count.
    shutil.rmtree(packs.root(PackKind.TRAINER, trainer.manifest.version), ignore_errors=True)
    run(packs.install(trainer).programs["python"], "-I", MAKE_MODEL, folder)
    (folder / "LICENSE").write_text("Made up for tests.\n", encoding="utf-8")
