"""TRN-10 on a real Kubernetes with Kueue. #141.

The GPUs may be pretended ones: Kubernetes and Kueue only count them. Then the worker here is a
small program that trains nothing. To make such a cluster on one computer with Docker, see
docs/decisions/E15.9.md. Then:

    NX_CLUSTER_TESTS=<kubeconfig> uv run pytest -p no:xdist -m slow \\
        engine/nx_engine/modules/compute/tests/test_real_cluster.py

With `NX_PACK_TESTS=1`, one test sends the real training software (0.4 GB) and really trains a tiny
model, on the processor. With `NX_CLUSTER_GPU=1` it does so on a real GPU of the cluster.

`NX_CLUSTER_HOST` is the address of this computer as the pods see it. The tests make two
namespaces and remove them. The app gets an account with the rights of `rights.yaml` and no more.
"""

from __future__ import annotations

import base64
import os
import shutil
import ssl
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from nx_engine.contracts.compute import Machine, RunPriority, RunState
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.training import CHECKPOINT_FILE, RunFolder, TargetKind, read_record
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.modules.compute.cluster import manifests, place
from nx_engine.modules.compute.cluster.kube import Kube
from nx_engine.modules.compute.cluster.line import Identity, Lines
from nx_engine.modules.compute.cluster.service import Cluster, RunNote
from nx_engine.modules.compute.cluster.settings import ClusterSettings
from nx_engine.modules.compute.cluster.view import View
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.runs.manager import Runs
from nx_engine.modules.compute.runs.places import LOG, Job

from .sample_run import prepare
from .sample_server import free_port
from .test_cluster_runs import CLAIMS, SALES, Bench, works
from .test_runs import wait_for
from .test_server_runs import count

CONFIG = os.environ.get("NX_CLUSTER_TESTS", "")
HOST = os.environ.get("NX_CLUSTER_HOST", "172.18.0.1")
"""The usual address of the computer in the network that `kind` makes."""
IMAGE = os.environ.get("NX_CLUSTER_IMAGE", "python:3.12-slim")
SERVER = "nx-test-server"

pytestmark = [
    pytest.mark.slow,
    pytest.mark.timeout(600),
    pytest.mark.skipif(not CONFIG, reason="not run: set NX_CLUSTER_TESTS to a kubeconfig"),
]

WORKER = f"""
import json, os, socket, sys, time
STEPS, SECONDS = int(sys.argv[1]), float(sys.argv[2])
seq = begins = 0
if os.path.exists("events.jsonl"):
    seq = len(open("events.jsonl").read().splitlines())
for folder, _, files in os.walk("checkpoints"):
    if "{CHECKPOINT_FILE}" in files:
        begins = max(begins, json.load(open(os.path.join(folder, "{CHECKPOINT_FILE}")))["step"])
events = open("events.jsonl", "a", buffering=1)
def say(kind, **values):
    global seq
    seq += 1
    events.write(json.dumps(dict(values, seq=seq, type=kind, elapsed_s=1)) + "\\n")
def save(step):
    folder = "checkpoints/stage-1/step-%06d" % step
    os.makedirs(folder, exist_ok=True)
    open(folder + "/weights.safetensors", "wb").write(os.urandom(100000))
    json.dump({{"step": step}}, open(folder + "/{CHECKPOINT_FILE}", "w"))
    say("checkpoint", step=step, path=folder)
say("start", resumed_from_step=begins or None, pod=socket.gethostname())
for step in range(begins + 1, STEPS + 1):
    time.sleep(SECONDS)
    say("step", step=step, time_left_s=(STEPS - step) * SECONDS)
    if step % 10 == 0:
        save(step)
    if os.path.exists("control.json"):
        command = json.load(open("control.json"))["command"]
        save(step)
        say("end", state={{"pause": "paused", "cancel": "cancelled"}}[command])
        sys.exit({{"pause": 10, "cancel": 11}}[command])
os.makedirs("adapter", exist_ok=True)
open("adapter/adapter_model.safetensors", "wb").write(os.urandom(100000))
say("end", state="succeeded")
"""


