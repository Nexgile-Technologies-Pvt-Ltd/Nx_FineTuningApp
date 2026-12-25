"""DSK-8: a run on a GPU server over SSH. #135.

The server is a real `sshd` on this computer. The worker there is the fake training worker,
which writes made-up events and trains nothing."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import (
    Gpu,
    PackKind,
    PackMissingError,
    RunState,
)
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    BaseModelRef,
    Method,
    RowsFile,
    RunFolder,
    RunInputs,
    StageInputs,
    Target,
    TargetKind,
    Teacher,
    dump_run_file,
    file_digest,
)
from nx_engine.core.db import Database
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.training import Scenario, sample_events, sample_spec
from nx_engine.modules.compute.models import RunRow
from nx_engine.modules.compute.runs.manager import Limits, Runs
from nx_engine.modules.compute.runs.places import Job, ThisComputer
from nx_engine.modules.compute.servers import place as places
from nx_engine.modules.compute.servers import ssh as settings
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.servers.place import OnServer, Others, Pace
from nx_engine.modules.compute.servers.ssh import Ssh, Way

from .sample_server import NEEDS_SSHD, Cable, SampleServer
from .test_runs import ENGINE, PACK, wait_for
from .test_ssh import way_to

pytestmark = NEEDS_SSHD
SERVER = "sample-server"
ROWS = b'{"text": "a made-up row"}\n'


class SampleAccess:
    """One saved server, without the table and the settings around it."""

    name = "sample server"
    keeps_nothing = False

    def __init__(self, ssh: Ssh, way: Way, server: SampleServer, database: Database) -> None:
        self.ssh, self.way, self.server, self.database = ssh, way, server, database
        self.removes_runs = True
        self.others: Others | None = None
        self.has_pack = True
        self.opened = 0
        self.left: list[tuple[str, Mapping[str, int] | None]] = []

    def open(self) -> Link:
        self.opened += 1
        return Link.open(self.ssh, self.way, str(self.server.home))

    def install(self, link: Link) -> Iterator[str]:
        raise NotImplementedError

    def python(self, link: Link, kind: PackKind, version: str) -> str:
        if not self.has_pack:
            raise PackMissingError(f"The training software is not on {self.name}.")
        return f"packs/{kind.value}/{version}/bin/python"

    def free_gpu(self, link: Link) -> tuple[Gpu | None, Others | None]:
        return None, self.others

    def begun(self, run_id: str) -> None:
        self._is_there(run_id, True)

    def settled(self, run_id: str, left: Mapping[str, int] | None) -> None:
        self.left.append((run_id, left))
        self._is_there(run_id, False)

    def _is_there(self, run_id: str, is_there: bool) -> None:
        with self.database.session() as session:
            session.get_one(RunRow, run_id).is_there = is_there


class Bench:
    """The app here, the server there, and a cable in between."""

    def __init__(self, folder: Path, database: Database, server: SampleServer) -> None:
        self.folder, self.database, self.server = folder, database, server
        self.security = FakeSecurity()
        self.cable = Cable(server.port)
        ssh = Ssh(lambda: self.security, agent_socket=lambda: None)
        way = way_to(server, ssh, port=self.cable.port)
        self.access = SampleAccess(ssh, way, server, database)
        self.scenario, self.speed = Scenario.HEALTHY, 1_000_000.0
        self.program: str | None = None
        self.pace = Pace(look_every=0.02, step=0.05, first_wait=0.1, longest_wait=0.5)
        self.states: list[str] = []
        self.opened: list[Runs] = []
        self.model = folder / "Modell"
        self.model.mkdir()
        (self.model / "config.json").write_text("{}")
        (self.model / "model.safetensors").write_bytes(b"made up" * 1000)
        self.teachers: dict[BaseModelRef, Path] = {}

    def start(self) -> Runs:
        """The app. A second call is what happens after it was closed and opened again."""
        place = OnServer(
            self.access,
            lambda: {"PYTHONPATH": ENGINE},
            pace=self.pace,
            command=self._command,
        )
        runs = Runs(
            self.database.session,
            self.database.read_session,
            lambda target: place,
            lambda: self.security,
            publish=lambda topic, data: (
                self.states.append(data["state"]) if topic == "compute.run_changed" else None
            ),
            limits=Limits(look_every=0.02),
        )
        self.opened.append(runs)
        return runs

    def _command(self, python: str, job: Job, folder: str) -> list[str]:
        if self.program is not None:
            return [sys.executable, "-c", self.program]
        options = ["--scenario", self.scenario.value, "--speed", str(self.speed)]
        module = "nx_engine.fakes.training"
        return [sys.executable, "-m", module, "--run-dir", folder, *options]

    def submit(self, runs: Runs, run_id: str = "run-1") -> Path:
        run_dir = self.folder / "Läufe" / run_id
        (run_dir / "data").mkdir(parents=True)
        spec = sample_spec().model_copy(update={"target": Target(kind=TargetKind.SSH, id=SERVER)})
        if self.teachers:
            stages = tuple(
                spec.stages[0].model_copy(
                    update={"method": Method.DISTIL_ON_POLICY, "teacher": Teacher(model=model)}
                )
                for model in self.teachers
            )
            spec = spec.model_copy(update={"stages": stages})
        (run_dir / "run.yaml").write_text(dump_run_file(spec), encoding="utf-8")
        rows = run_dir / "data" / "train.jsonl"
        rows.write_bytes(ROWS * 500)
        inputs = RunInputs(
            run_id="sample",
            run_file_digest=spec.digest,
            stages=(
                StageInputs(
                    train=RowsFile(path="data/train.jsonl", sha256=file_digest(rows), rows=500)
                ),
            )
            * len(spec.stages),
        )
        (run_dir / "inputs.json").write_text(inputs.model_dump_json(by_alias=True))
        runs.submit(
            run_id=run_id,
            name=f"Sample {run_id}",
            target_id=SERVER,
            run_dir=run_dir,
            model_dir=self.model,
            teacher_dirs=list(self.teachers.values()),
            pack=PACK,
        )
        return run_dir

    def there(self, run_id: str = "run-1") -> Path:
        return self.server.home / "runs" / run_id

    def files_there(self) -> set[str]:
        home = self.server.home
        return {str(file.relative_to(home)) for file in home.rglob("*") if file.is_file()}

    def events(self, run_dir: Path) -> list[dict[str, Any]]:
        return [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines()]

    def worker(self, run_id: str = "run-1") -> int | None:
        try:
            session = json.loads((self.there(run_id) / "session.json").read_text())
        except OSError:
            return None
        return int(session["process"]) if "process" in session else None

    def close(self) -> None:
        for runs in self.opened:
            runs.close()
        for session in self.server.home.glob("runs/*/session.json"):
            number = json.loads(session.read_text()).get("process")
            if number:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(number, signal.SIGKILL)
        self.cable.close()
        for runs in self.opened:
            for run in runs.all():
                runs.join(run.id, 10)


@pytest.fixture
def bench(tmp_path: Path, workspace: Database, monkeypatch: pytest.MonkeyPatch) -> Iterator[Bench]:
    # A cable that was pulled is noticed after 2 seconds, not after 30.
    monkeypatch.setattr(settings, "ALIVE_EVERY", 1)
    monkeypatch.setattr(settings, "ALIVE_TIMES", 2)
    monkeypatch.setattr(settings, "CONNECT_SECONDS", 2)
    server = SampleServer(tmp_path / "server")
    bench = Bench(tmp_path, workspace, server)
    yield bench
    bench.close()
    server.stop()


def count(run_dir: Path, kind: str) -> int:
    try:
        return (run_dir / "events.jsonl").read_text().count(f'"{kind}"')
    except OSError:
        return 0


def steps(run_dir: Path) -> int:
    return count(run_dir, "step")


def test_a_run_from_start_to_end(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs)
    run = runs.join("run-1")
    assert (run.state, run.reason) == (RunState.SUCCEEDED, None)
    assert bench.states == ["running", "succeeded"]
    events = bench.events(run_dir)
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert events[-1]["type"] == "end"
    # The result is here, with every checkpoint complete.
    checkpoints = list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE))
    assert checkpoints and RunFolder(run_dir).adapter.is_dir()
    assert not list(run_dir.rglob("*.part"))
    # The proof: a listing of the server. Only the base model stays, for the next run.
    assert bench.access.left == [("run-1", {})]
    assert {name.split("/")[0] for name in bench.files_there()} == {"models"}
    assert not bench.there().exists()


def test_the_data_stays_when_the_user_wants_that(bench: Bench) -> None:
    bench.access.removes_runs = False
    runs = bench.start()
    bench.submit(runs)
    assert runs.join("run-1").state is RunState.SUCCEEDED
    assert (bench.there() / "data" / "train.jsonl").read_bytes() == ROWS * 500
    assert bench.access.left == [("run-1", None)]


def test_the_model_is_sent_once(bench: Bench) -> None:
    runs = bench.start()
    bench.submit(runs)
    runs.join("run-1")
    first = bench.files_there()
    model = next((bench.server.home / "models").iterdir()) / "model.safetensors"
    before = model.stat().st_mtime_ns
    bench.submit(runs, "run-2")
    assert runs.join("run-2").state is RunState.SUCCEEDED
    assert bench.files_there() == first
    assert model.stat().st_mtime_ns == before


def test_a_teacher_goes_there_too_and_a_model_that_is_both_goes_once(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[str] = []

    def words(self: Any, python: str, root: str, run: str) -> list[str]:
        self._command = None
        given.extend(real(self, python, root, run))
        return bench._command(python, self._job, run)

    real = places.RemoteWorker._words
    monkeypatch.setattr(places.RemoteWorker, "_words", words)
    teacher = bench.folder / "Lehrer"
    teacher.mkdir()
    (teacher / "config.json").write_text('{"made up": true}')
    base = sample_spec().base_model
    bench.teachers = {
        base: bench.model,
        base.model_copy(update={"id": "sample/teacher"}): teacher,
    }
    runs = bench.start()
    bench.submit(runs)
    assert runs.join("run-1").state is RunState.SUCCEEDED
    folders = sorted(folder.name for folder in (bench.server.home / "models").iterdir())
    assert len(folders) == 2
    teachers = [given[place + 1] for place, word in enumerate(given) if word == "--teacher-dir"]
    assert teachers[0] == given[given.index("--model-dir") + 1]
    assert "sample-teacher" in teachers[1]
    assert sorted(Path(folder).name for folder in teachers) == folders


def test_the_cable_is_pulled_while_the_run_works(bench: Bench) -> None:
    bench.speed = 60.0
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: steps(run_dir) > 2)
    bench.cable.pull()
    wait_for(lambda: not runs.get("run-1").connected)
    run = runs.get("run-1")
    assert run.state is RunState.RUNNING
    assert run.step and "tries again" in run.step
    seen = steps(run_dir)
    before = steps(bench.there())
    wait_for(lambda: steps(bench.there()) > before + 5)  # The run goes on there.
    assert steps(run_dir) == seen
    bench.cable.plug_in()
    wait_for(lambda: runs.get("run-1").connected and steps(run_dir) > seen + 5)
    run = runs.join("run-1", 100)
    assert (run.state, run.reason) == (RunState.SUCCEEDED, None)
    numbers = [event["seq"] for event in bench.events(run_dir)]
    assert numbers == list(range(1, len(numbers) + 1))


@pytest.mark.skipif(os.environ.get("NX_LONG_TESTS") != "1", reason="set NX_LONG_TESTS=1")
@pytest.mark.timeout(1500)
def test_the_cable_is_pulled_for_ten_minutes(
    tmp_path: Path, workspace: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The words of the acceptance criterion, with the real waiting times. 14 minutes."""
    server = SampleServer(tmp_path / "server")
    bench = Bench(tmp_path, workspace, server)
    monkeypatch.setattr(bench, "pace", Pace())
    try:
        runs = bench.start()
        events = sample_events(Scenario.HEALTHY)
        bench.speed = events[-1].elapsed_s / 800
        run_dir = bench.submit(runs)
        wait_for(lambda: steps(run_dir) > 2, 120)
        bench.cable.pull()
        time.sleep(600)
        run, seen, there = runs.get("run-1"), steps(run_dir), steps(bench.there())
        assert (run.state, run.connected) == (RunState.RUNNING, False)
        assert there > seen + 5
        bench.cable.plug_in()
        plugged_in = time.monotonic()
        wait_for(lambda: steps(run_dir) >= there, 180)
        print(f"caught up after {time.monotonic() - plugged_in:.0f} s, {seen} to {there} steps")
        run = runs.join("run-1", 300)
        assert (run.state, run.reason) == (RunState.SUCCEEDED, None)
        numbers = [event["seq"] for event in bench.events(run_dir)]
        assert numbers == list(range(1, len(numbers) + 1))
        assert not bench.there().exists()
    finally:
        bench.close()
        server.stop()


