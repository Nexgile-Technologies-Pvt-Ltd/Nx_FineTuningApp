"""TRN-10: runs of several business units share the GPUs of a cluster. #141.

The cluster is made up (`sample_cluster.py`), but the pods are real processes that connect to
the app, and the worker is the fake training worker, which writes made-up events."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import RunPriority, RunState
from nx_engine.contracts.security import OutsideRegionError
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    RowsFile,
    RunFolder,
    RunInputs,
    StageInputs,
    Target,
    TargetKind,
    dump_run_file,
    file_digest,
)
from nx_engine.core.db import Database
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.training import Scenario, sample_spec
from nx_engine.modules.compute.cluster import place as places
from nx_engine.modules.compute.cluster import service
from nx_engine.modules.compute.cluster.kube import Kube
from nx_engine.modules.compute.cluster.line import Identity, Lines
from nx_engine.modules.compute.cluster.place import OnCluster
from nx_engine.modules.compute.cluster.service import (
    TARGET_ID,
    Cluster,
    Overview,
    RunNote,
    ShareError,
)
from nx_engine.modules.compute.cluster.settings import ClusterSettings
from nx_engine.modules.compute.cluster.view import View
from nx_engine.modules.compute.models import RunRow
from nx_engine.modules.compute.runs.manager import Limits, Runs
from nx_engine.modules.compute.runs.places import Job
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.servers.place import Pace

from .sample_cluster import SampleCluster, SamplePod
from .sample_server import free_port
from .test_runs import ENGINE, LONG, PACK, wait_for
from .test_server_runs import ROWS, count, steps

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="not run: the helper in a pod needs Linux"),
    pytest.mark.timeout(2 * LONG),  # A single wait may take longer than the usual limit of a test.
]
CLAIMS, SALES = "Claims", "Sales"


class CareWithoutPacks(Cluster):
    """The software in the pod is what runs these tests."""

    def install(self, link: Link) -> Iterator[str]:
        yield "Sending the training software to the cluster"

    def python(self, link: Link) -> str:
        return "packs/python"

    def stock(self) -> None:
        return None


class Bench:
    """The app here, and the made-up cluster."""

    def __init__(
        self, folder: Path, database: Database, settings: ClusterSettings | None = None
    ) -> None:
        """`settings` for a real cluster (`test_real_cluster.py`)."""
        self.folder, self.database = folder, database
        self.security = FakeSecurity()
        self.there = SampleCluster(folder / "cluster")
        self.transport = None if settings else self.there.transport
        token = folder / "token"
        token.write_text("sample-account\n")
        self.settings = settings or ClusterSettings(
            namespace="runs",
            engine=f"127.0.0.1:{free_port()}",
            image="sample/python:3.12",
            token_file=token,
        )
        self.port = int(self.settings.engine.rpartition(":")[2])
        self.speed: dict[str, float] = {}
        self.scenario = Scenario.HEALTHY
        self.states: list[tuple[str, str]] = []
        self.opened: list[tuple[Runs, Cluster]] = []
        self.seconds_left: dict[str, float] = {}
        self.model = folder / "Modell"
        self.model.mkdir()
        (self.model / "config.json").write_text("{}")
        (self.model / "model.safetensors").write_bytes(b"made up" * 1000)

    def start(self) -> Runs:
        """The app. A second call is what happens after it was closed and opened again."""
        kube = Kube(self.settings, lambda: self.security, transport=self.transport)
        lines = Lines(
            self.port,
            lambda: Identity.saved(self.security),
            host="127.0.0.1" if self.transport else "",
        )

        def notes(run_ids: Sequence[str]) -> Mapping[str, RunNote]:
            return {
                run_id: RunNote(
                    name=name,
                    unit=unit or "",
                    priority=priority,
                    seconds_left=self.seconds_left.get(run_id, runs.seconds_left(run_id)),
                )
                for run_id, name, unit, priority in runs.in_queue(run_ids)
            }

        cluster = CareWithoutPacks(
            self.settings,
            kube,
            lines,
            self.database.session,
            self.database.read_session,
            lambda: self.security,
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            notes,
            view=View(self.settings, kube, fresh_seconds=0.05),
        )
        place = OnCluster(
            cluster,
            lambda: {"PYTHONPATH": ENGINE},
            pace=Pace(look_every=0.02, step=0.05, first_wait=0.1, longest_wait=0.5),
            command=self._command,
        )
        runs = Runs(
            self.database.session,
            self.database.read_session,
            lambda target: place,
            lambda: self.security,
            publish=lambda topic, data: (
                self.states.append((data["run_id"], data["state"]))
                if topic == "compute.run_changed"
                else None
            ),
            limits=Limits(look_every=0.02),
        )
        self.opened.append((runs, cluster))
        return runs

    @property
    def cluster(self) -> Cluster:
        return self.opened[-1][1]

    def _command(self, python: str, job: Job, folder: str) -> list[str]:
        speed = self.speed.get(job.run_id, 1_000_000.0)
        options = ["--scenario", self.scenario.value, "--speed", str(speed)]
        return [sys.executable, "-m", "nx_engine.fakes.training", "--run-dir", folder, *options]

    def submit(
        self,
        runs: Runs,
        run_id: str,
        unit: str = CLAIMS,
        priority: RunPriority = RunPriority.NORMAL,
        *,
        speed: float | None = None,
    ) -> Path:
        if speed is not None:
            self.speed[run_id] = speed
        run_dir = self.folder / "Läufe" / run_id
        (run_dir / "data").mkdir(parents=True)
        target = Target(kind=TargetKind.CLUSTER, id=TARGET_ID)
        spec = sample_spec().model_copy(update={"target": target})
        (run_dir / "run.yaml").write_text(dump_run_file(spec), encoding="utf-8")
        rows = run_dir / "data" / "train.jsonl"
        rows.write_bytes(ROWS * 50)
        train = RowsFile(path="data/train.jsonl", sha256=file_digest(rows), rows=50)
        inputs = RunInputs(
            run_id=run_id, run_file_digest=spec.digest, stages=(StageInputs(train=train),)
        )
        (run_dir / "inputs.json").write_text(inputs.model_dump_json(by_alias=True))
        runs.submit(
            run_id=run_id,
            name=f"Sample {run_id}",
            target_id=TARGET_ID,
            run_dir=run_dir,
            model_dir=self.model,
            pack=PACK,
            unit=unit,
            priority=priority,
        )
        there = self.there
        if self.transport and there.has_kueue and not (there.is_away or there.forbidden):
            # The order in the queue is that of the jobs, so the next run comes after this one.
            wait_for(lambda: there.job(run_id))
        return run_dir

    def overview(self) -> Overview:
        return self.cluster.overview()

    def events(self, run_dir: Path, kind: str = "") -> list[dict[str, Any]]:
        lines = (run_dir / "events.jsonl").read_text().splitlines()
        found = [json.loads(line) for line in lines]
        return [event for event in found if kind in ("", event["type"])]

    def close(self) -> None:
        for runs, cluster in self.opened:
            runs.close()
            cluster.close()
        self.there.close()
        for runs, _ in self.opened:
            for run in runs.all():
                runs.join(run.id, 10)


@pytest.fixture
def bench(tmp_path: Path, workspace: Database) -> Iterator[Bench]:
    bench = Bench(tmp_path, workspace)
    yield bench
    bench.close()


SLOW, STEADY = 1.5, 20.0
"""A run works for four minutes, or for 19 seconds with a checkpoint after 3."""


def works(runs: Runs, *run_ids: str) -> bool:
    return all(
        runs.get(run_id).state is RunState.RUNNING and runs.get(run_id).step is None
        for run_id in run_ids
    )


def has_more(run_dir: Path, kind: str, than: int) -> bool:
    return count(run_dir, kind) > than


def test_a_run_from_the_queue_to_its_end(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1")
    run = runs.join("run-1", LONG)
    assert (run.state, run.reason) == (RunState.SUCCEEDED, None)
    assert list(dict.fromkeys(state for _, state in bench.states)) == [
        "queued",
        "running",
        "succeeded",
    ]
    events = bench.events(run_dir)
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert RunFolder(run_dir).adapter.is_dir()
    assert list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE))
    # Nothing of the run stays in the cluster, neither its job nor its token.
    wait_for(bench.there.is_empty)
    assert bench.there.kinds("jobs") == bench.there.kinds("secrets") == []
    assert bench.there.tokens == {"Bearer sample-account"}


def test_a_run_that_never_had_to_wait_is_not_shown_as_waiting(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its pod is at work before the app looks for the first time."""
    runs = bench.start()
    make = bench.cluster.make

    def make_and_wait(job: Job, start: str) -> None:
        make(job, start)
        wait_for(lambda: bench.cluster.connected_pods(job.run_id))

    monkeypatch.setattr(bench.cluster, "make", make_and_wait)
    bench.submit(runs, "run-1", speed=SLOW)
    wait_for(lambda: works(runs, "run-1"), 60)
    assert ("run-1", "running") in bench.states
    assert runs.get("run-1").started_at is not None


