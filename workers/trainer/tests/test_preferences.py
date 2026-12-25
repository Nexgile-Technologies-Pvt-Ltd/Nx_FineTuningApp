"""Preference tuning (DPO) with a tiny random model. It proves the path, and no quality."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import math
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    Adapter,
    BaseModelRef,
    CheckpointEvent,
    ControlCommand,
    EndEvent,
    EndState,
    Event,
    ExitCode,
    Method,
    RowsEvent,
    RunFolder,
    StartFrom,
    StepEvent,
    ValidationEvent,
    WarningEvent,
    file_digest,
    read_record,
    write_control,
)
from nx_trainer.stopping import RewardWatch
from nx_trainer.testing import of, sample_pairs, sample_rows

WEIGHTS = "adapter_model.safetensors"
Train = Callable[..., tuple[int, list[Event]]]

ANSWERS = {"epochs": 10, "batch_size": 8}
PAIRS = {"beta": 0.1, "epochs": 6, "batch_size": 4, "learning_rate": 0.002}


def both(make_run: Callable[..., RunFolder], name: str = "both", **pairs: Any) -> RunFolder:
    """Answers and then preferences, as one job."""
    answers, better = sample_rows(8), sample_pairs(10)
    return make_run(
        name=name,
        stages=[
            (Method.SFT, answers, answers, ANSWERS),
            (Method.DPO, better, better, PAIRS | pairs),
        ],
    )


def apart(
    make_run: Callable[..., RunFolder],
    begin: Path,
    name: str = "apart",
    *,
    digest: str | None = None,
    pairs: dict[str, Any] | None = None,
    **spec: Any,
) -> RunFolder:
    """Only the preferences, from the adapter of an earlier run."""
    better = sample_pairs(10)
    folder = make_run(
        name=name,
        stages=[(Method.DPO, better, better, PAIRS | (pairs or {}))],
        start_from=StartFrom(run_id="first", adapter_digest=digest or file_digest(begin / WEIGHTS)),
        inputs={"start_adapter": "start"},
        **spec,
    )
    shutil.copytree(begin, folder.path / "start")
    return folder


def steps_of(events: Sequence[Event], stage: int) -> list[StepEvent]:
    return [event for event in of(StepEvent, events) if event.stage == stage]


def end_of(events: Sequence[Event]) -> EndEvent:
    end = events[-1]
    assert isinstance(end, EndEvent), end
    return end


@pytest.fixture(scope="module")
def tuned(mini: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[RunFolder, list[Event]]:
    """A finished run with both parts. Tests only read it."""
    from functools import partial

    from nx_engine.contracts.training import EventReader
    from nx_trainer.session import run_worker
    from nx_trainer.testing import make_run_folder
    from nx_trainer.torch_backend import TorchBackend

    folder = both(partial(make_run_folder, tmp_path_factory.mktemp("both")))
    assert run_worker(folder.path, mini, TorchBackend) == ExitCode.SUCCEEDED
    return folder, EventReader(folder.events).read()


def rewards_by_hand(model_dir: Path, adapter: Path, reference: Path | None) -> tuple[float, float]:
    """The average rewards of the better and of the worse answers, without TRL."""
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_dir)

    def likely(folder: Path | None) -> list[list[float]]:
        model = AutoModelForCausalLM.from_pretrained(model_dir, dtype=torch.float32)
        if folder:
            model = PeftModel.from_pretrained(model, str(folder))
        model.eval()
        out = []
        for pair in sample_pairs(10):
            prompt = tokenizer.apply_chat_template(
                pair["prompt"], add_generation_prompt=True, return_dict=True
            )["input_ids"]
            sides = []
            for side in ("chosen", "rejected"):
                text = tokenizer.apply_chat_template([*pair["prompt"], *pair[side]], tokenize=False)
                # The line break after the last answer is not a part of it, but TRL counts
                # everything after the prompt, and so does the worker.
                ids = tokenizer(text, add_special_tokens=False, return_tensors="pt")["input_ids"]
                with torch.no_grad():
                    scores = torch.log_softmax(model(ids).logits[0, :-1], dim=-1)
                each = scores.gather(1, ids[0, 1:, None])[:, 0]
                sides.append(float(each[len(prompt) - 1 :].sum()))
            out.append(sides)
        return out

    now, before = likely(adapter), likely(reference)
    chosen, rejected = (
        sum(0.1 * (a[side] - b[side]) for a, b in zip(now, before, strict=True)) / len(now)
        for side in (0, 1)
    )
    return chosen, rejected


def test_the_margin_rises_and_starts_at_zero(tuned: tuple[RunFolder, list[Event]]) -> None:
    _, events = tuned
    steps = steps_of(events, 1)
    # Before the first step the adapter is its own reference.
    assert steps[0].margin == pytest.approx(0, abs=1e-3)
    assert steps[0].loss == pytest.approx(math.log(2), abs=1e-3)
    margins = [step.margin or 0.0 for step in steps]
    assert margins[-1] > 0.2
    assert sum(margins[-5:]) > sum(margins[5:10]) > sum(margins[:5])
    for step in steps:
        assert step.reward_chosen is not None
        assert step.reward_rejected is not None
        assert step.margin == pytest.approx(step.reward_chosen - step.reward_rejected, abs=1e-4)
    checks = [event for event in of(ValidationEvent, events) if event.stage == 1]
    assert [check.margin for check in checks] == sorted(check.margin or 0 for check in checks)
    assert all(event.margin is None for event in steps_of(events, 0)), "answers have no margin"


def test_the_numbers_are_those_that_somebody_calculates_by_hand(
    mini: Path, tuned: tuple[RunFolder, list[Event]]
) -> None:
    """10 pairs in batches of 4: the last batch is smaller, and each pair still counts once."""
    folder, events = tuned
    adapters = [folder.adapter / f"stage-{number}" for number in (0, 1)]
    chosen, rejected = rewards_by_hand(mini, adapters[1], adapters[0])
    best = end_of(events).best_step
    check = next(
        event
        for event in of(ValidationEvent, events)
        if event.stage == 1 and event.step == best and event.best
    )
    assert check.margin == pytest.approx(chosen - rejected, rel=0.05)


def test_the_second_part_goes_on_from_the_first_and_the_record_says_so(
    tuned: tuple[RunFolder, list[Event]],
) -> None:
    folder, events = tuned
    first, second = folder.adapter / "stage-0", folder.adapter / "stage-1"
    record = read_record(folder)
    assert record
    assert record.adapter
    assert record.adapter.path == "adapter/stage-1"
    assert record.adapter.started_from == file_digest(first / WEIGHTS)
    assert file_digest(second / WEIGHTS) != file_digest(first / WEIGHTS)
    assert record.start_from is None
    assert end_of(events).adapter == "adapter/stage-1"
    rows = [event for event in of(RowsEvent, events) if event.stage == 1]
    assert rows[0].train_rows == 10
    # The frozen copy is in no checkpoint, because it never changes.
    kept = [folder.resolve(e.path) for e in of(CheckpointEvent, events) if e.stage == 1]
    here = [path for path in kept if path.is_dir()]
    assert here
    assert not any((path / "ref").exists() for path in here)


def test_apart_gives_the_same_as_one_job(
    make_run: Callable[..., RunFolder], train: Train, tuned: tuple[RunFolder, list[Event]]
) -> None:
    folder, events = tuned
    adapter = folder.adapter / "stage-0"
    second = apart(make_run, adapter)
    code, more = train(second)
    assert code == ExitCode.SUCCEEDED
    assert [step.margin for step in steps_of(more, 0)] == [
        step.margin for step in steps_of(events, 1)
    ]
    record = read_record(second)
    assert record
    assert record.start_from == StartFrom(
        run_id="first", adapter_digest=file_digest(adapter / WEIGHTS)
    )
    assert record.adapter
    assert record.adapter.started_from == record.start_from.adapter_digest


def test_without_an_adapter_the_base_model_is_the_reference(
    mini: Path, make_run: Callable[..., RunFolder], train: Train
) -> None:
    better = sample_pairs(10)
    folder = make_run(stages=[(Method.DPO, better, better, PAIRS)])
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    steps = steps_of(events, 0)
    assert steps[0].margin == pytest.approx(0, abs=1e-3)
    assert (steps[-1].margin or 0) > 0.1
    record = read_record(folder)
    assert record
    assert record.adapter
    assert record.adapter.started_from is None


def test_a_pause_in_the_second_part_changes_nothing(
    make_run: Callable[..., RunFolder],
    train: Train,
    tuned: tuple[RunFolder, list[Event]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a resume, the reference is still the adapter that the part began with."""
    from nx_trainer.testing.checkpoints import after_step

    whole, events = tuned
    folder = apart(make_run, whole.adapter / "stage-0")

    def pause(step: int) -> None:
        if step == 7:
            write_control(folder, ControlCommand.PAUSE)

    with monkeypatch.context() as patch:
        after_step(patch, pause)
        code, _ = train(folder)
    assert code == ExitCode.PAUSED
    folder.control.unlink()
    code, more = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert [step.margin for step in steps_of(more, 0)] == [
        step.margin for step in steps_of(events, 1)
    ]
    assert file_digest(folder.adapter / "stage-0" / WEIGHTS) == file_digest(
        whole.adapter / "stage-1" / WEIGHTS
    )