def test_the_cable_is_pulled_while_files_are_sent(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.modules.compute.servers.link.PIECE", 64 * 1024)
    (bench.model / "model.safetensors").write_bytes(os.urandom(60_000_000))
    runs = bench.start()
    bench.submit(runs)

    def part() -> int:
        return sum(file.stat().st_size for file in bench.server.home.rglob("*.part"))

    wait_for(lambda: part() > 1_000_000 and "Sending" in (runs.get("run-1").step or ""))
    bench.cable.pull()
    wait_for(lambda: not runs.get("run-1").connected)
    arrived = part()
    assert 0 < arrived < 60_000_000
    before = _sent(bench)
    bench.cable.plug_in()
    assert runs.join("run-1").state is RunState.SUCCEEDED
    assert _sent(bench) - before < 60_000_000 - arrived + 5_000_000


def _sent(bench: Bench) -> int:
    return sum(one.bytes_sent for one in bench.security.egress.connections)


def test_the_result_goes_on_after_a_break(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nx_engine.modules.compute.servers.link.PIECE", 64 * 1024)
    size = 60_000_000
    bench.program = _worker_with(
        "import os; os.makedirs('adapter'); "
        f"open('adapter/large.safetensors', 'wb').write(os.urandom({size}))"
    )
    runs = bench.start()
    run_dir = bench.submit(runs)
    part = run_dir / "adapter" / "large.safetensors.part"
    wait_for(lambda: part.is_file() and part.stat().st_size > 1_000_000)
    bench.cable.pull()
    wait_for(lambda: not runs.get("run-1").connected)
    arrived = part.stat().st_size
    assert 0 < arrived < size
    bench.cable.plug_in()
    assert runs.join("run-1").state is RunState.SUCCEEDED
    assert (run_dir / "adapter" / "large.safetensors").stat().st_size == size
    assert not bench.there().exists()


SUCCEEDED = {"seq": 1, "type": "end", "state": "succeeded", "elapsed_s": 1}


def _worker_with(work: str, end: Mapping[str, Any] = SUCCEEDED) -> str:
    line = json.dumps(end) + "\n"
    return f"{work}\nopen('events.jsonl', 'a').write({line!r})"


@pytest.mark.parametrize("when", ["while it works", "after its end"])
def test_the_app_is_closed_meanwhile(bench: Bench, when: str) -> None:
    bench.speed = 60.0 if when == "while it works" else 3_000.0
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: steps(run_dir) > 2)
    runs.close()
    assert runs.get("run-1").state is RunState.RUNNING
    if when == "after its end":
        wait_for(lambda: (bench.there() / "exit.json").is_file())
    bench.speed = 1.0  # A second worker would be noticed.
    again = bench.start()
    again.pick_up()
    if when == "while it works":
        first = bench.worker()
        wait_for(lambda: steps(run_dir) > 10)
        assert bench.worker() == first
    assert again.join("run-1", 100).state is RunState.SUCCEEDED
    numbers = [event["seq"] for event in bench.events(run_dir)]
    assert numbers == list(range(1, len(numbers) + 1))
    assert not bench.there().exists()


def test_the_app_is_closed_while_files_are_sent(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.modules.compute.servers.link.PIECE", 64 * 1024)
    (bench.model / "model.safetensors").write_bytes(os.urandom(60_000_000))
    runs = bench.start()
    bench.submit(runs)
    wait_for(lambda: list(bench.server.home.rglob("*.part")))
    runs.close()
    again = bench.start()
    again.pick_up()
    assert again.join("run-1").state is RunState.SUCCEEDED


def test_pause_and_resume(bench: Bench) -> None:
    bench.speed = 60.0
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: count(run_dir, "checkpoint"), 60)
    runs.pause("run-1")
    assert runs.join("run-1").state is RunState.PAUSED
    # What the run needs to go on is on both computers.
    assert list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE))
    assert (bench.there() / "data").is_dir()
    bench.speed = 1_000_000.0
    runs.resume("run-1")
    assert runs.join("run-1").state is RunState.SUCCEEDED
    assert [e["state"] for e in bench.events(run_dir) if e["type"] == "end"] == [
        "paused",
        "succeeded",
    ]
    assert not bench.there().exists()