def test_a_unit_gets_no_more_than_its_share_while_others_wait(bench: Bench) -> None:
    """The first acceptance criterion."""
    runs = bench.start()
    bench.cluster.give(CLAIMS, 2)
    bench.cluster.give(SALES, 2)
    for number in range(1, 5):
        bench.submit(runs, f"claims-{number}", CLAIMS, speed=SLOW)
    # Nobody else waits, so Claims uses the whole cluster.
    wait_for(lambda: works(runs, "claims-1", "claims-2", "claims-3", "claims-4"))
    bench.submit(runs, "sales-1", SALES, speed=SLOW)
    bench.submit(runs, "sales-2", SALES, speed=SLOW)
    bench.submit(runs, "sales-3", SALES, speed=SLOW)
    wait_for(lambda: works(runs, "sales-1", "sales-2"))
    shares = {share.unit: share for share in bench.overview().shares}
    assert (shares[CLAIMS].in_use, shares[CLAIMS].waiting) == (2, 2)
    assert (shares[SALES].in_use, shares[SALES].waiting) == (2, 1)
    # The newest ones had to go, and they say why.
    assert works(runs, "claims-1", "claims-2")
    run = runs.get("claims-3")
    assert run.state is RunState.QUEUED
    assert run.interruptions == 1
    assert run.reason == (
        "It was interrupted, because Sales needed GPUs of its own share again. It goes on from "
        "its last checkpoint. It is the next one of Claims. Claims uses 2 of its 2 GPUs, and "
        "the others are in use."
    )
    assert runs.get("claims-4").reason and "“Sample claims-3” is before it" in str(
        runs.get("claims-4").reason
    )
    waits = runs.get("sales-3").reason
    assert (
        waits
        == "It is the next one of Sales. Sales uses 2 of its 2 GPUs, and the others are in use."
    )


