"""The run folder, the events and the record (TRN-9), and the fake worker."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from nx_engine.contracts.training import (
    CheckpointEvent,
    ControlCommand,
    DeviceInfo,
    EndEvent,
    EndState,
    Environment,
    EventReader,
    EventWriter,
    ExitCode,
    MemoryEvent,
    PhaseEvent,
    PhaseName,
    RowsFile,
    RunFolder,
    RunInputs,
    RunNotFoundError,
    RunState,
    RunStateError,
    StageInputs,
    StartEvent,
    StepEvent,
    Training,
    WarningEvent,
    clear_control,
    compare_environments,
    dump_run_file,
    finite,
    read_control,
    read_record,
    write_atomic,
    write_control,
)
from nx_engine.fakes.training import (
    FakeTraining,
    Scenario,
    replay,
    sample_events,
    sample_spec,
)

ENGINE = Path(__file__).parents[4]


def writer(path: Path, **options: Any) -> EventWriter:
    return EventWriter(path, clock=lambda: 0.0, **options)


# Reading and writing events


def test_events_come_back_as_they_were_written(tmp_path: Path) -> None:
    file = tmp_path / "a folder with ä" / "events.jsonl"
    with writer(file) as out:
        first = out.write(PhaseEvent, phase=PhaseName.CHECKING)
        second = out.write(WarningEvent, code="x", message="Größe\nzweite Zeile")
    assert EventReader(file).read() == [first, second]
    assert file.read_bytes().count(b"\n") == 2


def test_a_half_line_is_left_alone_until_the_rest_arrives(tmp_path: Path) -> None:
    file = tmp_path / "events.jsonl"
    with writer(file) as out:
        out.write(PhaseEvent, phase=PhaseName.CHECKING)
        out.write(PhaseEvent, phase=PhaseName.TRAINING)
    whole = file.read_bytes()
    file.write_bytes(whole[:-20])
    reader = EventReader(file)
    assert [event.seq for event in reader.read()] == [1]
    assert reader.read() == []
    file.write_bytes(whole)
    assert [event.seq for event in reader.read()] == [2]
    assert reader.skipped == 0


@pytest.mark.parametrize("missing", [1, 2, 40, 80])
def test_a_half_line_of_a_crash_is_ignored_and_the_rest_is_kept(
    tmp_path: Path, missing: int
) -> None:
    file = tmp_path / "events.jsonl"
    with writer(file) as out:
        out.write(PhaseEvent, phase=PhaseName.CHECKING)
        out.write(WarningEvent, code="x", message="ä" * 40)
    file.write_bytes(file.read_bytes()[:-missing])
    with writer(file) as out:  # the worker after a restart
        out.write(PhaseEvent, phase=PhaseName.TRAINING)
    reader = EventReader(file)
    events = reader.read()
    phases = [event.phase for event in events if isinstance(event, PhaseEvent)]
    assert phases == [PhaseName.CHECKING, PhaseName.TRAINING]
    assert len({event.seq for event in events}) == len(events)
    assert reader.skipped == (0 if missing == 1 else 1)  # only the line end was missing


def test_a_reader_can_go_on_from_a_stored_place(tmp_path: Path) -> None:
    file = tmp_path / "events.jsonl"
    with writer(file) as out:
        out.write(PhaseEvent, phase=PhaseName.CHECKING)
        reader = EventReader(file)
        reader.read()
        out.write(PhaseEvent, phase=PhaseName.TRAINING)
    assert [event.seq for event in EventReader(file, offset=reader.offset).read()] == [2]


def test_events_of_a_newer_worker_do_not_break_an_older_app(tmp_path: Path) -> None:
    file = tmp_path / "events.jsonl"
    with writer(file) as out:
        out.write(PhaseEvent, phase=PhaseName.CHECKING)
    line = json.loads(file.read_text())
    file.write_text(
        json.dumps(line | {"seq": 2, "new_field": 1})
        + "\n"
        + json.dumps(line | {"seq": 3, "type": "new_type"})
        + "\n"
    )
    reader = EventReader(file)
    assert [event.seq for event in reader.read()] == [2]
    assert reader.skipped == 1


def test_no_file_yet_means_no_events(tmp_path: Path) -> None:
    assert EventReader(tmp_path / "events.jsonl").read() == []


def test_a_full_disk_does_not_lose_events(tmp_path: Path) -> None:
    class FullDisk:
        """Takes half a line, then nothing until there is space again."""

        def __init__(self, file: Any) -> None:
            self.file, self.state = file, "half"

        def write(self, data: bytes) -> int:
            if self.state == "half":
                self.state = "full"
                return int(self.file.write(data[: len(data) // 2]))
            if self.state == "full":
                raise OSError(errno.ENOSPC, "No space left on device")
            return int(self.file.write(data))

        def close(self) -> None:
            self.file.close()

    file = tmp_path / "events.jsonl"
    out = writer(file)
    disk = FullDisk(out._file)
    out._file = disk  # type: ignore[assignment]
    out.write(PhaseEvent, phase=PhaseName.CHECKING)
    out.write(PhaseEvent, phase=PhaseName.TRAINING)
    disk.state = "space again"
    out.write(PhaseEvent, phase=PhaseName.SAVING)
    out.close()
    assert [event.seq for event in EventReader(file).read()] == [1, 2, 3]


def test_working_time_goes_on_after_a_resume(tmp_path: Path) -> None:
    now = [100.0]
    out = EventWriter(tmp_path / "e.jsonl", clock=lambda: now[0], elapsed_before=50.0)
    now[0] = 107.5
    assert out.write(PhaseEvent, phase=PhaseName.TRAINING).elapsed_s == 57.5
    out.close()


def test_values_that_json_cannot_hold_are_named() -> None:
    clean, names = finite(loss=float("nan"), grad_norm=float("inf"), margin=None, other=1.0)
    assert clean == {"loss": None, "grad_norm": None, "margin": None, "other": 1.0}
    assert names == ("loss", "grad_norm")


def test_the_parts_of_the_memory_bar_must_add_up() -> None:
    event = next(e for e in sample_events() if isinstance(e, MemoryEvent))
    with pytest.raises(ValidationError, match="add up"):
        MemoryEvent.model_validate(event.model_dump() | {"total_bytes": event.total_bytes + 1})


# Control


def test_control_goes_to_the_worker_and_damage_counts_as_nothing(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path)
    assert read_control(folder) is None
    write_control(folder, ControlCommand.PAUSE)
    assert read_control(folder) is ControlCommand.PAUSE
    for damaged in ("", "{", "[]", '{"command": "explode"}', "null"):
        folder.control.write_text(damaged)
        assert read_control(folder) is None
    clear_control(folder)
    clear_control(folder)
    assert not folder.control.exists()


def test_a_failed_write_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "record.json"
    write_atomic(file, "old")

    def full(_: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space"):
        write_atomic(file, "new")
    assert file.read_text() == "old"
    assert list(tmp_path.iterdir()) == [file]


@pytest.mark.parametrize("path", ["/etc/passwd", "../other/run.yaml", "C:\\x", "a\\b", ""])
def test_an_event_cannot_point_outside_the_run_folder(tmp_path: Path, path: str) -> None:
    event = next(e for e in sample_events() if isinstance(e, CheckpointEvent))
    with pytest.raises(ValidationError, match="relative path"):
        CheckpointEvent.model_validate(event.model_dump() | {"path": path})
    with pytest.raises(ValueError, match="relative path"):
        RunFolder(tmp_path).resolve(path)


# The record


def environment(**changes: Any) -> Environment:
    values: dict[str, Any] = {
        "code_version": "0.1.0+abc",
        "python": "3.12.1",
        "system": "Linux",
        "packages": {"torch": "2.16.0", "trl": "1.20.0"},
        "devices": (DeviceInfo(kind="cpu", name="Sample CPU"),),
    }
    return Environment(**(values | changes))


def test_the_same_environment_has_no_differences() -> None:
    assert compare_environments(environment(), environment()) == ()


def test_each_difference_in_the_environment_is_listed() -> None:
    now = environment(
        python="3.12.2",
        packages={"torch": "2.17.0", "peft": "0.22.0"},
        devices=(DeviceInfo(kind="nvidia", name="Sample GPU", driver="600"),),
    )
    found = {d.name: (d.then, d.now) for d in compare_environments(environment(), now)}
    assert found == {
        "Python": ("3.12.1", "3.12.2"),
        "package torch": ("2.16.0", "2.17.0"),
        "package trl": ("1.20.0", "none"),
        "package peft": ("none", "0.22.0"),
        "device 0": ("Sample CPU", "Sample GPU, driver 600"),
    }


def test_package_versions_have_one_digest_whatever_their_order() -> None:
    other_order = environment(packages={"trl": "1.20.0", "torch": "2.16.0"})
    assert environment().packages_digest == other_order.packages_digest
    assert environment(packages={}).packages_digest != environment().packages_digest


# The fake worker


def prepared(tmp_path: Path, **options: Any) -> RunFolder:
    folder = RunFolder(tmp_path / "run 1")
    folder.path.mkdir()
    write_atomic(folder.run_file, dump_run_file(sample_spec(**options)))
    return folder


def test_the_fake_worker_runs_as_a_process_and_leaves_a_record(tmp_path: Path) -> None:
    folder = prepared(tmp_path)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "nx_engine.fakes.training",
            "--run-dir",
            str(folder.path),
            "--speed",
            "100000",
        ],
        cwd=ENGINE,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == ExitCode.SUCCEEDED, done.stderr
    events = EventReader(folder.events).read()
    assert all(event.sample for event in events)
    assert isinstance(events[0], StartEvent)
    assert isinstance(events[-1], EndEvent)
    record = read_record(folder)
    assert record is not None
    assert record.sample
    # Each item that TRN-9 names.
    stored = json.loads(folder.record.read_text())
    assert stored["seed"] == 42
    assert stored["environment"]["code_version"]
    assert stored["environment"]["packages_digest"].startswith("sha256:")
    assert stored["datasets"][0]["version_id"] == "sample-dataset-v1"
    assert stored["gpu_hours"] > 0
    assert stored["compute_estimate"]["flops"] > 0


@pytest.mark.parametrize("scenario", Scenario)
def test_every_scenario_is_labelled_and_can_be_replayed(tmp_path: Path, scenario: Scenario) -> None:
    folder = prepared(tmp_path)
    recorded = sample_events(scenario)
    code = replay(folder, recorded, speed=1, sleep=lambda _: None)
    events = EventReader(folder.events).read()
    assert len(events) == len(recorded)
    assert all(event.sample for event in events)
    last = events[-1]
    if scenario is Scenario.CRASHED:
        assert not isinstance(last, EndEvent)
        assert code not in list(ExitCode)
    else:
        assert isinstance(last, EndEvent)
        assert last.message.startswith("Sample: ")
        assert (code == ExitCode.SUCCEEDED) == (last.state is EndState.SUCCEEDED)
        assert last.state is EndState.SUCCEEDED or last.next_step


def test_the_fake_worker_pauses_and_goes_on_after_its_checkpoint(tmp_path: Path) -> None:
    folder = prepared(tmp_path)
    recorded = sample_events()
    waits = 0

    def sleep(_: float) -> None:
        nonlocal waits
        waits += 1
        if waits == 30:
            write_control(folder, ControlCommand.PAUSE)

    assert replay(folder, recorded, speed=1, sleep=sleep) == ExitCode.PAUSED
    clear_control(folder)
    assert replay(folder, recorded, speed=1, sleep=lambda _: None) == ExitCode.SUCCEEDED

    events = EventReader(folder.events).read()
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    steps = [event.step for event in events if isinstance(event, StepEvent)]
    assert steps == list(range(1, 61))  # none twice, none missing
    starts = [event for event in events if isinstance(event, StartEvent)]
    assert starts[0].resumed_from_step is None
    assert starts[1].resumed_from_step
    working = [event.elapsed_s for event in events]
    assert working == sorted(working)


def test_the_fake_worker_can_be_cancelled(tmp_path: Path) -> None:
    folder = prepared(tmp_path)
    write_control(folder, ControlCommand.CANCEL)
    assert replay(folder, sample_events(), speed=1, sleep=lambda _: None) == ExitCode.CANCELLED


@pytest.mark.parametrize(
    ("most", "code"), [(200.0, ExitCode.SUCCEEDED), (30.0, ExitCode.FAILED), (0.5, ExitCode.FAILED)]
)
def test_the_fake_worker_ends_before_its_time_limit(
    tmp_path: Path, most: float, code: ExitCode
) -> None:
    folder = prepared(tmp_path)
    rows = RowsFile(path="data/stage-0/train.jsonl", sha256="sha256:" + "0" * 64, rows=1)
    inputs = RunInputs(
        run_id="run 1",
        run_file_digest=sample_spec().digest,
        stages=(StageInputs(train=rows),),
        max_seconds=most,
    )
    write_atomic(folder.inputs, inputs.model_dump_json(by_alias=True))
    assert replay(folder, sample_events(), speed=1, sleep=lambda _: None) == code
    events = EventReader(folder.events).read()
    assert isinstance(events[-1], EndEvent)
    assert events[-1].code == "time_limit"
    assert events[-1].elapsed_s <= most
    record = read_record(folder)
    assert (record is not None) == (code == ExitCode.SUCCEEDED), "a result, or none"


# The fake module


def test_the_fake_module_keeps_the_contract_and_shows_a_run_as_it_goes() -> None:
    now = [0.0]
    training = FakeTraining(speed=1, clock=lambda: now[0])
    assert isinstance(training, Training)

    run = training.launch(sample_spec(), project_id="p", line_id="l")
    assert run.sample
    assert run.state is RunState.RUNNING
    early = training.events(run.id)
    now[0] = 100
    later = training.events(run.id, after_seq=early[-1].seq)
    assert later
    assert later[0].seq == early[-1].seq + 1
    assert training.record(run.id) is None

    training.pause(run.id)
    seen = len(training.events(run.id))
    now[0] = 1000
    assert len(training.events(run.id)) == seen
    with pytest.raises(RunStateError, match="paused"):
        training.pause(run.id)
    training.resume(run.id)
    now[0] = 5000
    assert training.get_run(run.id).state is RunState.SUCCEEDED
    record = training.record(run.id)
    assert record is not None
    assert record.run_file_digest == run.spec.digest
    assert [r.id for r in training.list_runs("l")] == [run.id]


def test_a_failed_run_says_why_and_what_to_do() -> None:
    now = [0.0]
    training = FakeTraining(scenario=Scenario.OUT_OF_MEMORY, clock=lambda: now[0])
    run_id = training.launch(sample_spec(), project_id="p", line_id="l").id
    now[0] = 1e6
    run = training.get_run(run_id)
    assert run.state is RunState.FAILED
    assert run.reason
    assert run.next_step
    with pytest.raises(RunNotFoundError):
        training.get_run("missing")


def test_sample_events_are_the_same_each_time() -> None:
    assert sample_events() == sample_events()
    assert datetime(2026, 12, 1, 9, 0, tzinfo=UTC) == sample_events()[0].at
