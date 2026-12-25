"""Tests of pausing, resuming and forking. Each worker runs all of them, with its own `worker`.

The test files of the two workers import them from here, so that both keep the same promises.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    Adapter,
    AdapterResult,
    CheckpointEvent,
    CheckpointReason,
    ControlCommand,
    EndEvent,
    EventReader,
    ExitCode,
    Parent,
    RunFolder,
    StartEvent,
    StepEvent,
    ValidationEvent,
    WarningEvent,
    clear_control,
    file_digest,
    load_run_file,
    read_checkpoint,
    read_record,
    seal_checkpoint,
    write_control,
)

from nx_trainer import stage
from nx_trainer.checkpoints import rotate
from nx_trainer.testing import make_run_folder, of, sample_rows

type Rows = list[tuple[int, ...]]


@dataclass(frozen=True, slots=True)
class Worker:
    """What differs between the two."""

    module: str
    """For `python -m`."""
    stage: type[stage.StageRun]
    record_rows: Callable[[pytest.MonkeyPatch, Rows], None]
    """Notes the tokens of each row when a step learns from it, in this order."""


class Killed(BaseException):
    """Nobody catches it, so nothing is written after it. Like a power cut, but quicker."""


def after_step(patch: pytest.MonkeyPatch, call: Callable[[int], None]) -> None:
    before = stage.StageRun.report_step

    def report(self: stage.StageRun, step: int, **values: Any) -> bool:
        good = before(self, step, **values)
        call(step)
        return good

    patch.setattr(stage.StageRun, "report_step", report)


def adapter_of(folder: RunFolder, number: int = 0) -> str:
    """The digest of the weights that came out."""
    text = (folder.adapter / f"stage-{number}" / "nx_adapter.json").read_bytes()
    result = AdapterResult.model_validate_json(text)
    weights = next(folder.resolve(result.path).glob("*.safetensors"))
    assert file_digest(weights) == result.digest
    return result.digest


def the_end(events: Any) -> EndEvent:
    assert isinstance(events[-1], EndEvent)
    return events[-1]


def codes(events: Any) -> list[str]:
    return [event.code for event in of(WarningEvent, events)]


def checkpoint(folder: RunFolder, step: int, number: int = 0) -> Path:
    return folder.checkpoints / f"stage-{number}" / f"checkpoint-{step}"


def damage(path: Path) -> None:
    """Changes one byte in the middle of the largest file, as a bad disk does."""
    file = max((p for p in path.iterdir() if p.is_file()), key=lambda p: p.stat().st_size)
    data = bytearray(file.read_bytes())
    data[len(data) // 2] ^= 0xFF
    file.write_bytes(data)


CHOICES: dict[str, Any] = {
    "settings": {"epochs": 3, "batch_size": 2, "gradient_accumulation": 2, "warmup_ratio": 0.2},
    "adapter": Adapter(rank=4, alpha=8, dropout=0.2),
    "checks": {"every_steps": 2, "early_stopping": False},
}
"""With 18 rows: 5 steps in each of 3 epochs, and the last step of an epoch is a short one. With
dropout, so that the chance numbers have to go on too."""
ROWS = 18


@pytest.fixture
def whole(make_run: Callable[..., RunFolder], train: Any) -> RunFolder:
    """A run that nobody interrupted."""
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="whole", **CHOICES)
    code, _ = train(folder)
    assert code == ExitCode.SUCCEEDED
    return folder


# Pause and resume


def test_a_paused_run_sees_each_row_as_often_as_one_without_a_pause(
    make_run: Callable[..., RunFolder], train: Any, worker: Worker
) -> None:
    seen: dict[str, Rows] = {}
    results = {}
    for name, pauses in {"without": (), "with": (3, 5, 11)}.items():
        folder = make_run(sample_rows(ROWS), sample_rows(4), name=name, **CHOICES)
        rows = seen.setdefault(name, [])
        with pytest.MonkeyPatch.context() as patch:
            worker.record_rows(patch, rows)

            def pause(step: int, folder: RunFolder = folder, at: tuple[int, ...] = pauses) -> None:
                if step in at:
                    write_control(folder, ControlCommand.PAUSE)

            # The command is read at the end of a step, so it works after the next one.
            after_step(patch, pause)
            for step in pauses:
                code, events = train(folder)
                assert code == ExitCode.PAUSED
                assert the_end(events).step == step + 1
                assert of(CheckpointEvent, events)[-1].reason is CheckpointReason.PAUSE
                clear_control(folder)
            code, events = train(folder)
            assert code == ExitCode.SUCCEEDED
        starts = [event.resumed_from_step for event in of(StartEvent, events)]
        assert starts == [None, *(step + 1 for step in pauses)]
        assert [event.step for event in of(StepEvent, events)] == list(range(1, 16))
        results[name] = (
            [event.loss for event in of(StepEvent, events)],
            [event.loss for event in of(ValidationEvent, events)],
            [event.tokens for event in of(StepEvent, events)],
            adapter_of(folder),
        )
    assert seen["with"] == seen["without"], "the same rows in the same order"
    assert len(seen["with"]) == 3 * ROWS
    assert {seen["with"].count(row) for row in seen["with"]} == {3}
    # Not only the rows are the same. So is every number, and each byte of the result.
    assert results["with"] == results["without"]


# A sudden end


def _events_so_far(folder: RunFolder) -> int:
    return sum(event.type == "step" for event in EventReader(folder.events).read())


def test_a_run_that_is_killed_at_random_steps_ends_as_if_nothing_had_happened(
    whole: RunFolder, make_run: Callable[..., RunFolder], mini: Path, worker: Worker
) -> None:
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="killed", **CHOICES)
    seed = random.SystemRandom().randrange(2**32)
    chance = random.Random(seed)
    note = f"the seed of this test was {seed}"
    command = [sys.executable, "-m", worker.module, "--run-dir", str(folder.path)]
    command += ["--model-dir", str(mini)]
    environment = os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)}
    kills = 0
    with (folder.path / "log.txt").open("wb") as log:
        for steps in (chance.randint(1, 4), chance.randint(1, 6)):
            wanted = _events_so_far(folder) + steps
            with subprocess.Popen(command, env=environment, stdout=log, stderr=log) as process:
                until = time.monotonic() + 120
                while process.poll() is None and _events_so_far(folder) < wanted:
                    assert time.monotonic() < until, note
                    time.sleep(0.005)
                time.sleep(chance.random() * 0.1)
                kills += process.poll() is None
                process.kill()  # SIGKILL here, and TerminateProcess on Windows.
        done = subprocess.run(
            command, env=environment, stdout=log, stderr=log, timeout=120, check=False
        )
    assert done.returncode == ExitCode.SUCCEEDED, note
    assert kills, note
    assert adapter_of(folder) == adapter_of(whole), note
    events = EventReader(folder.events).read()
    assert [event.seq for event in events] == sorted({event.seq for event in events}), note
    for before, start in zip(events, events[1:], strict=False):
        if isinstance(start, StartEvent):
            assert before.elapsed_s <= start.elapsed_s, note


@contextmanager
def _killed_while(place: str) -> Iterator[None]:
    """Ends the worker once at this place."""
    save, finish = stage.StageRun.save, stage.StageRun.finish

    def in_the_files(self: stage.StageRun, step: int, write: Callable[[Path], None]) -> None:
        def half(folder: Path) -> None:
            write(folder)
            if step == 6:
                next(folder.glob("*.safetensors")).write_bytes(b"half")
                raise Killed

        save(self, step, half)

    def before_the_seal(folder: Path, **state: Any) -> Any:
        if state["step"] == 6:
            raise Killed
        return seal_checkpoint(folder, **state)

    def before_old_ones_go(*arguments: Any) -> None:
        if (arguments[0] / "checkpoint-6").exists():
            raise Killed
        rotate(*arguments)

    def before_the_result(self: stage.StageRun) -> Any:
        raise Killed

    def in_the_result(path: Path, text: str) -> None:
        raise Killed

    def after_the_result(self: stage.StageRun) -> Any:
        finish(self)
        raise Killed

    with pytest.MonkeyPatch.context() as patch:
        match place:
            case "files":
                patch.setattr(stage.StageRun, "save", in_the_files)
            case "seal":
                patch.setattr(stage, "seal_checkpoint", before_the_seal)
            case "old ones":
                patch.setattr(stage, "rotate", before_old_ones_go)
            case "before the result":
                patch.setattr(stage.StageRun, "finish", before_the_result)
            case "in the result":
                patch.setattr(stage, "write_atomic", in_the_result)
            case "after the result":
                patch.setattr(stage.StageRun, "finish", after_the_result)
        yield


@pytest.mark.parametrize(
    ("place", "goes_on_from"),
    [
        ("files", 4),
        ("seal", 4),
        ("old ones", 6),
        ("before the result", 15),
        ("in the result", 15),
        ("after the result", None),
    ],
)
def test_a_sudden_end_while_something_is_saved(
    whole: RunFolder,
    make_run: Callable[..., RunFolder],
    train: Any,
    place: str,
    goes_on_from: int | None,
) -> None:
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="cut", **CHOICES)
    with _killed_while(place), pytest.raises(Killed):
        train(folder)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[1].resumed_from_step == goes_on_from
    assert adapter_of(folder) == adapter_of(whole)
    record = read_record(folder)
    assert record is not None
    assert record.adapter is not None
    if place == "before the result":
        # Nothing was left to do, and the record still says how much was calculated.
        other = read_record(whole)
        assert other is not None
        assert record.compute_estimate == other.compute_estimate


def test_an_early_stop_is_not_forgotten_after_a_sudden_end(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = stage.StageRun.report_check
    monkeypatch.setattr(
        stage.StageRun, "report_check", lambda self, step, *_: before(self, step, 1.0 + step)
    )
    folder = make_run(settings={"epochs": 5}, checks={"every_steps": 2, "patience": 2})
    with _killed_while("before the result"), pytest.raises(Killed):
        train(folder)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert the_end(events).code == "stopped_early"
    assert the_end(events).step == 6
    assert the_end(events).best_step == 2
    assert [event.step for event in of(StepEvent, events)] == list(range(1, 7))


# Damaged checkpoints


def test_a_damaged_checkpoint_is_passed_over_with_a_note(
    whole: RunFolder,
    make_run: Callable[..., RunFolder],
    train: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="damaged", **CHOICES)
    with monkeypatch.context() as patch:
        after_step(patch, lambda step: _raise_at(step, 9))
        with pytest.raises(Killed):
            train(folder)
    damage(checkpoint(folder, 8))
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    note = next(w for w in of(WarningEvent, events) if w.code == "checkpoint_damaged")
    assert note.message == (
        "checkpoint-8 is damaged and cannot be used. The run goes on from checkpoint-6."
    )
    assert of(StartEvent, events)[1].resumed_from_step == 6
    assert adapter_of(folder) == adapter_of(whole)


def test_when_every_checkpoint_is_damaged_the_stage_begins_again(
    whole: RunFolder,
    make_run: Callable[..., RunFolder],
    train: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="damaged", **CHOICES)
    with monkeypatch.context() as patch:
        after_step(patch, lambda step: _raise_at(step, 5))
        with pytest.raises(Killed):
            train(folder)
    for step in (2, 4):
        damage(checkpoint(folder, step))
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    notes = [w.message for w in of(WarningEvent, events) if w.code == "checkpoint_damaged"]
    assert len(notes) == 2
    assert all("this stage starts again" in note for note in notes)
    assert adapter_of(folder) == adapter_of(whole)


def test_a_damaged_best_checkpoint_never_becomes_the_result(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = stage.StageRun.report_check
    monkeypatch.setattr(
        stage.StageRun, "report_check", lambda self, step, *_: before(self, step, 1.0 + step)
    )
    folder = make_run(
        settings={"epochs": 2},
        checks={"every_steps": 2, "early_stopping": False},
    )
    after_step(monkeypatch, lambda step: damage(checkpoint(folder, 2)) if step == 7 else None)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert "best_checkpoint_damaged" in codes(events)
    adapter = read_record(folder)
    assert adapter is not None
    assert adapter.adapter is not None
    assert adapter.adapter.step == 8
    # Every place names the checkpoint that is used, and not the one that cannot be read.
    assert the_end(events).best_step == adapter.best_step == adapter.stages[0].result_step == 8


def _raise_at(step: int, wanted: int) -> None:
    if step == wanted:
        raise Killed


# A full disk


@pytest.mark.parametrize("how", ["before", "while"])
def test_a_full_disk_pauses_the_run_and_keeps_the_checkpoint_before(
    whole: RunFolder,
    make_run: Callable[..., RunFolder],
    train: Any,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="full", **CHOICES)
    usage, save = shutil.disk_usage, stage.StageRun.save
    free = [10**12]

    def played(path: Any) -> Any:
        return usage(path)._replace(free=free[0])

    def full(self: stage.StageRun, step: int, write: Callable[[Path], None]) -> None:
        def half(folder: Path) -> None:
            write(folder)
            if step == 6:
                next(folder.glob("*.safetensors")).write_bytes(b"half")
                free[0] = 1000
                # Exactly what PyTorch 2.16 says when the disk is full.
                raise RuntimeError("basic_ios::clear: iostream error")

        if step == 6 and how == "before":
            free[0] = 1000
        save(self, step, half)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", played)
        patch.setattr(stage.StageRun, "save", full)
        code, events = train(folder)
    assert code == ExitCode.PAUSED
    end = the_end(events)
    assert end.code == "disk_full"
    assert end.message == (
        "The disk is full, so the checkpoint could not be saved. The checkpoint of step 4 is "
        "kept, and the run is paused."
    )
    assert (end.next_step or "").startswith("Free about 1 MB of space")
    assert not checkpoint(folder, 6).exists()

    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[1].resumed_from_step == 4
    assert adapter_of(folder) == adapter_of(whole)


# After an update of the app


def _update(folder: RunFolder) -> None:
    text = folder.inputs.read_text("utf-8")
    assert '"code_version":"test"' in text
    folder.inputs.write_text(text.replace('"code_version":"test"', '"code_version":"test 2"'))


def _stopped_at_5(
    make_run: Callable[..., RunFolder], train: Any, patch: pytest.MonkeyPatch
) -> RunFolder:
    folder = make_run(sample_rows(ROWS), sample_rows(4), name="updated", **CHOICES)
    with patch.context() as once:
        after_step(once, lambda step: _raise_at(step, 5))
        with pytest.raises(Killed):
            train(folder)
    return folder


def test_a_run_goes_on_after_an_update_of_the_app(
    whole: RunFolder,
    make_run: Callable[..., RunFolder],
    train: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = _stopped_at_5(make_run, train, monkeypatch)
    _update(folder)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    note = next(w for w in of(WarningEvent, events) if w.code == "environment_changed")
    assert "app version: test, now test 2" in note.message
    assert adapter_of(folder) == adapter_of(whole)


def test_a_checkpoint_that_an_update_made_unreadable_is_named(
    make_run: Callable[..., RunFolder], train: Any, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _stopped_at_5(make_run, train, monkeypatch)

    def cannot(self: Any, found: Any) -> None:
        raise KeyError("a name that the new version does not know")

    monkeypatch.setattr(worker.stage, "train", cannot)
    code, events = train(folder)
    assert code == ExitCode.FAILED
    assert "KeyError" in the_end(events).message
    assert the_end(events).code == "unexpected", "without an update it is not the update"
    _update(folder)
    code, events = train(folder)
    assert code == ExitCode.FAILED
    assert the_end(events).code == "checkpoint_not_read_after_update"
    assert "checkpoint of step 4" in the_end(events).message


def test_a_checkpoint_of_a_newer_format_is_not_called_damaged(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _stopped_at_5(make_run, train, monkeypatch)
    file = checkpoint(folder, 4) / CHECKPOINT_FILE
    file.write_text(file.read_text("utf-8").replace("nx.checkpoint/v1", "nx.checkpoint/v2"))
    code, events = train(folder)
    assert code == ExitCode.FAILED
    assert the_end(events).code == "checkpoint_of_another_version"
    assert "nx.checkpoint/v2" in the_end(events).message


# Forks


def fork_of(
    parent: RunFolder, step: int, *, name: str = "fork", changes: Any = None, **choices: Any
) -> RunFolder:
    """What the engine prepares: a new run folder with a copy of the checkpoint."""
    folder = make_run_folder(
        parent.path.parent,
        sample_rows(ROWS),
        sample_rows(4),
        name=name,
        inputs={
            "start_checkpoint": f"checkpoints/stage-0/checkpoint-{step}",
            "parent": Parent(run_id=parent.path.name, checkpoint_step=step, changes=changes or {}),
        },
        **(CHOICES | choices),
    )
    shutil.copytree(checkpoint(parent, step), checkpoint(folder, step))
    return folder


@pytest.fixture
def parent(make_run: Callable[..., RunFolder], train: Any) -> RunFolder:
    """A finished run that kept all of its checkpoints."""
    folder = make_run(
        sample_rows(ROWS), sample_rows(4), name="parent", **CHOICES, checkpoints={"keep": 100}
    )
    train(folder)
    return folder


def test_a_fork_without_a_change_does_the_same_as_its_parent(parent: RunFolder, train: Any) -> None:
    folder = fork_of(parent, 6)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[0].resumed_from_step == 6
    steps = of(StepEvent, events)
    assert [event.step for event in steps] == list(range(7, 16))
    first = of(StepEvent, EventReader(parent.events).read())[6:]
    assert [(e.loss, e.learning_rate, e.tokens) for e in steps] == [
        (e.loss, e.learning_rate, e.tokens) for e in first
    ]
    assert adapter_of(folder) == adapter_of(parent)
    record = read_record(folder)
    assert record is not None
    assert record.parent == Parent(run_id="parent", checkpoint_step=6)
    assert record.run_id == "fork"


def test_the_changed_settings_of_a_fork_count_from_its_first_step(
    parent: RunFolder, make_run: Callable[..., RunFolder], train: Any
) -> None:
    other = CHOICES["settings"] | {"learning_rate": 0.002, "epochs": 4, "scheduler": "cosine"}
    changes = {"stages[0].settings.learning_rate": (0.01, 0.002)}
    folder = fork_of(parent, 6, settings=other, changes=changes)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    steps = of(StepEvent, events)
    assert [event.step for event in steps] == list(range(7, 21))
    # The same rates as in a run that had these settings from the beginning.
    _, alone = train(
        make_run(sample_rows(ROWS), sample_rows(4), name="alone", **(CHOICES | {"settings": other}))
    )
    wanted = [event.learning_rate for event in of(StepEvent, alone)][6:]
    assert [event.learning_rate for event in steps] == pytest.approx(wanted, rel=1e-9)
    record = read_record(folder)
    assert record is not None
    assert record.parent is not None
    assert dict(record.parent.changes) == changes


def test_the_weight_decay_and_the_dropout_of_a_fork_count(parent: RunFolder, train: Any) -> None:
    results = {adapter_of(parent)}
    for name, choices in {
        "decay": {"settings": CHOICES["settings"] | {"weight_decay": 0.9}},
        "dropout": {"adapter": Adapter(rank=4, alpha=8, dropout=0.0)},
    }.items():
        folder = fork_of(parent, 6, name=name, **choices)
        code, _ = train(folder)
        assert code == ExitCode.SUCCEEDED
        results.add(adapter_of(folder))
    assert len(results) == 3


def test_a_fork_can_be_paused_and_goes_on_like_any_run(
    parent: RunFolder, train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = fork_of(parent, 6)
    with monkeypatch.context() as patch:
        after_step(patch, lambda step: _raise_at(step, 11))
        with pytest.raises(Killed):
            train(folder)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert [event.resumed_from_step for event in of(StartEvent, events)] == [6, 10]
    assert adapter_of(folder) == adapter_of(parent)


def test_a_fork_that_gets_worse_gives_the_checkpoint_it_began_with(
    parent: RunFolder, train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    best = max(
        path
        for path in (parent.checkpoints / "stage-0").iterdir()
        if (state := read_checkpoint(path)) and state.tracker["best_step"] == state.step
    )
    step = int(best.name.rpartition("-")[2])
    before = stage.StageRun.report_check
    monkeypatch.setattr(
        stage.StageRun, "report_check", lambda self, step, *_: before(self, step, 100.0)
    )
    settings = CHOICES["settings"] | {"epochs": 5}
    folder = fork_of(parent, step, settings=settings)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert "fork_did_not_help" in codes(events)
    first = of(ValidationEvent, events)[0]
    assert (first.step, first.best) == (step, True), "the loss that the fork had to beat"
    assert first.loss is not None
    assert first.loss < 100
    assert the_end(events).best_step == step


@pytest.mark.parametrize(
    ("choices", "text"),
    [
        ({"adapter": Adapter(rank=8, alpha=8, dropout=0.2)}, "rank 4 and not 8"),
        ({"precision": {"weights_bits": 4}}, "base weights in 16 bits"),
    ],
)
def test_a_fork_that_does_not_fit_its_checkpoint_is_refused(
    parent: RunFolder, train: Any, choices: dict[str, Any], text: str
) -> None:
    code, events = train(fork_of(parent, 6, **choices))
    assert code == ExitCode.FAILED
    assert the_end(events).code == "checkpoint_does_not_fit"
    assert text in the_end(events).message
    assert not of(StepEvent, events)


def test_a_fork_never_begins_again_without_its_checkpoint(parent: RunFolder, train: Any) -> None:
    folder = fork_of(parent, 6)
    damage(checkpoint(folder, 6))
    code, events = train(folder)
    assert code == ExitCode.FAILED
    assert the_end(events).code == "fork_checkpoint_missing"
    assert not of(StepEvent, events)


def test_a_fork_with_nothing_left_to_do_says_so(parent: RunFolder, train: Any) -> None:
    code, events = train(fork_of(parent, 6, settings=CHOICES["settings"] | {"epochs": 1}))
    assert code == ExitCode.FAILED
    assert the_end(events).code == "nothing_left_to_train"


def test_the_run_file_of_a_fork_is_its_own(parent: RunFolder) -> None:
    folder = fork_of(parent, 6, settings=CHOICES["settings"] | {"epochs": 4})
    assert load_run_file(folder.run_file).digest != load_run_file(parent.run_file).digest
    assert json.loads(folder.inputs.read_bytes())["parent"]["run_id"] == "parent"