def test_an_urgent_run_interrupts_and_the_other_goes_on_from_its_checkpoint(bench: Bench) -> None:
    """The second acceptance criterion."""
    runs = bench.start()
    bench.cluster.give(CLAIMS, 4)
    for name in "abc":
        bench.submit(runs, name, speed=SLOW)
    wait_for(lambda: works(runs, *"abc"))
    # This one is over after 19 seconds, so it starts only when the others are at work.
    run_dir = bench.submit(runs, "d", speed=STEADY)
    wait_for(lambda: count(run_dir, "checkpoint") >= 1)
    bench.submit(runs, "later")
    bench.submit(runs, "urgent", priority=RunPriority.URGENT)
    wait_for(lambda: runs.get("d").state is RunState.QUEUED)
    reason = "because the more urgent run “Sample urgent” took its GPU"
    wait_for(lambda: reason in str(runs.get("d").reason))
    # Its place is before the run that came later.
    waiting = [run.run_id for run in bench.overview().runs if run.place]
    assert waiting[-2:] == ["d", "later"]
    assert ("d", "queued") in bench.states
    bench.speed["d"] = 1_000_000.0
    assert runs.join("urgent", LONG).state is RunState.SUCCEEDED
    run = runs.join("d", LONG)
    assert (run.state, run.interruptions) == (RunState.SUCCEEDED, 1)
    starts = bench.events(run_dir, "start")
    assert len(starts) == 2
    assert starts[1]["resumed_from_step"] > 0, starts[1]
    entries = [e for e in bench.security.audit.entries if e.action == "compute.run_interrupted"]
    assert [entry.object_id for entry in entries] == ["d"]


