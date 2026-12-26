"""Estimates beside real training runs on this computer: on its GPU, or on its processor when it
has none that can train. #136.

It trains a real model for a few steps, so it runs only when somebody asks for it:

    NX_TRAINER_PYTHON=<python with the packages of the worker>
    NX_TRAINER_MODEL=<folder with a small model as safetensors>
    uv run pytest -s engine/nx_engine/modules/compute/tests/test_real_estimates.py

It prints the report. The numbers of one run are in docs/decisions/E15.4.md."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    Compute,
    DoesNotFitError,
    InstalledPack,
    PackKind,
    RunState,
)
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.training import (
    BaseModelRef,
    DatasetRef,
    Method,
    RowsFile,
    RunFolder,
    RunInputs,
    RunSpec,
    Settings,
    Stage,
    StageInputs,
    Target,
    TargetKind,
    dump_run_file,
    file_digest,
    write_atomic,
)
from nx_engine.core import registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.modules.compute import service as module
from nx_engine.modules.compute.memory import MAC_SOFTWARE_BYTES, text
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.service import ComputeService

PYTHON, MODEL = os.environ.get("NX_TRAINER_PYTHON"), os.environ.get("NX_TRAINER_MODEL")
pytestmark = [
    pytest.mark.skipif(not (PYTHON and MODEL), reason="set NX_TRAINER_PYTHON and NX_TRAINER_MODEL"),
    pytest.mark.timeout(1800),
]
IS_MAC = sys.platform == "darwin"
HAS_NVIDIA = shutil.which("nvidia-smi") is not None
TARGET = (
    TargetKind.LOCAL_APPLE
    if IS_MAC
    else TargetKind.LOCAL_NVIDIA
    if HAS_NVIDIA
    else TargetKind.LOCAL_CPU
)
NOT_MEASURED = MAC_SOFTWARE_BYTES if IS_MAC else 0
"""MLX counts its own memory, and not Python beside it."""
WORDS = "The insured reports water damage in the kitchen after a pipe has burst at night. " * 200
RUNS: dict[str, dict[str, Any]] = {
    "short": {"batch_size": 1, "max_length": 512},
    "batch-of-4": {"batch_size": 4, "max_length": 512},
    "long": {"batch_size": 2, "max_length": 1024},
    "all-values-kept": {"batch_size": 2, "max_length": 512, "gradient_checkpointing": False},
}


@pytest.fixture
def app(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[ComputeService]:
    python = Path(PYTHON or "")
    kind = PackKind.TRAINER_MLX if IS_MAC else PackKind.TRAINER
    pack = InstalledPack(
        kind=kind, version="1.0.0", root=python.parent, programs={"python": python}
    )
    monkeypatch.setattr(Packs, "require", lambda self, kind, version=None: pack)
    found = module.create()
    registry.current().provide(Compute, cast(Compute, found))
    registry.current().provide(Catalogue, FakeCatalogue([]))
    yield found
    found.stop()


def _rows(letters: int) -> list[NewRow]:
    return [
        NewRow(
            kind=RowKind.CHAT,
            origin=RowOrigin.IMPORT,
            messages=(
                Message(role="user", content=f"Sample {n}: what happened?"),
                Message(role="assistant", content=WORDS[n : n + letters]),
            ),
        )
        for n in range(24)
    ]


def _start(app: ComputeService, folder: Path, name: str, settings: dict[str, Any]) -> RunState:
    datasets = FakeDatasets()
    registry.current().provide(Datasets, datasets)
    rows = _rows(settings["max_length"] * 6)
    version = datasets.create_draft(project_id="sample", name="Sample")
    datasets.add_rows(version.id, rows)
    version = datasets.freeze(version.id)
    spec = RunSpec(
        name=f"Sample {name}",
        base_model=BaseModelRef(id="sample/real", commit="0" * 40),
        target=Target(kind=TARGET),
        stages=(
            Stage(
                method=Method.SFT,
                dataset=DatasetRef(version_id=version.id, digest="0" * 64),
                settings=Settings(max_steps=5, gradient_accumulation=1, **settings),
            ),
        ),
    )
    run = RunFolder(folder / name)
    run.data.mkdir(parents=True)

    def write(file: str, some: list[NewRow]) -> RowsFile:
        lines = [
            {
                "row_id": f"row-{n}",
                "messages": [{"role": m.role, "content": m.content} for m in row.messages],
            }
            for n, row in enumerate(some)
        ]
        path = run.data / file
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        return RowsFile(path=f"data/{file}", sha256=file_digest(path), rows=len(some))

    inputs = RunInputs(
        run_id=name,
        run_file_digest=spec.digest,
        stages=(StageInputs(train=write("train.jsonl", rows)),),
        code_version="test",
        sample=True,
    )
    write_atomic(run.run_file, dump_run_file(spec))
    write_atomic(run.inputs, inputs.model_dump_json(by_alias=True))
    app.submit(
        spec.model_dump(mode="json", by_alias=True),
        run_id=name,
        run_dir=folder / name,
        model_dir=Path(MODEL or ""),
    )
    ended = app._runs.join(name, 900)
    log = folder / name / "worker.log"
    assert ended.state is RunState.SUCCEEDED, (ended, log.read_text("utf-8")[-2000:])
    return ended.state


def test_estimates_beside_real_runs(app: ComputeService, tmp_path: Path) -> None:
    print(f"\nOn {TARGET.value}:")
    errors = {}
    for name, settings in RUNS.items():
        try:
            _start(app, tmp_path, name, settings)
        except DoesNotFitError as refused:
            print(f"| {name} | refused: {refused} |", flush=True)
            continue
        run = next(run for run in app.comparisons() if run.run_id == name)
        assert run.measured_bytes and run.error is not None and run.tokens_per_second
        print(
            f"| {name} | {text(run.estimated_bytes)} | {text(run.measured_bytes)} | "
            f"{run.error:+.0%} | {run.low_seconds} to {run.high_seconds} s | "
            f"{run.measured_seconds:.0f} s | {run.tokens_per_second:.0f} |",
            flush=True,
        )
        for part in run.parts:
            print(f"  {part.name}: {text(part.estimated_bytes)}, {text(part.measured_bytes or 0)}")
        errors[name] = (run.estimated_bytes - NOT_MEASURED) / run.measured_bytes - 1
    assert len(errors) >= 3
    assert all(abs(error) < 0.35 for error in errors.values()), errors
