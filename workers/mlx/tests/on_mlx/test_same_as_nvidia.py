"""One run file, on both workers. Only the target is different.

    NX_TRAINER_PYTHON=<python of workers/trainer> uv run --extra cpu pytest tests/on_mlx/test_same_as_nvidia.py

Both train on the processor here, because no computer has both kinds of GPU.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    EventReader,
    RowsEvent,
    RunFolder,
    StepEvent,
    Target,
    TargetKind,
    ValidationEvent,
    load_run_file,
)
from nx_trainer.testing import of, sample_rows

from .test_training import PATHS, end_of, on_a_mac

PYTHON = os.environ.get("NX_TRAINER_PYTHON")

__all__ = ["on_a_mac"]


@pytest.mark.skipif(not PYTHON, reason="set NX_TRAINER_PYTHON to the Python of workers/trainer")
def test_one_run_file_means_the_same_on_both(
    mini: Path, make_run: Callable[..., RunFolder], train: Any, on_a_mac: Any
) -> None:
    # Rows with answers of different length, and an uneven number of them.
    rows = sample_rows(15)
    rows[3]["messages"][1]["content"] += " That is a made-up sample answer, and a longer one."
    choices: dict[str, Any] = {
        "rows": rows,
        "settings": {"epochs": 2, "batch_size": 2, "gradient_accumulation": 2, "max_length": 48},
    }
    here = make_run(**choices, name="mlx", target=Target(kind=TargetKind.LOCAL_APPLE))
    there = make_run(**choices, name="torch")
    one, other = (load_run_file(folder.run_file) for folder in (here, there))
    assert one == other.model_copy(update={"target": one.target})

    train(here)
    done = subprocess.run(
        [str(PYTHON), "-m", "nx_trainer", "--run-dir", there.path, "--model-dir", mini],
        env=os.environ | {"PYTHONPATH": os.pathsep.join(map(str, PATHS))},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    mlx, torch = (EventReader(folder.events).read() for folder in (here, there))

    def same(kind: type[Any], *fields: str) -> None:
        values = [[tuple(getattr(e, f) for f in fields) for e in of(kind, x)] for x in (mlx, torch)]
        assert values[0] == values[1]

    same(
        RowsEvent,
        "train_rows",
        "validation_rows",
        "cut_rows",
        "dropped_rows",
        "longest_tokens",
        "total_tokens",
        "answer_tokens",
        "total_steps",
    )
    same(StepEvent, "step", "total_steps")
    same(ValidationEvent, "step")
    steps = [of(StepEvent, x) for x in (mlx, torch)]
    rates = [[e.learning_rate for e in x] for x in steps]
    assert rates[0] == pytest.approx(rates[1])
    assert steps[0][-1].tokens == steps[1][-1].tokens
    # The rows come in another order and the adapters start with other random numbers, so only
    # the way down is alike.
    checks = [[e.loss or 0.0 for e in of(ValidationEvent, x)] for x in (mlx, torch)]
    assert checks[0][0] == pytest.approx(checks[1][0], rel=0.25)
    assert all(x[-1] < x[0] for x in checks)
    assert end_of(mlx).state is end_of(torch).state
