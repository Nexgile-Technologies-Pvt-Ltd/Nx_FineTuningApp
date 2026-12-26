"""The real packs, from their real addresses. #134: "the tiny model trains through the
runner on Windows and on Linux".

They load about 0.4 GB each, so they run only when somebody asks for them:

    NX_PACK_TESTS=1 uv run pytest engine/nx_engine/modules/compute/tests/test_real_pack.py

With NX_PACK_FOLDER=<folder> the pack for running models stays there, for the tests of
`serving`, and so does the trained adapter with its base model, in the folder `trained`.

The app chooses the training pack for this computer: with CUDA beside an NVIDIA GPU that can train,
with MLX on a Mac, else the one for the processor. The training then runs there too."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    GpuVendor,
    PackKind,
    PackState,
    RunState,
)
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.training import RunFolder, TargetKind, read_record
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.probe import Probe
from nx_engine.modules.compute.runs.manager import Runs
from nx_engine.modules.compute.runs.places import LOG, ThisComputer
from nx_engine.modules.compute.settings import MemorySettings
from nx_engine.modules.compute.tests.sample_run import prepare

pytestmark = [
    pytest.mark.skipif(os.environ.get("NX_PACK_TESTS") != "1", reason="set NX_PACK_TESTS=1"),
    pytest.mark.timeout(1800),
]


IS_MAC = sys.platform == "darwin"


@pytest.fixture
def security(workspace: Database) -> Security:
    """The real one, so that these tests also see that its rules let the packs through."""
    return registry.get(Security)


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    kept = os.environ.get("NX_PACK_FOLDER")
    folder = Path(kept) if kept else tmp_path / "Zusätzliche Pakete"
    yield folder


@pytest.fixture
def probe(tmp_path: Path) -> Probe:
    return Probe(MemorySettings(), tmp_path)


@pytest.fixture
def packs(folder: Path, tmp_path: Path, security: Security, probe: Probe) -> Packs:
    kept = os.environ.get("NX_PACK_FOLDER")
    key = Path(kept or tmp_path) / "development.key"
    lists = PackLists(development_key=key)
    store = PackStore(
        folder,
        lambda: security.egress.client(EgressPurpose.PACK_DOWNLOAD),
        lists.keys,
        probe=probe.report,
    )
    return Packs(store, lists, probe.report, lambda: security)


def test_the_pack_for_running_models(packs: Packs, folder: Path) -> None:
    kind = PackKind.MODEL_SERVER
    if packs.status(kind).state is not PackState.READY:
        packs.install(kind)
    status = packs.wait(kind, 1500)
    assert status.state is PackState.READY, status.reason
    programs = packs.require(kind).programs
    said = subprocess.run(
        [str(programs["llama-server"]), "--version"], capture_output=True, text=True, timeout=60
    )
    assert said.returncode == 0, said.stderr
    assert "version" in said.stdout + said.stderr


def test_the_pack_for_reading_documents(packs: Packs) -> None:
    """The tests of `sources` read with it: docs/decisions/E08.5.md."""
    kind = PackKind.DOCUMENTS
    if packs.status(kind).state is not PackState.READY:
        packs.install(kind)
    status = packs.wait(kind, 1500)
    assert status.state is PackState.READY, status.reason
    pack = packs.require(kind)
    words = "import docling.document_converter, rapidocr, torch, torchvision, cv2"
    said = subprocess.run(
        [str(pack.programs["python"]), "-I", "-c", words], capture_output=True, timeout=300
    )
    assert said.returncode == 0, said.stderr
    assert len(list((pack.root / "models").rglob("*.safetensors"))) == 14


def test_install_train_and_remove(
    packs: Packs,
    folder: Path,
    tmp_path: Path,
    workspace: Database,
    security: Security,
    probe: Probe,
) -> None:
    kind = PackKind.TRAINER_MLX if IS_MAC else PackKind.TRAINER
    packs.install(kind)
    status = packs.wait(kind, 1500)
    assert status.state is PackState.READY, status.reason
    pack = packs.require(kind)
    gpu = probe.report().chosen_gpu
    has_nvidia = gpu is not None and gpu.vendor is GpuVendor.NVIDIA and gpu.can_train
    assert IS_MAC or pack.version.endswith("-cpu") is not has_nvidia
    target = TargetKind.LOCAL_NVIDIA if has_nvidia else TargetKind.LOCAL_CPU
    target = TargetKind.LOCAL_APPLE if IS_MAC else target

    model = tmp_path / "Mini model ä"
    script = Path(__file__).with_name("make_mini_model.py")
    python = str(pack.programs["python"])
    subprocess.run([python, "-I", str(script), str(model)], check=True, timeout=300)

    run_dir = tmp_path / "Lauf 1"
    spec = prepare(run_dir, kind=target)
    here = ThisComputer(packs.require, security.egress.worker_environment, lambda: gpu)
    runs = Runs(workspace.session, workspace.read_session, lambda target: here, lambda: security)
    runs.submit(
        run_id="run-1",
        name=spec.name,
        target_id=LOCAL_TARGET_ID,
        run_dir=run_dir,
        model_dir=model,
        pack=pack,
    )
    run = runs.join("run-1", 900)
    log = run_dir / LOG
    said = log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.exists() else ""
    assert run.state is RunState.SUCCEEDED, (run, said)
    events = runs.events("run-1")
    assert [e.data["type"] for e in events].count("step") == 4
    result = RunFolder(run_dir).resolve(events[-1].data["adapter"])  # type: ignore[arg-type]
    weights = "adapters.safetensors" if IS_MAC else "adapter_model.safetensors"
    assert (result / weights).stat().st_size > 0
    record = read_record(RunFolder(run_dir))
    assert record is not None
    print(record.environment.model_dump_json(indent=1))
    assert record.environment.packages["mlx" if IS_MAC else "torch"]
    if kept := os.environ.get("NX_PACK_FOLDER"):
        trained = Path(kept) / "trained"
        shutil.rmtree(trained, ignore_errors=True)
        shutil.copytree(model, trained / "base")
        shutil.copytree(result, trained / "adapter")

    # Python wrote its own files into the pack. They have to go too.
    assert any(pack.root.rglob("__pycache__"))
    packs.remove(kind, pack.version)
    assert not pack.root.exists()
    assert not (folder / kind.value).exists()