@pytest.mark.slow
def test_a_run_that_is_interrupted_again_and_again_is_protected(bench: Bench) -> None:
    bench.there.shrink()
    runs = bench.start()
    bench.cluster.give(CLAIMS, 1)
    run_dir = bench.submit(runs, "unlucky", speed=STEADY)
    with bench.database.session() as session:
        session.get_one(RunRow, "unlucky").interruptions = 1  # From the time before a pause.
    runs.pause("unlucky")
    runs.join("unlucky")
    runs.resume("unlucky")
    for number in (2, 3):
        wait_for(partial(has_more, run_dir, "checkpoint", count(run_dir, "checkpoint")))
        name = f"urgent-{number}"
        bench.submit(runs, name, priority=RunPriority.URGENT)
        runs.join(name, LONG)
        assert runs.get("unlucky").interruptions == number
    wait_for(lambda: works(runs, "unlucky"))
    # The next urgent run has to wait, although it is more urgent.
    bench.submit(runs, "urgent-4", priority=RunPriority.URGENT)
    wait_for(lambda: bench.there.job("urgent-4"))
    (unlucky,) = [run for run in bench.overview().runs if run.run_id == "unlucky"]
    assert unlucky.is_protected and unlucky.is_at_work
    assert runs.join("unlucky", LONG).state is RunState.SUCCEEDED
    assert runs.get("unlucky").interruptions == 3
    assert runs.join("urgent-4", LONG).state is RunState.SUCCEEDED


@pytest.mark.slow
def test_a_share_is_lowered_below_what_the_unit_uses(bench: Bench) -> None:
    runs = bench.start()
    bench.cluster.give(CLAIMS, 4)
    names = [f"claims-{n}" for n in range(4)]
    for name in names:
        bench.submit(runs, name, speed=STEADY)
    wait_for(lambda: works(runs, *names))
    bench.cluster.give(CLAIMS, 1)
    bench.cluster.give(SALES, 3)
    bench.submit(runs, "claims-late")
    bench.submit(runs, "sales-1", SALES)
    shares = {share.unit: share for share in bench.overview().shares}
    # What was taken away still counts for Claims until its runs end.
    assert (shares[CLAIMS].gpus, shares[CLAIMS].now, shares[CLAIMS].in_use) == (1, 4, 4)
    assert (shares[SALES].gpus, shares[SALES].now) == (3, 0)
    held = "The share of Claims was made smaller. It starts when enough of its runs have ended."
    wait_for(lambda: runs.get("claims-late").reason == held)
    for name in (*names, "sales-1", "claims-late"):
        assert runs.join(name, LONG).state is RunState.SUCCEEDED
        assert runs.get(name).interruptions == 0
    shares = {share.unit: share for share in bench.overview().shares}
    wait_for(lambda: [share.now for share in bench.overview().shares] == [1, 3])


def test_nobody_gives_away_more_gpus_than_there_are(bench: Bench) -> None:
    bench.start()
    bench.cluster.give(CLAIMS, 3)
    with pytest.raises(ShareError, match="has 4 GPUs, and the other units have 3 of them"):
        bench.cluster.give(SALES, 2)
    bench.cluster.give(" claims ", 2)  # The same unit.
    bench.cluster.give(SALES, 2)
    assert [(share.unit, share.gpus) for share in bench.overview().shares] == [
        (CLAIMS, 2),
        (SALES, 2),
    ]
    changes = [e for e in bench.security.audit.entries if e.action.endswith("share_changed")]
    assert [dict(entry.details) for entry in changes] == [
        {"before": 0, "gpus": 3},
        {"before": 3, "gpus": 2},
        {"before": 0, "gpus": 2},
    ]


def test_a_server_of_the_cluster_dies(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1", speed=STEADY)
    wait_for(lambda: count(run_dir, "checkpoint"))
    # The checkpoint is here before the server is gone.
    wait_for(lambda: list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE)))
    first = bench.there.pod("run-1")
    assert first
    bench.speed["run-1"] = 1_000_000.0
    bench.there.fail_node(first.node)
    run = runs.join("run-1", LONG)
    # Nobody interrupted it, so this does not count towards its protection.
    assert (run.state, run.reason, run.interruptions) == (RunState.SUCCEEDED, None, 0)
    starts = bench.events(run_dir, "start")
    assert len(starts) == 2 and starts[1]["resumed_from_step"] > 0
    numbers = [event["seq"] for event in bench.events(run_dir)]
    assert numbers == sorted(set(numbers))