def test_when_the_second_part_fails_the_first_adapter_stays(
    make_run: Callable[..., RunFolder], train: Train, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_trainer import stage

    report = stage.StageRun.report_step

    def breaks(self: Any, step: int, **values: Any) -> bool:
        if self.number == 1 and step == 3:
            values["loss"] = math.nan
        return report(self, step, **values)

    folder = both(make_run)
    with monkeypatch.context() as patch:
        patch.setattr(stage.StageRun, "report_step", breaks)
        code, events = train(folder)
    assert code == ExitCode.FAILED
    end = end_of(events)
    assert end.state is EndState.FAILED
    assert end.code == "not_a_number"
    assert end.stage == 1
    assert end.adapter == "adapter/stage-0"
    assert (folder.resolve(end.adapter) / WEIGHTS).is_file()
    # And the next run can begin with it.
    code, _ = train(apart(make_run, folder.resolve(end.adapter)))
    assert code == ExitCode.SUCCEEDED


def test_an_adapter_that_does_not_belong_here_is_refused(
    make_run: Callable[..., RunFolder], train: Train, tuned: tuple[RunFolder, list[Event]]
) -> None:
    adapter = tuned[0].adapter / "stage-0"
    other = BaseModelRef(id="sample/another", commit="1" * 40)
    cases: dict[str, dict[str, Any]] = {
        "adapter_of_another_model": {"base_model": other},
        "adapter_changed": {"digest": "sha256:" + "0" * 64},
        "adapter_does_not_fit": {"adapter": Adapter(rank=8, alpha=16)},
    }
    for code, change in cases.items():
        _, events = train(apart(make_run, adapter, code, **change))
        end = end_of(events)
        assert end.code == code
        assert end.next_step
        assert not of(StepEvent, events)


def test_an_adapter_on_the_output_layer_is_refused(
    make_run: Callable[..., RunFolder], train: Train
) -> None:
    pairs = sample_pairs(8)
    adapter = Adapter(target_modules=("q_proj", "lm_head"))
    _, events = train(make_run(stages=[(Method.DPO, pairs, pairs, PAIRS)], adapter=adapter))
    assert end_of(events).code == "adapter_on_the_output_layer"


def test_a_run_whose_rewards_both_fall_warns_once(
    make_run: Callable[..., RunFolder], train: Train, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pairs of two answers that the model has not learned, with far too large steps."""
    from nx_trainer import stage

    report = stage.StageRun.report_step

    def falling(self: Any, step: int, **values: Any) -> bool:
        values |= {"reward_chosen": -0.1 * step, "reward_rejected": -0.3 * step}
        return report(self, step, **values)

    monkeypatch.setattr(stage.StageRun, "report_step", falling)
    pairs = sample_pairs(8)
    settings = PAIRS | {"epochs": 15}
    code, events = train(make_run(stages=[(Method.DPO, pairs, pairs, settings)]))
    assert code == ExitCode.SUCCEEDED, "only a warning"
    warnings = [e for e in of(WarningEvent, events) if e.code == "both_rewards_fall"]
    assert [warning.step for warning in warnings] == [20]
    assert "bad run" in warnings[0].message


def watch(rewards: Sequence[tuple[float | None, float | None]]) -> list[int]:
    looked = RewardWatch(window=2, beta=0.1)
    return [step for step, pair in enumerate(rewards, start=1) if looked.add(*pair)]


def test_when_the_rewards_are_a_sign_of_a_bad_run() -> None:
    falls = [-0.02 * step for step in range(20)]
    assert watch([(value, 2 * value) for value in falls]) == [8]
    # A healthy run: the better answers go up, or down a little.
    assert watch([(-value, 2 * value) for value in falls]) == []
    assert watch([(0.1 * value, 2 * value) for value in falls]) == []
    # Up and down by chance.
    assert watch([(-0.5 + 0.1 * (step // 2 % 2), -0.5) for step in range(20)]) == []
    assert watch([(None, None), (math.nan, math.inf)] * 10) == []