class Admin:
    """The administrator of the cluster."""

    def __init__(self, config: Path, folder: Path) -> None:
        found = yaml.safe_load(config.read_text())
        cluster, user = found["clusters"][0]["cluster"], found["users"][0]["user"]
        self.api = cluster["server"]
        self.ca = folder / "ca.crt"
        self.ca.write_bytes(base64.b64decode(cluster["certificate-authority-data"]))
        context = ssl.create_default_context(cafile=str(self.ca))
        for name in ("client-certificate-data", "client-key-data"):
            (folder / name).write_bytes(base64.b64decode(user[name]))
        context.load_cert_chain(folder / "client-certificate-data", folder / "client-key-data")
        self.http = httpx.Client(base_url=self.api, verify=context, trust_env=False, timeout=30)

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        kind = {"PATCH": "application/apply-patch+yaml"}.get(method, "application/json")
        answer = self.http.request(method, path, json=body, headers={"Content-Type": kind})
        if method == "DELETE" and answer.status_code == 404:
            return None
        answer.raise_for_status()
        return answer.json()

    def apply(self, path: str, thing: Any) -> None:
        name = thing["metadata"]["name"]
        self.ask("PATCH", f"{path}/{name}?fieldManager=nx-test&force=true", thing)

    def give_rights(self, runs: str, name: str) -> str:
        """The rights of the file, for a new account. Returns its token."""
        file = Path(manifests.__file__).with_name("rights.yaml").read_text(encoding="utf-8")
        words = {"SERVER_NAMESPACE": SERVER, "RUNS": runs, "NAME": name}
        for word, value in words.items():
            file = file.replace(word, value)
        file = file.replace("name: SERVER\n", f"name: {SERVER}\n")
        for thing in yaml.safe_load_all(file):
            kind = thing["kind"]
            group = thing["apiVersion"]
            namespace = f"/namespaces/{runs}" if "namespace" in thing["metadata"] else ""
            plural = "networkpolicies" if kind == "NetworkPolicy" else f"{kind.lower()}s"
            if kind == "NetworkPolicy":
                # The app of these tests is outside the cluster.
                thing["spec"]["egress"].append({"to": [{"ipBlock": {"cidr": f"{HOST}/32"}}]})
            self.apply(f"/apis/{group}{namespace}/{plural}", thing)
        account = f"/api/v1/namespaces/{SERVER}/serviceaccounts"
        self.apply(
            account,
            {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": SERVER}},
        )
        request = {"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest", "spec": {}}
        answer = self.ask("POST", f"{account}/{SERVER}/token", request)
        return str(answer["status"]["token"])


class RealBench(Bench):
    """The app here, and a real cluster."""

    def __init__(self, folder: Path, database: Database, admin: Admin) -> None:
        self.admin = admin
        self.runs_in = f"nx-test-runs-{int(time.time())}"
        for name in (SERVER, self.runs_in):
            admin.apply(
                "/api/v1/namespaces",
                {
                    "apiVersion": "v1",
                    "kind": "Namespace",
                    "metadata": {
                        "name": name,
                        # Kubernetes itself refuses a pod that asks for more than it should.
                        "labels": {"pod-security.kubernetes.io/enforce": "restricted"},
                    },
                },
            )
        self.prefix = f"nx-{self.runs_in}"
        token = folder / "account"
        token.write_text(admin.give_rights(self.runs_in, self.prefix))
        port = free_port()
        settings = ClusterSettings(
            namespace=self.runs_in,
            engine=f"{HOST}:{port}",
            port=port,
            image=IMAGE,
            installation=self.runs_in,
            cpu="50m",
            memory="256Mi",
            disk="1Gi",
            seconds_to_save=60,
            seconds_until_lost=10,
            api=admin.api,
            token_file=token,
            ca_file=admin.ca,
        )
        super().__init__(folder, database, settings)
        self.seconds: dict[str, float] = {}

    def _command(self, python: str, job: Job, folder: str) -> list[str]:
        seconds = self.seconds.get(job.run_id, 0.01)
        return ["/usr/local/bin/python3", "-c", WORKER, "40", str(seconds)]

    def pods(self) -> list[Any]:
        path = f"/api/v1/namespaces/{self.runs_in}/pods"
        return list(self.admin.ask("GET", path)["items"])

    def close(self) -> None:
        super().close()
        kueue = "/apis/kueue.x-k8s.io/v1beta2"
        self.admin.ask("DELETE", f"/api/v1/namespaces/{self.runs_in}")
        for kind in ("clusterqueues", "cohorts", "workloadpriorityclasses", "resourceflavors"):
            for thing in self.admin.ask("GET", f"{kueue}/{kind}")["items"]:
                if thing["metadata"]["name"].startswith(self.settings.prefix):
                    self.admin.ask("DELETE", f"{kueue}/{kind}/{thing['metadata']['name']}")
        rbac = "/apis/rbac.authorization.k8s.io/v1"
        for kind in ("clusterroles", "clusterrolebindings"):
            self.admin.ask("DELETE", f"{rbac}/{kind}/{self.prefix}-runs")
        # Its pods hold the GPUs that the next test needs, until they have ended.
        path = f"/api/v1/namespaces/{self.runs_in}"
        wait_for(lambda: self.admin.http.get(path).status_code == 404, 150)


@pytest.fixture
def bench(tmp_path: Path, workspace: Database) -> Iterator[RealBench]:
    bench = RealBench(tmp_path, workspace, Admin(Path(CONFIG), tmp_path))
    yield bench
    bench.close()


SLOW, STEADY = 5.0, 0.5
"""A run of 40 steps works for 200 seconds, or for 20 with a checkpoint every 5."""


def test_a_run_from_the_queue_to_its_end(bench: RealBench) -> None:
    runs = bench.start()
    run_dir = bench.submit(runs, "run-1")
    run = runs.join("run-1", 120)
    assert (run.state, run.reason) == (RunState.SUCCEEDED, None)
    assert RunFolder(run_dir).adapter.is_dir()
    wait_for(lambda: not bench.pods(), 90)
    secrets = bench.admin.ask("GET", f"/api/v1/namespaces/{bench.runs_in}/secrets")
    assert secrets["items"] == []


def test_shares_and_interruptions(bench: RealBench) -> None:
    """A unit uses what others leave free, and gives it back. What was interrupted goes on."""
    runs = bench.start()
    assert bench.overview().gpus == 4, "These tests need a cluster with 4 GPUs."
    bench.cluster.give(CLAIMS, 2)
    bench.cluster.give(SALES, 2)
    names = [f"claims-{number}" for number in range(1, 5)]
    bench.seconds = dict.fromkeys(names, STEADY)
    dirs = {}
    for name in names:
        dirs[name] = bench.submit(runs, name)
        time.sleep(1.1)  # Kubernetes counts in seconds.
    wait_for(lambda: works(runs, *names), 120)
    wait_for(lambda: all(count(folder, "checkpoint") for folder in dirs.values()), 60)
    bench.seconds |= {"sales-1": SLOW, "sales-2": SLOW, "sales-3": SLOW}
    for number in range(1, 4):
        bench.submit(runs, f"sales-{number}", SALES)
        time.sleep(1.1)
    wait_for(lambda: works(runs, "sales-1", "sales-2"), 120)
    interrupted = [name for name in names if runs.get(name).interruptions]
    assert interrupted == ["claims-3", "claims-4"]
    reason = runs.get("claims-3").reason or ""
    assert reason.startswith("It was interrupted, because Sales needed GPUs of its own share")
    waits = runs.get("sales-3").reason or ""
    assert "It is the next one of Sales. Sales uses 2 of its 2 GPUs" in waits
    # The quota holds as long as somebody waits.
    for _ in range(5):
        shares = {share.unit: share.in_use for share in bench.overview().shares}
        assert shares[SALES] == 2 and shares[CLAIMS] <= 2
        time.sleep(1)
    for name in names:
        assert runs.join(name, 200).state is RunState.SUCCEEDED
    for name in interrupted:
        starts = bench.events(dirs[name], "start")
        assert len(starts) == 2 and starts[1]["resumed_from_step"] >= 10
        assert starts[0]["pod"] != starts[1]["pod"]


def test_an_urgent_run(bench: RealBench) -> None:
    runs = bench.start()
    bench.cluster.give(CLAIMS, 4)
    names = ["a", "b", "c", "d"]
    bench.seconds = dict.fromkeys(names, SLOW) | {"d": STEADY}
    dirs = {}
    for name in names:
        dirs[name] = bench.submit(runs, name)
        time.sleep(1.1)
    wait_for(lambda: works(runs, *names), 120)
    bench.submit(runs, "later")
    time.sleep(1.1)
    bench.submit(runs, "urgent", priority=RunPriority.URGENT)
    assert runs.join("urgent", 120).state is RunState.SUCCEEDED
    assert runs.get("d").interruptions == 1
    ended = []
    for name in ("d", "later"):
        assert runs.join(name, 120).state is RunState.SUCCEEDED
        ended.append(runs.get(name).ended_at)
    # The interrupted one had its place before the run that came later.
    starts = bench.events(dirs["d"], "start")
    assert len(starts) == 2 and starts[1]["resumed_from_step"]
    for name in ("a", "b", "c"):
        assert runs.get(name).interruptions == 0
        runs.cancel(name)
        assert runs.join(name, 90).state is RunState.CANCELLED


def test_a_share_is_lowered_below_its_use(bench: RealBench) -> None:
    runs = bench.start()
    bench.cluster.give(CLAIMS, 4)
    names = ["a", "b", "c", "d"]
    bench.seconds = dict.fromkeys(names, STEADY)
    for name in names:
        bench.submit(runs, name)
    wait_for(lambda: works(runs, *names), 120)
    bench.cluster.give(CLAIMS, 1)
    bench.cluster.give(SALES, 3)
    for name in ("s1", "s2", "s3"):
        bench.submit(runs, name, SALES)
    for name in (*names, "s1", "s2", "s3"):
        run = runs.join(name, 120)
        assert (run.state, run.interruptions) == (RunState.SUCCEEDED, 0)
    wait_for(lambda: [share.now for share in bench.overview().shares] == [1, 3], 60)


def test_two_large_jobs_wait_for_each_other(bench: RealBench) -> None:
    """The training software uses one GPU, so these two jobs are made by hand. Each needs 2
    GPUs, and 3 are free. Nothing holds one GPU and waits for the second."""
    bench.start()
    bench.cluster.give(CLAIMS, 2)
    bench.cluster.give(SALES, 2)
    kube = Kube(bench.settings, lambda: bench.security)
    view = View(bench.settings, kube, fresh_seconds=0)
    jobs = f"/apis/batch/v1/namespaces/{bench.runs_in}/jobs"

    def make(run_id: str, unit: str, gpus: int) -> None:
        job = manifests.job(
            bench.settings,
            run_id=run_id,
            start="1",
            unit=unit,
            priority=RunPriority.NORMAL,
            interruptions=0,
            certificate="",
            gpus=gpus,
        )
        container = job["spec"]["template"]["spec"]["containers"][0]
        words = "import signal, time; signal.signal(15, lambda *_: exit(3)); time.sleep(3600)"
        container["command"] = ["python3", "-c", words]
        container["env"] = []
        kube.create(jobs, job)
        time.sleep(1.1)

    def at_work() -> set[str]:
        found = view.picture().runs.values()
        return {run.run_id for run in found if any(pod.is_usable for pod in run.pods)}

    make("small", CLAIMS, 1)
    wait_for(lambda: at_work() == {"small"}, 60)
    make("large-1", CLAIMS, 2)
    make("large-2", SALES, 2)
    # Sales has 2 GPUs of its own. Claims has only one left.
    wait_for(lambda: "large-2" in at_work(), 60)
    assert "large-1" not in at_work()
    kube.delete(f"{jobs}/{manifests.job_name('large-2')}")
    wait_for(lambda: at_work() == {"small", "large-1"}, 90)
    kube.close()


@pytest.mark.skipif(shutil.which("docker") is None, reason="not run: needs a node in Docker")
def test_a_server_of_the_cluster_dies(bench: RealBench) -> None:
    """The node is a container of `kind`. It stops as if somebody pulled its plug."""
    runs = bench.start()
    bench.seconds["run-1"] = 1.0
    run_dir = bench.submit(runs, "run-1")
    wait_for(lambda: list(RunFolder(run_dir).checkpoints.rglob(CHECKPOINT_FILE)), 120)
    (pod,) = bench.pods()
    node = pod["spec"]["nodeName"]
    subprocess.run(["docker", "pause", node], check=True, capture_output=True)
    try:
        wait_for(lambda: len(bench.events(run_dir, "start")) == 2, 240)
        run = runs.join("run-1", 120)
    finally:
        subprocess.run(["docker", "unpause", node], check=True, capture_output=True)
    assert (run.state, run.reason, run.interruptions) == (RunState.SUCCEEDED, None, 0)
    starts = bench.events(run_dir, "start")
    assert starts[1]["resumed_from_step"] >= 10
    numbers = [event["seq"] for event in bench.events(run_dir)]
    assert numbers == sorted(set(numbers))


def test_a_pod_that_cannot_reach_the_app(bench: RealBench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(place, "SILENT_SECONDS", 3)
    bench.settings = bench.settings.model_copy(update={"engine": f"{HOST}:{free_port()}"})
    runs = bench.start()
    bench.submit(runs, "run-1")
    wait_for(lambda: "does not reach the app" in str(runs.get("run-1").reason), 90)
    runs.cancel("run-1")
    assert runs.join("run-1", 60).state is RunState.CANCELLED


# --- with the real training software ---------------------------------------


class OnProcessors(Cluster):
    """The pretended GPUs cannot train, so the software for processors comes along."""

    def machine(self) -> Machine:
        return replace(super().machine(), gpus=())


def train_a_tiny_model(bench: RealBench, kind: type[Cluster], folder: Path) -> None:
    security = registry.get(Security)
    # With the real rules for connections, and not over 127.0.0.1, where they allow everything.
    places = bench.admin.ask("GET", "/api/v1/namespaces/default/endpoints/kubernetes")
    there = places["subsets"][0]
    api = f"https://{there['addresses'][0]['ip']}:{there['ports'][0]['port']}"
    more = {"api": api, "memory": "8Gi", "disk": "20Gi", "cpu": "1"}
    settings = bench.settings.model_copy(update=more)
    lists = PackLists(development_key=folder / "development.key")
    store = PackStore(
        folder / "packs", lambda: security.egress.client(EgressPurpose.PACK_DOWNLOAD), lists.keys
    )

    def notes(run_ids: Sequence[str]) -> Mapping[str, RunNote]:
        return {
            run_id: RunNote(name=name, unit=unit or "", priority=priority, seconds_left=None)
            for run_id, name, unit, priority in runs.in_queue(run_ids)
        }

    cluster = kind(
        settings,
        Kube(settings, lambda: security),
        Lines(settings.port, lambda: Identity.saved(security)),
        bench.database.session,
        bench.database.read_session,
        lambda: security,
        lists,
        store.downloads,
        notes,
    )
    runs: Runs = Runs(
        bench.database.session,
        bench.database.read_session,
        lambda target: place.OnCluster(cluster, security.egress.worker_environment),
        lambda: security,
    )
    bench.opened.append((runs, cluster))
    # The base model is made with the software of the pack, on this computer.
    model = folder / "Mini"
    make = Path(__file__).with_name("make_mini_model.py")
    subprocess.run([MODEL_PYTHON, "-I", str(make), str(model)], check=True, timeout=300)
    run_dir = folder / "Lauf 1"
    if kind is OnProcessors:
        spec = prepare(run_dir, kind=TargetKind.LOCAL_CPU)
    else:
        spec = prepare(run_dir, kind=TargetKind.SSH, target_id="cluster")
    cluster.load_software()
    pack = cluster.pack()
    runs.submit(
        run_id="run-1",
        name=spec.name,
        target_id="cluster",
        run_dir=run_dir,
        model_dir=model,
        pack=pack,
        unit=CLAIMS,
    )
    seen: list[str] = []
    until = time.monotonic() + 1500
    while not (run := runs.get("run-1")).state.is_final and time.monotonic() < until:
        words = run.step or run.reason or run.state.value
        if words.split(":")[0] not in {one.split(":")[0] for one in seen}:
            seen.append(words)
            print(f"{time.strftime('%X')} {words}")
        time.sleep(0.5)
    log = run_dir / LOG
    said = log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.exists() else ""
    assert run.state is RunState.SUCCEEDED, (run, said)
    events = runs.events("run-1")
    assert [event.data["type"] for event in events].count("step") == 4
    result = RunFolder(run_dir).resolve(str(events[-1].data["adapter"]))
    assert (result / "adapter_model.safetensors").stat().st_size > 0
    assert read_record(RunFolder(run_dir)) is not None


MODEL_PYTHON = os.environ.get("NX_MODEL_PYTHON", "python3")
"""One with `torch` and `transformers`, for example that of an installed training pack."""


@pytest.mark.skipif(os.environ.get("NX_PACK_TESTS") != "1", reason="set NX_PACK_TESTS=1")
@pytest.mark.timeout(1800)
def test_a_tiny_model_trains_in_the_cluster(bench: RealBench, tmp_path: Path) -> None:
    train_a_tiny_model(bench, OnProcessors, tmp_path)


@pytest.mark.needs_gpu
@pytest.mark.skipif(
    os.environ.get("NX_CLUSTER_GPU") != "1", reason="not run: needs a cluster with a real GPU"
)
@pytest.mark.timeout(1800)
def test_a_tiny_model_trains_on_a_gpu_of_the_cluster(bench: RealBench, tmp_path: Path) -> None:
    train_a_tiny_model(bench, Cluster, tmp_path)