def test_a_paused_run_goes_on_when_the_server_has_lost_its_files(bench: Bench) -> None:
    bench.speed = 60.0
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: steps(run_dir) > 2)
    runs.pause("run-1")
    runs.join("run-1")
    shutil.rmtree(bench.there())
    bench.speed = 1_000_000.0
    runs.resume("run-1")
    assert runs.join("run-1").state is RunState.SUCCEEDED
    starts = [e for e in bench.events(run_dir) if e["type"] == "start"]
    assert len(starts) == 2


def test_cancel_while_it_works_and_while_it_is_paused(bench: Bench) -> None:
    bench.speed = 60.0
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: steps(run_dir) > 2)
    runs.cancel("run-1")
    assert runs.join("run-1").state is RunState.CANCELLED
    assert not bench.there().exists()
    second = bench.submit(runs, "run-2")
    wait_for(lambda: steps(second) > 2)
    runs.pause("run-2")
    runs.join("run-2")
    assert bench.there("run-2").is_dir()
    assert runs.cancel("run-2").state is RunState.CANCELLED
    wait_for(lambda: ("run-2", {}) in bench.access.left)
    assert not bench.there("run-2").exists()


def test_cancel_while_the_server_cannot_be_reached(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.speed = 60.0
    runs = bench.start()
    runs._limits = Limits(look_every=0.02, after_a_command=1.0)
    run_dir = bench.submit(runs)
    wait_for(lambda: steps(run_dir) > 2)
    bench.cable.pull()
    wait_for(lambda: not runs.get("run-1").connected)
    runs.cancel("run-1")
    assert runs.join("run-1").state is RunState.CANCELLED
    assert bench.worker()  # The app knows that it still has to look after this.
    bench.cable.plug_in()
    runs.tidy(SERVER)
    wait_for(lambda: bench.access.left == [("run-1", {})])
    assert not bench.there().exists()


def test_somebody_else_uses_the_gpu(bench: Bench) -> None:
    bench.access.others = Others(words="python3 of “maria” with 11 GB")
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.PAUSED
    assert run.reason and "maria" in run.reason
    assert bench.files_there() == set()  # Nothing was sent, and nothing started.
    again = bench.start()
    again.pick_up()
    assert again.get("run-1").state is RunState.PAUSED
    again.resume("run-1")
    assert again.join("run-1").state is RunState.SUCCEEDED


def test_the_training_software_is_missing_there(bench: Bench) -> None:
    bench.access.has_pack = False
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert (run.state, run.reason) == (
        RunState.FAILED,
        "The training software is not on sample server.",
    )
    assert bench.files_there() == set()


def test_a_server_that_is_off_at_the_start(bench: Bench) -> None:
    bench.server.stop()
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.PAUSED
    assert run.reason and run.next_step
    bench.server.start()
    runs.resume("run-1")
    assert runs.join("run-1").state is RunState.SUCCEEDED


def _restart_the_server(bench: Bench) -> None:
    """Every program ends, and the number of the start is another one."""
    bench.server.stop()
    number = bench.worker()
    assert number
    place = bench.there() / "session.json"
    session = json.loads(place.read_text())
    place.write_text(json.dumps(session | {"boot": "the start before"}))
    os.killpg(number, signal.SIGKILL)
    time.sleep(0.2)
    (bench.there() / "exit.json").unlink(missing_ok=True)
    bench.server.start()


def test_the_server_restarts_after_a_checkpoint(bench: Bench) -> None:
    bench.speed = 60.0
    runs = bench.start()
    run_dir = bench.submit(runs)
    wait_for(lambda: count(run_dir, "checkpoint"), 60)
    bench.speed = 1_000_000.0
    _restart_the_server(bench)
    wait_for(lambda: runs.get("run-1").state is RunState.SUCCEEDED, 60)
    starts = [e for e in bench.events(run_dir) if e["type"] == "start"]
    assert len(starts) == 2
    assert not bench.there().exists()


def test_the_server_restarts_before_a_checkpoint(bench: Bench) -> None:
    """Without a checkpoint it could be the run that brings the server down."""
    bench.program = "import time; time.sleep(100)"
    runs = bench.start()
    bench.submit(runs)
    wait_for(bench.worker)
    _restart_the_server(bench)
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.reason and "restarted" in run.reason
    assert run.next_step and "Resume" in run.next_step


def test_the_disk_of_the_server_is_too_full(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(places, "SPARE_BYTES", 10**18)
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.PAUSED
    assert run.reason and "too full" in run.reason and run.next_step
    monkeypatch.undo()
    runs.resume("run-1")
    assert runs.join("run-1").state is RunState.SUCCEEDED


def test_the_disk_of_the_server_fills_up_during_the_run(bench: Bench) -> None:
    """The worker keeps the last good checkpoint and pauses. Its own tests show that."""
    end = {"type": "end", "state": "paused", "code": "disk_full", "elapsed_s": 5, "seq": 1}
    end |= {"message": "The disk is full. The checkpoint of step 4 is kept.", "next_step": "Free."}
    bench.program = _worker_with("", end) + "\nraise SystemExit(10)"
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.PAUSED
    assert run.reason and run.reason.startswith("On sample server: The disk is full.")
    assert bench.there().is_dir()
    bench.program = None
    runs.resume("run-1")
    assert runs.join("run-1").state is RunState.SUCCEEDED


def test_a_worker_that_crashes(bench: Bench) -> None:
    bench.program = "import sys; print('CUDA out of memory, made up'); sys.exit(7)"
    runs = bench.start()
    run_dir = bench.submit(runs)
    run = runs.join("run-1")
    assert run.state is RunState.FAILED and run.reason
    assert "made up" in (run_dir / "worker.log").read_text()
    assert not bench.there().exists()


def test_a_name_that_leads_out_of_the_folder(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that somebody else controls must not write anywhere on this computer."""
    real = Link.files

    def files(self: Link, path: str) -> dict[str, int]:
        found = real(self, path)
        return found | {"../../evil": 3} if "events.jsonl" in found else found

    monkeypatch.setattr(Link, "files", files)
    runs = bench.start()
    bench.submit(runs)
    run = runs.join("run-1")
    # The training itself has ended well, so this only shows in the run's own files.
    assert run.reason is None or "does not accept" in run.reason
    assert not list(bench.folder.rglob("evil"))


def test_the_same_run_file_works_here_and_there(bench: Bench) -> None:
    there = bench.start()
    remote = bench.submit(there)
    assert there.join("run-1").state is RunState.SUCCEEDED
    place = ThisComputer(
        lambda kind, version: PACK,
        lambda: {"PYTHONPATH": ENGINE},
        lambda: None,
        command=lambda pack, job: bench._command("", job, str(job.run_dir)),
    )
    here = Runs(
        bench.database.session,
        bench.database.read_session,
        lambda target: place,
        lambda: bench.security,
        limits=Limits(look_every=0.02),
    )
    bench.opened.append(here)
    local = bench.submit(here, "run-2")
    assert here.join("run-2").state is RunState.SUCCEEDED
    assert (local / "run.yaml").read_bytes() == (remote / "run.yaml").read_bytes()

    def shown(run_dir: Path) -> list[object]:
        return [(e["seq"], e["type"], e.get("loss")) for e in bench.events(run_dir)]

    assert shown(local) == shown(remote)
    # An empty log is not brought back.
    names = [
        {str(f.relative_to(run_dir)) for f in run_dir.rglob("*") if f.is_file()} - {"worker.log"}
        for run_dir in (local, remote)
    ]
    assert names[0] == names[1]
