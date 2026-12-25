"""Stopping early and keeping the best checkpoint. Both workers run these tests.

The over-fit is planted. The questions of the validation rows are those of the training rows, and
their answers name another colour. So the loss falls while the model learns how an answer looks,
and rises as soon as it learns the answers by heart.
"""

# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from nx_engine.contracts.training import (
    CheckpointEvent,
    ControlCommand,
    ExitCode,
    RunFolder,
    StageEndEvent,
    StepEvent,
    ValidationEvent,
    clear_control,
    file_digest,
    read_record,
    write_control,
)

from nx_trainer import stage

from . import COLOURS, chat, of, sample_rows
from .checkpoints import after_step, codes, the_end

OVER_FIT: dict[str, Any] = {
    "settings": {"epochs": 12, "learning_rate": 0.01},
    "checks": {"every_steps": 3, "patience": 3},
}
"""16 rows, 4 in each step: 48 steps at the most."""


def other_colours(count: int = 16) -> list[dict[str, Any]]:
    return [
        chat(f"Sample form {i}: which colour?", f"The colour is {COLOURS[(i + 3) % 8]}.", f"v-{i}")
        for i in range(count)
    ]


def _losses(monkeypatch: pytest.MonkeyPatch, loss_at: Callable[[int], float]) -> None:
    """The checks give these values instead of what they measure."""
    before = stage.StageRun.report_check
    monkeypatch.setattr(
        stage.StageRun, "report_check", lambda self, step, *_: before(self, step, loss_at(step))
    )


def test_a_run_that_learns_by_heart_stops_and_an_earlier_checkpoint_is_the_result(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(sample_rows(), other_colours(), **OVER_FIT)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    end, steps, checks = the_end(events), of(StepEvent, events), of(ValidationEvent, events)
    assert end.code == "stopped_early"
    assert steps[-1].step == end.step
    assert end.step is not None
    assert end.step < steps[-1].total_steps

    lowest = min(checks, key=lambda check: check.loss or 0.0)
    assert lowest.step < end.step, "the best one is not the last one"
    assert [check.checks_without_improvement for check in checks[-3:]] == [1, 2, 3]
    # The planted over-fit: the training loss still falls while the other one rises.
    then = next(step for step in steps if step.step == lowest.step)
    assert steps[-1].loss is not None
    assert then.loss is not None
    assert steps[-1].loss < then.loss

    # Everybody names the same step: the events, the record and the files of the result.
    [outcome] = of(StageEndEvent, events)
    record = read_record(folder)
    assert record is not None
    assert record.adapter is not None
    assert {outcome.best_step, outcome.result_step, end.best_step, record.best_step} == {
        lowest.step
    }
    assert record.adapter.step == lowest.step
    kept = [event for event in of(CheckpointEvent, events) if event.step == lowest.step]
    source = folder.resolve(kept[-1].path)
    weights = next(folder.resolve(record.adapter.path).glob("*.safetensors"))
    assert file_digest(weights) == file_digest(source / weights.name)
    # The reason is in the record too.
    assert (record.code, record.message) == (end.code, end.message)
    assert [(it.code, it.steps, it.result_step) for it in record.stages] == [
        ("stopped_early", end.step, lowest.step)
    ]
    assert f"stopped at step {end.step}" in record.message
    assert f"from step {lowest.step}" in record.message


def test_early_stopping_can_be_turned_off(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _losses(monkeypatch, lambda step: 1.0 + abs(step - 4))
    folder = make_run(
        settings={"epochs": 3}, checks={"every_steps": 2, "patience": 1, "early_stopping": False}
    )
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert the_end(events).code == "finished"
    assert of(StepEvent, events)[-1].step == 12, "all steps"
    assert the_end(events).best_step == 4, "the best checkpoint is still the result"


def test_patience_goes_on_after_a_pause(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _losses(monkeypatch, lambda step: 1.0 + abs(step - 4))
    folder = make_run(settings={"epochs": 5}, checks={"every_steps": 2, "patience": 3})

    def pause(step: int) -> None:
        if step == 8:
            write_control(folder, ControlCommand.PAUSE)

    with monkeypatch.context() as patch:
        after_step(patch, pause)
        code, events = train(folder)
    assert code == ExitCode.PAUSED
    assert the_end(events).step == 9
    assert of(ValidationEvent, events)[-1].checks_without_improvement == 2
    clear_control(folder)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert the_end(events).code == "stopped_early"
    # Two checks before the pause, and one after it.
    assert the_end(events).step == 10
    assert [check.checks_without_improvement for check in of(ValidationEvent, events)] == [
        0,
        0,
        1,
        2,
        3,
    ]


def test_without_validation_rows_nothing_stops_early_and_the_run_says_so(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(sample_rows(), [], settings={"epochs": 2}, checks={"patience": 1})
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert "no_validation_rows" in codes(events)
    assert of(ValidationEvent, events) == []
    end = the_end(events)
    assert (end.code, end.step, end.best_step) == ("finished", 8, None)
    record = read_record(folder)
    assert record is not None
    assert record.adapter is not None
    assert record.adapter.step == 8
    assert record.stages[0].best_step is None


def test_few_validation_rows_give_a_warning(make_run: Callable[..., RunFolder], train: Any) -> None:
    code, events = train(make_run(sample_rows(), sample_rows(3), settings={"epochs": 1}))
    assert code == ExitCode.SUCCEEDED
    assert "few_validation_rows" in codes(events)


def test_when_the_first_check_is_the_best_one_the_run_says_that_training_did_not_help(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _losses(monkeypatch, lambda step: 1.0 + step)
    folder = make_run(settings={"epochs": 5}, checks={"every_steps": 2, "patience": 2})
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert "best_at_first_check" in codes(events)
    assert the_end(events).best_step == 2
