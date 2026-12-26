"""DSK-6 and DSK-10: the runner starts workers, follows them and picks them up again. #134.

The workers here are real processes. Most of them are the fake training worker, which
writes made-up events and trains nothing."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import nx_engine
import psutil
import pytest
from nx_engine.contracts.compute import (
    TOPIC_RUN_PROGRESS,
    Gpu,
    GpuVendor,
    InstalledPack,
    Override,
    PackKind,
    RunNotFoundError,
    RunState,
    RunStateError,
)
from nx_engine.contracts.training import EndState, RunFolder
from nx_engine.core.db import Database
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.training import Scenario
from nx_engine.modules.compute.runs.events import EventFile
from nx_engine.modules.compute.runs.failures import explain
from nx_engine.modules.compute.runs.manager import Limits, Runs
from nx_engine.modules.compute.runs.places import Job, ThisComputer, _command
from nx_engine.modules.compute.runs.processes import Worker, clean_environment

ENGINE = str(Path(nx_engine.__file__).parents[1])
QUICK = Limits(look_every=0.02)
PACK = InstalledPack(
    kind=PackKind.TRAINER,
    version="1.0.0",
    root=Path(sys.prefix),
    programs={"python": Path(sys.executable)},
)

Command = Callable[[InstalledPack, Job], list[str]]
SLOW = 100
"""With this speed the made-up run is at work for several seconds, so that a test can stop it before
it ends. With 2,000 it once ended first, on a computer with much other work."""


def fake_worker(scenario: Scenario = Scenario.HEALTHY, speed: float = 1_000_000) -> Command:
    def command(pack: InstalledPack, job: Job) -> list[str]:
        options = ["--scenario", scenario.value, "--speed", str(speed)]
        module = "nx_engine.fakes.training"
        return [sys.executable, "-m", module, "--run-dir", str(job.run_dir), *options]

    return command


def script(text: str) -> Command:
    return lambda pack, job: [sys.executable, "-c", text]


class Bench:
    """One computer with its queue. `restart` is what happens when the app starts again."""

    def __init__(self, folder: Path, database: Database) -> None:
        self.folder = folder
        self.database = database
        self.command: Command = fake_worker()
        self.security = FakeSecurity()
        self.published: list[tuple[str, Mapping[str, Any]]] = []
        self.opened: list[Runs] = []
        self.limits = QUICK
        self.gpu: Gpu | None = None

    def start(self) -> Runs:
        place = ThisComputer(
            lambda kind, version: PACK,
            lambda: {"PYTHONPATH": ENGINE},
            lambda: self.gpu,
            command=lambda pack, job: self.command(pack, job),
        )
        runs = Runs(
            self.database.session,
            self.database.read_session,
            lambda target: place,
            lambda: self.security,
            publish=lambda topic, data: self.published.append((topic, data)),
            limits=self.limits,
        )
        self.opened.append(runs)
        return runs

    def submit(self, runs: Runs, run_id: str = "run-1", **values: Any) -> Path:
        run_dir = self.folder / "Läufe" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        runs.submit(
            run_id=run_id,
            name=f"Sample {run_id}",
            target_id="local",
            run_dir=run_dir,
            model_dir=self.folder,
            pack=PACK,
            **values,
        )
        return run_dir

    def states(self) -> list[str]:
        return [data["state"] for topic, data in self.published if topic == "compute.run_changed"]


LONG = 240
"""Seconds. A computer that runs many tests at once can need a minute to start four programs."""


def wait_for(check: Callable[[], object], seconds: float = LONG) -> None:
    until = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < until, "It did not happen in time."
        time.sleep(0.02)


@pytest.fixture
def bench(tmp_path: Path, workspace: Database) -> Iterator[Bench]:
    bench = Bench(tmp_path, workspace)
    yield bench
    for runs in bench.opened:
        for run in runs.all():
            process = _process_of(bench, run.id)
            if process:
                process.end()
        runs.close()
        for run in runs.all():
            runs.join(run.id, 10)


def test_the_worker_gets_the_folder_of_each_teacher(bench: Bench) -> None:
    runs, asked = bench.start(), []

    def command(pack: InstalledPack, job: Job) -> list[str]:
        asked.append(list(_command(pack, job)))
        return fake_worker()(pack, job)

    bench.command = command
    teachers = [bench.folder / "Lehrer 1", bench.folder / "Lehrer 2"]
    bench.submit(runs, teacher_dirs=teachers)
    assert runs.join("run-1").state is RunState.SUCCEEDED
    bench.submit(runs, "run-2")
    assert runs.join("run-2").state is RunState.SUCCEEDED
    both, none = asked
    assert both[-4:] == ["--teacher-dir", str(teachers[0]), "--teacher-dir", str(teachers[1])]
    assert "--teacher-dir" not in none


def _process_of(bench: Bench, run_id: str) -> Worker | None:
    from nx_engine.modules.compute.models import RunRow

    with bench.database.read_session() as session:
        row = session.get(RunRow, run_id)
    return Worker.find(row.process if row else None)


# --- a whole run -----------------------------------------------------------


def test_a_run_goes_from_queued_to_succeeded_and_its_events_can_be_read(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.SUCCEEDED, run.reason
    assert run.started_at and run.ended_at
    assert run.gpu_seconds > 0
    assert bench.states() == ["running", "succeeded"]
    events = runs.events("run-1")
    assert [event.number for event in events] == list(range(1, len(events) + 1))
    assert events[-1].data["type"] == "end"
    assert runs.events("run-1", after=events[-3].number) == events[-2:]
    assert runs.events("run-1", after=2, limit=3) == events[2:5]
    told = [data["number"] for topic, data in bench.published if topic == TOPIC_RUN_PROGRESS]
    assert told == sorted(told) and told[-1] == events[-1].number
    assert not (run_dir / "cache").exists(), "libraries keep copies of rows there"
    actions = [(e.action, e.result.value) for e in bench.security.audit.entries]
    assert actions == [
        ("compute.run_submitted", "succeeded"),
        ("compute.run_ended", "succeeded"),
    ]


def test_the_same_run_twice_starts_once(bench: Bench) -> None:
    runs = bench.start()
    bench.submit(runs)
    bench.submit(runs)
    runs.join("run-1")
    bench.submit(runs)
    assert bench.states() == ["running", "succeeded"]


def test_one_run_at_a_time_and_the_rest_wait_in_order(bench: Bench) -> None:
    bench.command = fake_worker(speed=5_000)
    runs = bench.start()
    for number in range(3):
        bench.submit(runs, f"run-{number}")
    assert [run.state for run in runs.all()][1:] == [RunState.QUEUED] * 2
    wait_for(lambda: all(run.state.is_final for run in runs.all()))
    order = [data["run_id"] for _, data in bench.published if data.get("state") == "running"]
    assert order == ["run-0", "run-1", "run-2"]


def test_an_override_is_kept_in_the_activity_log(bench: Bench) -> None:
    runs = bench.start()
    bench.submit(runs, override=Override(reason="A trial on purpose", actor="Local user"))
    details = bench.security.audit.entries[0].details
    assert details["over_the_limit"] is True
    assert details["override_reason"] == "A trial on purpose"


def test_a_run_that_is_not_there(bench: Bench) -> None:
    with pytest.raises(RunNotFoundError):
        bench.start().get("nothing")


# --- pause, resume, cancel -------------------------------------------------


def test_pause_and_resume(bench: Bench) -> None:
    bench.command = fake_worker(speed=SLOW)
    runs = bench.start()
    bench.submit(runs)
    wait_for(lambda: len(runs.events("run-1")) > 10)
    runs.pause("run-1")
    assert runs.join("run-1").state is RunState.PAUSED
    assert runs.users_of(PackKind.TRAINER, "1.0.0") == ["Sample run-1"], "the pack must stay"
    before = len(runs.events("run-1"))
    bench.command = fake_worker()
    runs.resume("run-1")
    run = runs.join("run-1")
    assert run.state is RunState.SUCCEEDED
    assert len(runs.events("run-1")) > before
    assert runs.users_of(PackKind.TRAINER, "1.0.0") == []


def test_cancel_a_running_and_a_waiting_run(bench: Bench) -> None:
    bench.command = fake_worker(speed=SLOW)
    runs = bench.start()
    bench.submit(runs, "run-1")
    bench.submit(runs, "run-2")
    assert runs.cancel("run-2").state is RunState.CANCELLED
    wait_for(lambda: runs.get("run-1").state is RunState.RUNNING)
    runs.cancel("run-1")
    assert runs.join("run-1").state is RunState.CANCELLED
    assert runs.cancel("run-1").state is RunState.CANCELLED, "a second time changes nothing"
    with pytest.raises(RunStateError):
        runs.resume("run-1")
    with pytest.raises(RunStateError):
        runs.pause("run-1")


def test_a_waiting_run_can_be_paused(bench: Bench) -> None:
    bench.command = fake_worker(speed=SLOW)
    runs = bench.start()
    bench.submit(runs, "run-1")
    bench.submit(runs, "run-2")
    assert runs.pause("run-2").state is RunState.PAUSED
    runs.cancel("run-1")
    runs.join("run-1")
    assert runs.get("run-2").state is RunState.PAUSED


# --- failures --------------------------------------------------------------


def test_a_reason_from_the_worker_is_passed_on(bench: Bench) -> None:
    bench.command = fake_worker(Scenario.OUT_OF_MEMORY)
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.reason and "memory" in run.reason
    assert run.next_step


def test_a_crash_gets_a_reason_and_a_resume_goes_on(bench: Bench) -> None:
    bench.command = fake_worker(Scenario.CRASHED)
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.reason and run.next_step and "Resume" in run.next_step
    bench.command = fake_worker()
    runs.resume("run-1")
    assert runs.join("run-1").state is RunState.SUCCEEDED
    assert runs.get("run-1").reason is None


def test_an_old_end_event_says_nothing_about_a_new_worker(bench: Bench) -> None:
    bench.command = fake_worker(speed=SLOW)
    runs = bench.start()
    bench.submit(runs)
    wait_for(lambda: len(runs.events("run-1")) > 10)
    runs.pause("run-1")
    runs.join("run-1")
    assert runs.events("run-1")[-1].data["state"] == EndState.PAUSED.value
    bench.command = script("raise SystemExit(3)")
    runs.resume("run-1")
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.reason and "code 3" in run.reason


def test_a_worker_that_cannot_be_started(bench: Bench) -> None:
    bench.command = lambda pack, job: [str(bench.folder / "no-such-python")]
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.next_step and "Repair" in run.next_step


HANGS = """
import subprocess, sys, time, pathlib
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
pathlib.Path("child.txt").write_text(str(child.pid))
time.sleep(600)
"""


def test_a_worker_that_stops_answering_is_ended_with_its_children(bench: Bench) -> None:
    bench.command = script(HANGS)
    bench.limits = Limits(look_every=0.02, before_training=1.5)
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: (run_dir / "child.txt").exists() and (run_dir / "child.txt").read_text())
    child = int((run_dir / "child.txt").read_text())
    worker = _process_of(bench, "run-1")
    assert worker is not None
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.reason and "did not answer" in run.reason
    assert not worker.is_running()
    assert not psutil.pid_exists(child) or psutil.Process(child).status() == psutil.STATUS_ZOMBIE


def test_a_worker_that_ignores_cancel_is_ended(bench: Bench) -> None:
    bench.command = script("import time; time.sleep(600)")
    bench.limits = Limits(look_every=0.02, after_a_command=0.3)
    runs = bench.start()
    bench.submit(runs)
    wait_for(lambda: runs.get("run-1").state is RunState.RUNNING)
    runs.cancel("run-1")
    assert runs.join("run-1").state is RunState.CANCELLED


def test_time_asleep_does_not_count_as_silence(bench: Bench) -> None:
    from nx_engine.modules.compute.runs.manager import _Silence

    now = 0.0
    silence = _Silence(Limits(), lambda: now)
    now = 8 * 3600.0  # The lid was closed for a night.
    silence.look([])
    assert not silence.is_too_long
    for _ in range(800):
        now += 5
        silence.look([])
    assert silence.is_too_long


def test_a_slow_gpu_gets_more_time(bench: Bench) -> None:
    from nx_engine.modules.compute.runs.manager import _Silence

    now = 0.0
    silence = _Silence(Limits(), lambda: now)
    step = {"type": "step"}
    silence.look([step])
    for _ in range(300):
        now += 1
        silence.look([])
    silence.look([step])
    assert silence.limit == pytest.approx(6000)


@pytest.mark.parametrize(
    ("log", "code", "words"),
    [
        (b"torch.OutOfMemoryError: CUDA out of memory. Tried", 1, "GPU memory"),
        (b"OSError: [Errno 28] No space left on device", 1, "disk is full"),
        (b"RuntimeError: The NVIDIA driver on your system is too old", 1, "driver is too old"),
        (b"ModuleNotFoundError: No module named 'peft'", 1, "not complete"),
        (b"", -9, "ended the training"),
        (b"", 0xC0000005, "0xC0000005"),
        (b"", None, "without a reason"),
    ],
)
def test_known_endings_are_explained(tmp_path: Path, log: bytes, code: int, words: str) -> None:
    file = tmp_path / "worker.log"
    file.write_bytes(b"The secret text of a customer\n" + log)
    reason, next_step = explain(code, file)
    assert words in reason
    assert next_step
    assert "customer" not in reason + next_step


# --- restarts of the app ---------------------------------------------------


def test_a_run_goes_on_while_the_app_is_closed_and_is_picked_up_again(bench: Bench) -> None:
    bench.command = fake_worker(speed=SLOW)
    first = bench.start()
    bench.submit(first)
    wait_for(lambda: len(first.events("run-1")) > 5)
    first.close()
    first.join("run-1")
    assert first.get("run-1").state is RunState.RUNNING

    second = bench.start()
    bench.command = script("raise SystemExit('a second worker was started')")
    second.pick_up()
    run = second.join("run-1")
    assert run.state is RunState.SUCCEEDED, run.reason
    starts = [e for e in second.events("run-1") if e.data["type"] == "start"]
    assert len(starts) == 1


def test_a_run_that_ended_while_the_app_was_closed(bench: Bench) -> None:
    bench.command = fake_worker(speed=3_000)
    first = bench.start()
    run_dir = bench.submit(first)
    wait_for(lambda: len(first.events("run-1")) > 5)
    first.close()
    first.join("run-1")
    file = EventFile(RunFolder(run_dir).events)
    wait_for(lambda: any(event["type"] == "end" for event in file.read_new()))
    second = bench.start()
    second.pick_up()
    assert second.join("run-1").state is RunState.SUCCEEDED


def test_after_a_power_cut_the_run_goes_on_from_its_checkpoint(bench: Bench) -> None:
    bench.command = fake_worker(speed=SLOW)
    first = bench.start()
    bench.submit(first)
    wait_for(lambda: len(first.events("run-1")) > 10)
    first.close()
    first.join("run-1")
    worker = _process_of(bench, "run-1")
    assert worker is not None
    assert worker.end()

    bench.command = fake_worker()
    second = bench.start()
    second.pick_up()
    run = second.join("run-1")
    assert run.state is RunState.SUCCEEDED, run.reason
    starts = [e for e in second.events("run-1") if e.data["type"] == "start"]
    assert len(starts) == 2


def test_a_cancel_just_before_a_power_cut_is_kept(bench: Bench) -> None:
    bench.command = script("import time; time.sleep(600)")
    first = bench.start()
    bench.submit(first)
    wait_for(lambda: _process_of(bench, "run-1"))
    first.close()
    first.join("run-1")
    first.cancel("run-1")
    worker = _process_of(bench, "run-1")
    assert worker is not None
    worker.end()
    second = bench.start()
    second.pick_up()
    assert second.join("run-1").state is RunState.CANCELLED


def test_another_process_with_the_same_number_is_not_taken_for_the_worker() -> None:
    me = psutil.Process()
    assert Worker.find(f"{me.pid}:{me.create_time():.3f}") is not None
    assert Worker.find(f"{me.pid}:{me.create_time() - 60:.3f}") is None
    assert Worker.find(None) is None
    assert Worker.find("nonsense") is None


# --- what the worker gets to see -------------------------------------------


def test_the_worker_does_not_see_tokens_or_the_users_own_python() -> None:
    seen = clean_environment(
        {"HF_HUB_OFFLINE": "1"},
        {
            "HOME": "/home/sample",
            "LC_ALL": "C.UTF-8",
            "HF_TOKEN": "sample",
            "AWS_SECRET_ACCESS_KEY": "sample",
            "PYTHONPATH": "/home/sample/lib",
            "VIRTUAL_ENV": "/home/sample/venv",
            "LD_LIBRARY_PATH": "/opt/cuda/lib",
            "https_proxy": "http://proxy",
        },
    )
    assert seen == {"HOME": "/home/sample", "LC_ALL": "C.UTF-8", "HF_HUB_OFFLINE": "1"}


SHOW = (
    "import json, os, pathlib; pathlib.Path('seen.json').write_text(json.dumps(dict(os.environ)))"
)


def test_the_worker_uses_the_chosen_gpu_and_keeps_its_cache_with_the_run(bench: Bench) -> None:
    bench.command = script(SHOW)
    bench.gpu = Gpu(id="GPU-1234", vendor=GpuVendor.NVIDIA, name="Sample GPU")
    runs = bench.start()
    run_dir = bench.submit(runs)
    runs.join("run-1")
    seen = json.loads((run_dir / "seen.json").read_text())
    assert seen["CUDA_VISIBLE_DEVICES"] == "GPU-1234"
    assert seen["HF_HOME"].startswith(str(run_dir))
    assert seen["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)


# --- the event file --------------------------------------------------------


def test_broken_and_half_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    file = EventFile(path)
    assert file.read_new() == []
    good = [json.dumps({"seq": n, "type": "step"}).encode() for n in range(1, 5)]
    path.write_bytes(good[0] + b"\n{broken\n" + good[1] + b"\n" + good[2][:7])
    assert [e["seq"] for e in file.read_new()] == [1, 2]
    with path.open("ab") as more:
        more.write(good[2][7:] + b"\n" + good[3] + b"\n")
    assert [e["seq"] for e in file.read_new()] == [3, 4]
    assert [e["seq"] for e in file.after(1, 2)] == [2, 3]
    assert file.after(4, 10) == []
