"""The real converter and the real llama.cpp server, with random mini models.

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist

`NX_PACK_FOLDER` is the folder `packs` of an app that has the pack "Model server"
installed. `test_real_model_server_pack.py` in `compute` installs one from its real
addresses and leaves it there."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.compute import InstalledPack, PackKind
from nx_engine.contracts.registry import weights_digest
from nx_engine.contracts.serving import NotSupportedError, NotTrustedError
from nx_engine.core.db import Database
from nx_engine.fakes.compute import FakeCompute
from nx_engine.modules.serving.conversion import AdapterSource, Converter, Precision

FOLDER = Path(os.environ.get("NX_PACK_FOLDER", "missing")) / "model_server"

pytestmark = [
    pytest.mark.skipif(os.environ.get("NX_PACK_TESTS") != "1", reason="set NX_PACK_TESTS=1"),
    pytest.mark.timeout(600),
]


class RealPack(FakeCompute):
    """The programs of an installed pack, started directly."""

    def __init__(self) -> None:
        super().__init__()
        self.root = max(p for p in FOLDER.iterdir() if (p / "pack.json").is_file())
        listed = json.loads((self.root / "pack.json").read_bytes())["programs"]
        self.paths = {name: self.root / path for name, path in listed.items()}
        self.commands = {name: [str(path)] for name, path in self.paths.items()}

    def require_pack(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        assert kind is PackKind.MODEL_SERVER
        return InstalledPack(kind=kind, version=self.root.name, root=self.root, programs=self.paths)


@pytest.fixture(scope="module")
def compute() -> RealPack:
    return RealPack()


@pytest.fixture(scope="module")
def models(compute: RealPack, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("Modelle ä")
    script = Path(__file__).with_name("make_mini_models.py")
    subprocess.run([str(compute.paths["python"]), "-I", str(script), str(folder)], check=True)
    return folder


@pytest.fixture
def converter(compute: RealPack, workspace: Database, tmp_path: Path) -> Converter:
    folder = tmp_path / "Dateien für Modelle"
    return Converter(lambda: compute, workspace.session, workspace.read_session, folder)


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


def adapter(folder: Path) -> AdapterSource:
    weights = folder / "adapter_model.safetensors"
    return AdapterSource(
        digest=hashlib.sha256(weights.read_bytes()).hexdigest(),
        open_weights=lambda: weights.open("rb"),
        config=json.loads((folder / "adapter_config.json").read_text()),
    )


def test_a_model_and_an_adapter_become_gguf_files(converter: Converter, models: Path) -> None:
    base = local(models / "base")
    full = converter.model(base)
    assert full.path.read_bytes()[:4] == b"GGUF"
    small = converter.model(base, Precision.Q8)
    assert small.size_bytes < full.size_bytes
    tuned = converter.adapter(adapter(models / "adapter"), base)
    assert tuned.path.read_bytes()[:4] == b"GGUF"


def test_a_model_that_wants_to_run_its_own_code(
    converter: Converter, models: Path, tmp_path: Path
) -> None:
    """Its config names code. Even if a file with code were there, it would not run."""
    folder = tmp_path / "with code"
    folder.mkdir()
    for file in (models / "base").iterdir():
        (folder / file.name).write_bytes(file.read_bytes())
    config = json.loads((folder / "config.json").read_text())
    config["model_type"] = "made_up"
    config["architectures"] = ["MadeUpForCausalLM"]
    config["auto_map"] = {"AutoConfig": "configuration_made_up.MadeUpConfig"}
    (folder / "config.json").write_text(json.dumps(config))
    (folder / "configuration_made_up.py").write_text("raise SystemExit('it ran')")
    with pytest.raises(NotTrustedError, match="configuration_made_up"):
        converter.model(local(folder))
    (folder / "configuration_made_up.py").unlink()
    with pytest.raises((NotTrustedError, NotSupportedError)):
        converter.model(local(folder))
