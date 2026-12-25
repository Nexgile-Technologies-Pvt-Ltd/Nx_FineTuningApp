"""Stopping early with TRL. Both workers share the first tests. Preference tuning is only here."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from nx_engine.contracts.training import (
    ControlCommand,
    ExitCode,
    Method,
    RunFolder,
    StageEndEvent,
    clear_control,
    read_record,
    write_control,
)
from nx_trainer.testing import of, sample_pairs, sample_rows
from nx_trainer.testing.checkpoints import after_step, the_end
from nx_trainer.testing.early_stop import *  # noqa: F403
from nx_trainer.testing.early_stop import other_colours


def test_the_record_says_for_each_part_why_it_ended(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first part learns by heart and stops early. The second one is paused in the middle, so
    another process writes the last record."""
    folder = make_run(
        checks={"every_steps": 3, "patience": 3},
        stages=[
            (Method.SFT, sample_rows(), other_colours(), {"epochs": 12}),
            (Method.DPO, sample_pairs(), sample_pairs(4), {"epochs": 1, "beta": 0.1}),
        ],
    )

    def pause(step: int) -> None:
        if (folder.adapter / "stage-0" / "nx_adapter.json").exists() and step == 1:
            write_control(folder, ControlCommand.PAUSE)

    with monkeypatch.context() as patch:
        after_step(patch, pause)
        code, _ = train(folder)
    assert code == ExitCode.PAUSED
    paused = read_record(folder)
    assert paused is not None
    assert [part.code for part in paused.stages] == ["stopped_early"]

    clear_control(folder)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    record = read_record(folder)
    assert record is not None
    assert [(part.stage, part.code) for part in record.stages] == [
        (0, "stopped_early"),
        (1, "finished"),
    ]
    assert record.stages[0] == paused.stages[0]
    assert record.stages[0].result_step < record.stages[0].steps
    assert record.stages[1].steps == the_end(events).step == 4
    assert [event.stage for event in of(StageEndEvent, events)] == [0, 1]
