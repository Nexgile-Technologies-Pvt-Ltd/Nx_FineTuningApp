"""A run never works longer than `RunInputs.max_seconds`. Both workers run these tests."""

# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    CheckpointEvent,
    EventReader,
    ExitCode,
    RunFolder,
    StageEndEvent,
    StepEvent,
    ValidationEvent,
    read_record,
)

from nx_trainer.session import OUT_OF_TIME, Session

from . import of
from .checkpoints import Worker, the_end

TWELVE_STEPS: dict[str, Any] = {"settings": {"epochs": 3}, "checks": {"every_steps": 4}}


def _a_second_for_each_step(monkeypatch: pytest.MonkeyPatch, limit: float) -> None:
    """The time that is left depends on the steps, and not on how fast this computer is. The
    worker asks before it has counted the step that just ended."""
    monkeypatch.setattr(Session, "seconds_left", property(lambda self: limit - self.step - 1))


def test_a_run_stops_in_time_with_a_check_and_a_result(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _a_second_for_each_step(monkeypatch, 7)
    folder = make_run(**TWELVE_STEPS)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    steps = of(StepEvent, events)
    # The last step takes the last second. How many fit before it depends on their real length.
    assert 5 <= steps[-1].step <= 7
    assert steps[-1].total_steps == 12
    assert of(ValidationEvent, events)[-1].step == steps[-1].step, "the last step is checked too"
    assert of(CheckpointEvent, events)[-1].step == steps[-1].step
    assert the_end(events).code == of(StageEndEvent, events)[-1].code == OUT_OF_TIME
    record = read_record(folder)
    assert record is not None
    assert record.adapter is not None
    assert "of 12" in record.message


def test_a_run_with_enough_time_is_not_touched(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    code, events = train(make_run(**TWELVE_STEPS, inputs={"max_seconds": 3600}))
    assert code == ExitCode.SUCCEEDED
    assert the_end(events).code == "finished"
    assert the_end(events).step == 12


def test_a_run_that_cannot_stop_by_itself_is_ended_at_the_limit(
    make_run: Callable[..., RunFolder], mini: Path, worker: Worker
) -> None:
    """Reading the libraries and the model takes longer than this limit."""
    folder = make_run(**TWELVE_STEPS, inputs={"max_seconds": 0.2})
    began = time.monotonic()
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            worker.module,
            "--run-dir",
            str(folder.path),
            "--model-dir",
            str(mini),
        ],
        env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == ExitCode.FAILED, done.stderr[-2000:]
    events = EventReader(folder.events).read()
    assert the_end(events).code == OUT_OF_TIME
    # The libraries can hold the interpreter for a moment, so it is not exact to the millisecond.
    assert the_end(events).elapsed_s < 2.0, f"the process took {time.monotonic() - began:.1f} s"
    assert of(StepEvent, events) == []
