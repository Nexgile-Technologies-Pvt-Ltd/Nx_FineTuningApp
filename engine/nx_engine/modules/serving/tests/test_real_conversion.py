"""The real converter, with random mini models. See `real_pack.py` for how to run it."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from nx_engine.contracts.serving import NotSupportedError, NotTrustedError
from nx_engine.core.db import Database
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.serving.conversion import AdapterSource, Converter, Precision
from nx_engine.modules.serving.readable import Readable

from .real_pack import NEEDS_PACK, RealPack, local, make_models

pytestmark = NEEDS_PACK


@pytest.fixture(scope="module")
def compute() -> RealPack:
    return RealPack()


@pytest.fixture(scope="module")
def models(compute: RealPack, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_models(compute, tmp_path_factory.mktemp("Modelle ä"))


@pytest.fixture
def converter(compute: RealPack, workspace: Database, tmp_path: Path) -> Converter:
    folder = tmp_path / "Dateien für Modelle"
    files = Readable(lambda: FakeSecurity().files)
    return Converter(lambda: compute, workspace.session, workspace.read_session, folder, files)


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
