"""For the tests with the real pack "Model server".

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <file> -p no:xdist

`NX_PACK_FOLDER` is the folder `packs` of an app that has the pack installed.
`compute/tests/test_real_pack.py` installs one from its real addresses, and leaves it there."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.compute import InstalledPack, PackKind
from nx_engine.contracts.registry import weights_digest
from nx_engine.fakes.compute import FakeCompute

FOLDER = Path(os.environ.get("NX_PACK_FOLDER", "missing")) / "model_server"

NEEDS_PACK = [
    pytest.mark.skipif(os.environ.get("NX_PACK_TESTS") != "1", reason="set NX_PACK_TESTS=1"),
    pytest.mark.timeout(600),
]

PATIENCE = timedelta(minutes=3)
"""On a Mac each server first compiles its programs for the GPU. That took 5 to 15 seconds on the
virtual Mac of GitHub, and longer with three servers at once."""


class RealPack(FakeCompute):
    """The programs of an installed pack, started directly."""

    def __init__(self) -> None:
        super().__init__()
        self.root = max(p for p in FOLDER.iterdir() if (p / "pack.json").is_file())
        listed = json.loads((self.root / "pack.json").read_bytes())["programs"]
        self.paths = {name: self.root / path for name, path in listed.items()}
        self.commands = {name: [str(path)] for name, path in self.paths.items()}

    def start_program(self, kind, program, arguments, **more):  # type: ignore[no-untyped-def]
        """Only in the trial on the branch: say everything."""
        if os.environ.get("NX_LOUD") and "-lv" in arguments:
            arguments = [*arguments]
            arguments[arguments.index("-lv") + 1] = "4"
        return super().start_program(kind, program, arguments, **more)

    def require_pack(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        assert kind is PackKind.MODEL_SERVER
        return InstalledPack(kind=kind, version=self.root.name, root=self.root, programs=self.paths)


def make_models(pack: RealPack, folder: Path) -> Path:
    """A random mini model, a random adapter, and both merged by PEFT."""
    script = Path(__file__).with_name("make_mini_models.py")
    subprocess.run([str(pack.paths["python"]), "-I", str(script), str(folder)], check=True)
    return folder


def local(folder: Path) -> LocalModel:
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    weights = {n: d for n, d in files.items() if n.endswith(".safetensors")}
    return LocalModel(
        model_id=folder.name,
        folder=folder,
        revision="0" * 40,
        files=files,
        weights_digest=weights_digest(weights),
    )
