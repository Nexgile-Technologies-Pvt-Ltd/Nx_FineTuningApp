"""One real run on an NVIDIA GPU. It needs a card and a real, small model, so it runs only on request:

    NX_GPU_TESTS=1 NX_GPU_MODEL_DIR=<folder of a small instruction-tuned model> \
        uv run --extra cuda pytest tests/test_gpu.py -s

It prints the card, the driver and the memory, for the comment on the issue. The rows are made
up, so the result says nothing about quality.
"""

# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    EndEvent,
    ExitCode,
    MemoryEvent,
    Precision,
    RunFolder,
    StepEvent,
    Target,
    TargetKind,
    read_record,
)
from nx_trainer.testing import of

MODEL = os.environ.get("NX_GPU_MODEL_DIR", "")

pytestmark = [
    pytest.mark.needs_gpu,
    pytest.mark.skipif(
        os.environ.get("NX_GPU_TESTS") != "1" or not MODEL,
        reason="needs an NVIDIA GPU: set NX_GPU_TESTS=1 and NX_GPU_MODEL_DIR",
    ),
]


@pytest.mark.parametrize("bits", [16, 8, 4])
def test_a_real_model_trains_on_the_gpu(
    make_run: Callable[..., RunFolder], train: Any, bits: int
) -> None:
    folder = make_run(
        settings={"epochs": 10, "learning_rate": 1e-3, "max_length": 128},
        precision=Precision(weights_bits=bits),
        target=Target(kind=TargetKind.LOCAL_NVIDIA),
    )
    code, events = train(folder, Path(MODEL))
    end = events[-1]
    assert isinstance(end, EndEvent)
    assert code == ExitCode.SUCCEEDED, end.message
    losses = [event.loss for event in of(StepEvent, events) if event.loss is not None]
    assert losses[-1] < losses[0]
    record = read_record(folder)
    assert record is not None
    device = record.environment.devices[0]
    print(f"\n{bits} bits on {device}: {record.working_seconds:.0f} s, loss {losses[0]:.2f}")
    print(f"  to {losses[-1]:.2f}, {of(MemoryEvent, events)[-1]}")
