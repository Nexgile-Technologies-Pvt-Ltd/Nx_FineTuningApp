"""A run folder with a few made-up rows, prepared as `training` does it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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

COLOURS = ["red", "blue", "green", "white"]


def sample_rows(count: int = 16) -> list[dict[str, Any]]:
    return [
        {
            "row_id": f"row-{i}",
            "messages": [
                {"role": "user", "content": f"Sample form {i}: which colour?"},
                {"role": "assistant", "content": f"The colour is {COLOURS[i % 4]}."},
            ],
        }
        for i in range(count)
    ]


def prepare(
    folder: Path, *, kind: TargetKind = TargetKind.LOCAL_CPU, target_id: str | None = None,
    **settings: Any,
) -> RunSpec:  # fmt: skip
    values = {
        "epochs": 1,
        "learning_rate": 0.01,
        "batch_size": 4,
        "gradient_accumulation": 1,
        "max_length": 128,
    }
    spec = RunSpec(
        name="Sample run",
        base_model=BaseModelRef(id="sample/mini", commit="0" * 40),
        target=Target(kind=kind, id=target_id),
        stages=(
            Stage(
                method=Method.SFT,
                dataset=DatasetRef(version_id="sample-0", digest="0" * 64),
                settings=Settings(**(values | settings)),
            ),
        ),
    )
    run = RunFolder(folder)
    run.data.mkdir(parents=True, exist_ok=True)

    def write(name: str, rows: list[dict[str, Any]]) -> RowsFile:
        path = run.data / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return RowsFile(path=f"data/{name}", sha256=file_digest(path), rows=len(rows))

    inputs = RunInputs(
        run_id=folder.name,
        run_file_digest=spec.digest,
        stages=(
            StageInputs(
                train=write("train.jsonl", sample_rows()),
                validation=write("validation.jsonl", sample_rows(4)),
            ),
        ),
        code_version="test",
        sample=True,
    )
    write_atomic(run.run_file, dump_run_file(spec))
    write_atomic(run.inputs, inputs.model_dump_json(by_alias=True))
    return spec
