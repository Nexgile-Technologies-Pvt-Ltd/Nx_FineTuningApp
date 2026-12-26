"""What only a computer with a GPU can show, NVIDIA or Apple. #133, #134.

    NX_GPU_TESTS=1 NX_TRAINER_PYTHON=<python> uv run pytest -s \\
        engine/nx_engine/modules/compute/tests/test_real_gpu.py

`<python>` has the packages of the worker: that of the training pack, or of `uv sync` in
workers/trainer or workers/mlx. On a computer with several GPUs, set CUDA_VISIBLE_DEVICES=0."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from nx_engine.contracts.compute import InstalledPack, PackKind, RunState
from nx_engine.core.db import Database
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute.detect import detect
from nx_engine.modules.compute.memory import GB, text
from nx_engine.modules.compute.runs.manager import Limits, Runs
from nx_engine.modules.compute.runs.places import ThisComputer
from nx_engine.modules.compute.system import System

from .test_runs import wait_for

PYTHON = os.environ.get("NX_TRAINER_PYTHON")
IS_MAC = sys.platform == "darwin"
pytestmark = [
    pytest.mark.needs_gpu,
    pytest.mark.skipif(
        os.environ.get("NX_GPU_TESTS") != "1" or not PYTHON,
        reason="needs a GPU: set NX_GPU_TESTS=1 and NX_TRAINER_PYTHON",
    ),
    pytest.mark.timeout(600),
]
SAYS = """import json, sys
if sys.platform == "darwin":
    import mlx.core as mx
    info = mx.device_info()
    print(json.dumps([[info["device_name"], info["memory_size"]]]))
else:
    import torch
    cards = [torch.cuda.get_device_properties(n) for n in range(torch.cuda.device_count())]
    print(json.dumps([[card.name, card.total_memory] for card in cards]))
"""
HOLDS = """import sys, time
from pathlib import Path
shape = (2, 256, 1024, 1024)
if sys.platform == "darwin":
    import mlx.core as mx
    kept = mx.ones(shape, dtype=mx.float16)
    mx.eval(kept)
else:
    import torch
    kept = torch.ones(shape, dtype=torch.float16, device="cuda")
Path("holds.txt").write_text("1 GB")
while True:
    time.sleep(60)
"""


def _free(folder: Path) -> int:
    """Of the GPU. A Mac has one memory for everything."""
    machine = detect(System(), folder).machine
    free = machine.memory_free_bytes if IS_MAC else machine.gpus[0].memory_free_bytes
    assert free is not None
    return free


def test_the_app_finds_the_same_gpu_as_the_training_software(tmp_path: Path) -> None:
    said = subprocess.run([PYTHON or "", "-I", "-c", SAYS], capture_output=True, text=True)
    assert said.returncode == 0, said.stderr
    machine = detect(System(), tmp_path).machine
    print(f"\nThe app: {machine}\nThe training software: {said.stdout}")
    listed = [tuple(card) for card in json.loads(said.stdout)]
    able = [gpu for gpu in machine.gpus if gpu.can_train]
    assert len(able) == len(listed)
    for gpu, (name, total) in zip(able, listed, strict=True):
        assert name in gpu.name or machine.is_virtual
        found = machine.memory_total_bytes if IS_MAC else gpu.memory_total_bytes
        # The driver of NVIDIA keeps a little, which PyTorch does not see.
        assert found == pytest.approx(total, rel=0.03)


def test_a_worker_that_stops_responding_gives_the_memory_back(
    tmp_path: Path, workspace: Database
) -> None:
    python = Path(PYTHON or "")
    kind = PackKind.TRAINER_MLX if IS_MAC else PackKind.TRAINER
    pack = InstalledPack(
        kind=kind, version="1.0.0", root=python.parent, programs={"python": python}
    )
    place = ThisComputer(
        lambda kind, version: pack,
        lambda: {},
        lambda: None,
        command=lambda pack, job: [str(python), "-I", "-c", HOLDS],
    )
    security = FakeSecurity()
    limits = Limits(look_every=0.1, before_training=45)
    runs = Runs(
        workspace.session, workspace.read_session, lambda _: place, lambda: security, limits=limits
    )
    run_dir = tmp_path / "Lauf 1"
    run_dir.mkdir()
    before = _free(tmp_path)
    runs.submit(
        run_id="run-1",
        name="Stops responding",
        target_id="local",
        run_dir=run_dir,
        model_dir=tmp_path,
        pack=pack,
    )
    wait_for(lambda: (run_dir / "holds.txt").exists(), 40)
    during = _free(tmp_path)
    run = runs.join("run-1", 120)
    assert run.state is RunState.FAILED
    assert run.reason and "did not answer" in run.reason
    wait_for(lambda: _free(tmp_path) > during + 0.7 * GB, 30)
    after = _free(tmp_path)
    print(
        f"\nFree before: {text(before)}, while it was stuck: {text(during)}, after: {text(after)}"
    )
    assert before - during > 0.7 * GB
    runs.close()