def test_a_server_of_the_cluster_hangs(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The connection to the pod stays open, and nobody answers any more."""
    monkeypatch.setattr(service, "WATCH_SECONDS", 0.2)
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1", speed=STEADY)
    wait_for(lambda: list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE)))
    first = bench.there.pod("run-1")
    assert first
    bench.speed["run-1"] = 1_000_000.0
    bench.there.freeze_node(first.node)
    run = runs.join("run-1", LONG)
    assert (run.state, run.reason, run.interruptions) == (RunState.SUCCEEDED, None, 0)
    starts = bench.events(run_dir, "start")
    assert len(starts) == 2 and starts[1]["resumed_from_step"] > 0


def test_a_place_that_is_lost_again_and_again(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1", speed=0.001)
    seen: list[SamplePod | None] = [None]

    def is_there() -> bool:
        is_new = works(runs, "run-1") and bench.there.pod("run-1") not in seen
        return is_new or runs.get("run-1").state is RunState.FAILED

    until = time.monotonic() + 60
    while runs.get("run-1").state is not RunState.FAILED and time.monotonic() < until:
        # A pod that was replaced before the app looked again does not count.
        wait_for(is_there)
        if pod := bench.there.pod("run-1"):
            seen.append(pod)
            pod.kill()
    run = runs.join("run-1", LONG)
    assert run.state is RunState.FAILED
    assert run.reason and "was lost 3 times before the run could save a checkpoint" in run.reason
    assert not list(run_dir.rglob("*.part"))
    assert bench.there.kinds("jobs") == []


def test_the_pod_has_too_little_memory(bench: Bench) -> None:
    runs = bench.start()
    bench.submit(runs, "run-1", speed=SLOW)
    wait_for(lambda: works(runs, "run-1"))
    pod = bench.there.pod("run-1")
    assert pod
    pod.ended_by = "OOMKilled"
    pod.kill()
    run = runs.join("run-1", LONG)
    assert run.state is RunState.FAILED
    assert run.reason and "needed more memory than its place" in run.reason
    assert run.next_step and "cluster.memory" in run.next_step


@pytest.mark.slow
def test_the_app_is_closed_meanwhile(bench: Bench) -> None:
    """One run works, and one waits in the queue."""
    bench.there.shrink()
    runs = bench.start()
    run_dir = bench.submit(runs, "works", speed=STEADY)
    wait_for(lambda: steps(run_dir) > 2)
    bench.submit(runs, "waits")
    wait_for(lambda: "next one" in str(runs.get("waits").reason))
    worker, jobs = bench.there.pod("works"), bench.there.kinds("jobs")
    runs.close()
    bench.cluster.close()
    bench.states.clear()
    again = bench.start()
    assert {again.get("works").state, again.get("waits").state} == {
        RunState.RUNNING,
        RunState.QUEUED,
    }
    again.pick_up()
    seen = steps(run_dir)
    wait_for(lambda: steps(run_dir) > seen + 5)
    assert bench.there.pod("works") is worker
    assert [job["metadata"]["uid"] for job in bench.there.kinds("jobs")] == [
        job["metadata"]["uid"] for job in jobs
    ]
    assert ("works", "queued") not in bench.states
    for name in ("works", "waits"):
        assert again.join(name, LONG).state is RunState.SUCCEEDED
    assert len(bench.events(run_dir, "start")) == 1


def test_pause_and_cancel_in_the_queue(bench: Bench) -> None:
    bench.there.shrink()
    runs = bench.start()
    bench.submit(runs, "works", speed=SLOW)
    wait_for(lambda: works(runs, "works"))
    for name in ("paused", "cancelled"):
        bench.submit(runs, name)
        wait_for(partial(bench.there.job, name))
    assert runs.pause("paused").state in (RunState.QUEUED, RunState.PAUSED)
    assert runs.join("paused").state is RunState.PAUSED
    runs.cancel("cancelled")
    assert runs.join("cancelled").state is RunState.CANCELLED
    assert bench.there.job("paused") is bench.there.job("cancelled") is None
    runs.cancel("works")
    assert runs.join("works", LONG).state is RunState.CANCELLED
    assert runs.get("paused").reason is None
    runs.resume("paused")
    assert runs.join("paused", LONG).state is RunState.SUCCEEDED


def test_pause_at_work_and_resume(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1", speed=STEADY)
    wait_for(lambda: count(run_dir, "checkpoint"))
    runs.pause("run-1")
    assert runs.join("run-1", LONG).state is RunState.PAUSED
    # The GPU is free for others, and everything that the run needs is here.
    assert bench.there.in_use() == 0
    assert list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE))
    bench.speed["run-1"] = 1_000_000.0
    runs.resume("run-1")
    assert runs.join("run-1", LONG).state is RunState.SUCCEEDED
    assert bench.events(run_dir, "start")[1]["resumed_from_step"] > 0


def test_an_interrupted_run_is_cancelled_while_it_waits(bench: Bench) -> None:
    """What its worker said about its end does not count any more."""
    bench.there.shrink()
    runs = bench.start()
    bench.cluster.give(CLAIMS, 1)
    bench.submit(runs, "run-1", speed=STEADY)
    wait_for(lambda: works(runs, "run-1"))
    bench.submit(runs, "urgent", priority=RunPriority.URGENT, speed=SLOW)
    wait_for(lambda: works(runs, "urgent"))
    assert runs.get("run-1").state is RunState.QUEUED
    runs.cancel("run-1")
    assert runs.join("run-1").state is RunState.CANCELLED


@pytest.mark.slow
def test_the_cluster_does_not_answer_for_a_while(bench: Bench) -> None:
    bench.there.is_away = True
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1", speed=STEADY)
    wait_for(lambda: "does not answer" in str(runs.get("run-1").reason))
    assert runs.get("run-1").state is RunState.QUEUED
    bench.there.is_away = False
    wait_for(lambda: steps(run_dir) > 2)
    bench.there.is_away = True
    seen = steps(run_dir)
    wait_for(lambda: steps(run_dir) > seen + 5, 60)  # The line to the pod is another one.
    bench.there.is_away = False
    run = runs.join("run-1", LONG)
    assert (run.state, run.reason) == (RunState.SUCCEEDED, None)


@pytest.mark.parametrize(
    ("problem", "words"),
    [
        ("no Kueue", "Kueue is missing, or it is too old"),
        ("no rights", "does not allow this server to do that"),
    ],
)
def test_a_cluster_that_is_not_ready_for_runs(bench: Bench, problem: str, words: str) -> None:
    if problem == "no Kueue":
        bench.there.has_kueue = False
    else:
        bench.there.forbidden = ("POST", "/jobs")
    runs = bench.start()
    bench.submit(runs, "run-1")
    run = runs.join("run-1")
    assert run.state is RunState.FAILED
    assert run.reason and words in run.reason
    assert run.next_step and "administrator of the cluster" in run.next_step
    target = bench.cluster.target()
    assert target.is_reachable == (problem == "no rights")
    assert target.is_reachable or words in str(target.problem)


def test_no_data_goes_to_another_region(bench: Bench) -> None:
    """NFR-12. The organisation chose its regions while a run waited for the cluster."""
    bench.there.is_away = True
    runs = bench.start()
    bench.submit(runs, "run-1")
    wait_for(lambda: "does not answer" in str(runs.get("run-1").reason))
    bench.security.residency.regions = ("eu-central-1",)
    bench.there.is_away = False
    run = runs.join("run-1", LONG)
    assert run.state is RunState.FAILED and run.reason and "The cluster is in" in run.reason
    assert not bench.there.job("run-1")
    target = bench.cluster.target()
    assert not target.is_reachable and "The cluster is in" in str(target.problem)
    with pytest.raises(OutsideRegionError):
        bench.cluster.pack()
    for node in ("node-1", "node-2"):
        bench.there.set_region(node, "eu-central-1")
    assert bench.start()
    assert bench.cluster.target().is_reachable


def test_somebody_removes_the_job(bench: Bench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1", speed=STEADY)
    wait_for(lambda: count(run_dir, "checkpoint"))
    job = bench.there.job("run-1")
    assert job
    bench.there.remove("jobs", job["metadata"]["name"])
    run = runs.join("run-1", LONG)
    assert run.state is RunState.PAUSED
    assert run.reason and "Somebody removed the job" in run.reason


def test_the_pod_does_not_reach_the_app(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(places, "SILENT_SECONDS", 0.5)
    there = f"127.0.0.1:{free_port()}"
    bench.settings = bench.settings.model_copy(update={"engine": there})
    bench.port = free_port()
    runs = bench.start()
    bench.submit(runs, "run-1")
    wait_for(lambda: f"does not reach the app at {there}" in str(runs.get("run-1").reason))
    assert "network policy" in str(runs.get("run-1").next_step)
