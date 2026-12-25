"""TRN-10: the parts of the shared cluster, each by itself. #141.

Everything here is made up: the cluster, its GPUs and the names of the units."""

from __future__ import annotations

import json
import socket
import ssl
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from cryptography import x509
from nx_engine.contracts.compute import (
    ClusterAddress,
    ClusterRightsError,
    ComputeError,
    PackKind,
    RunPriority,
    TargetUnreachableError,
)
from nx_engine.contracts.security import EgressPurpose
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute.cluster import manifests, reasons
from nx_engine.modules.compute.cluster import settings as cluster_settings
from nx_engine.modules.compute.cluster.kube import (
    ClusterUnreachableError,
    Kube,
    KubeClient,
    QueueMissingError,
    RefusedByClusterError,
    open_cluster,
)
from nx_engine.modules.compute.cluster.line import Identity, LineClosedError, Lines
from nx_engine.modules.compute.cluster.place import UNKNOWN_SECONDS, OnCluster
from nx_engine.modules.compute.cluster.queues import Names, Queues, Share, settle, unit_key
from nx_engine.modules.compute.cluster.settings import ClusterSettings, ClusterSettingsError
from nx_engine.modules.compute.cluster.view import Picture, Pod, RunView, View
from nx_engine.modules.compute.runs.places import Job, Waiting

from .sample_cluster import SampleCluster
from .test_runs import wait_for

SETTINGS = ClusterSettings(namespace="runs", engine="app.nx.svc:8443", image="sample/python:3.12")
NEEDS_LINUX = pytest.mark.skipif(
    sys.platform != "linux", reason="not run: the helper in a pod needs Linux"
)


# --- the settings ----------------------------------------------------------


def test_settings_from_the_installation() -> None:
    assert cluster_settings.read({}) is None
    given = {"namespace": "runs", "engine": "app.nx.svc:8443", "image": "x", "gpus": 8}
    environment = {"NX_CLUSTER": json.dumps(given), "NX_INSTALLATION": "Nexgile Team"}
    found = cluster_settings.read(environment)
    assert found is not None
    assert (found.gpus, found.port, found.prefix) == (8, 8443, "nx-nexgile-team")
    assert SETTINGS.prefix == "nx"


@pytest.mark.parametrize(
    ("given", "words"),
    [
        ("nonsense", "`cluster`"),
        ({"namespace": "runs", "engine": "no-port", "image": "x"}, "`engine`"),
        ({"namespace": "runs", "engine": "a:1", "image": "x", "memory": "lots"}, "`memory`"),
        ({"namespace": "runs", "engine": "a:1", "image": "x", "gpu": 3}, "`gpu`"),
    ],
)
def test_wrong_settings_name_the_field(given: Any, words: str) -> None:
    text = given if isinstance(given, str) else json.dumps(given)
    with pytest.raises(ClusterSettingsError) as error:
        cluster_settings.read({"NX_CLUSTER": text})
    assert words in error.value.detail


# --- the shares ------------------------------------------------------------


def shares(**units: int) -> dict[str, Share]:
    return {unit: Share(gpus=gpus) for unit, gpus in units.items()}


def test_new_shares_count_at_once_when_nobody_uses_the_gpus() -> None:
    assert settle({"a": 3, "b": 1}, {}, {}, 4) == shares(a=3, b=1)
    assert settle({"a": 1, "b": 3}, shares(a=3, b=1), {"b": 1}, 4) == shares(a=1, b=3)


def test_a_lowered_share_stays_as_large_as_its_use() -> None:
    now = shares(a=4, b=0)
    wanted = {"a": 1, "b": 3}
    assert settle(wanted, now, {"a": 4}, 4) == {
        "a": Share(gpus=4, is_held=True),
        "b": Share(gpus=0),
    }
    assert settle(wanted, now, {"a": 3}, 4) == {
        "a": Share(gpus=3, is_held=True),
        "b": Share(gpus=1),
    }
    assert settle(wanted, now, {"a": 1}, 4) == shares(a=1, b=3)


def test_what_a_unit_borrows_is_not_kept_for_it() -> None:
    # `a` has 1 GPU of its own and uses 3. Only its own one counts.
    assert settle({"a": 0, "b": 4}, shares(a=1, b=3), {"a": 3}, 4) == {
        "a": Share(gpus=1, is_held=True),
        "b": Share(gpus=3),
    }


def test_never_more_gpus_are_promised_than_there_are() -> None:
    numbers = range(5)
    for before in numbers:
        for after in numbers:
            for used in numbers:
                now = shares(a=before, b=4 - before)
                in_use = {"a": used, "b": 4 - used}
                found = settle({"a": after, "b": 4 - after}, now, in_use, 4)
                assert sum(share.gpus for share in found.values()) <= 4
                # Nothing at work loses the GPU that it had a right to.
                for unit in "ab":
                    assert found[unit].gpus >= min(now[unit].gpus, in_use[unit])


def test_a_unit_has_one_queue_however_it_is_written() -> None:
    names = Names(SETTINGS)
    assert names.queue("Claims & Care") == names.queue(" claims  & care")
    assert names.queue("Claims") != names.queue("Claims 2")
    assert names.queue("保険").startswith("nx-unit-")
    assert len(names.queue("x" * 500)) < 63
    assert unit_key("Straße") == unit_key("STRASSE")


def test_a_queue_as_kueue_wants_it() -> None:
    queues = Queues(SETTINGS)
    queue = queues.cluster_queue("Claims", Share(gpus=3, is_held=True))
    assert queues.share_of(queue) == Share(gpus=3, is_held=True)
    assert queue["spec"]["cohortName"] == "nx"
    assert queue["spec"]["preemption"]["reclaimWithinCohort"] == "Any"
    assert queues.share_of(queues.pool(2)) == Share(gpus=2)


# --- why a run waits, and when it starts -----------------------------------

BEGIN = datetime(2026, 1, 1, tzinfo=UTC)


def run(name: str, queue: str = "claims", minute: int = 0, **values: Any) -> RunView:
    settings: dict[str, Any] = {"priority": "normal"} | values
    return RunView(
        run_id=name,
        start="1",
        uid=f"uid-{name}",
        queue=queue,
        created_at=BEGIN + timedelta(minutes=minute),
        **settings,
    )


def picture(*runs: RunView, **units: int) -> Picture:
    return Picture(runs={one.run_id: one for one in runs}, shares=shares(**units))


PEOPLE = reasons.People(unit=str.title, run=lambda name, for_run: f"Run {name}")
STRANGERS = reasons.People(unit=str.title, run=lambda name, for_run: None)


def why(one: RunView, seen: Picture, people: reasons.People = PEOPLE, capacity: int = 4) -> str:
    return reasons.why(one, seen, people, capacity)[0]


def test_the_order_of_the_queue() -> None:
    runs = [
        run("late", minute=9),
        run("urgent", minute=8, priority="urgent"),
        run("low", minute=0, priority="low"),
        run("early", minute=1),
    ]
    assert [one.run_id for one in reasons.in_order(runs)] == ["urgent", "early", "late", "low"]


def test_the_words_for_a_run_that_waits() -> None:
    first, second, third = (run(name, minute=i) for i, name in enumerate("abc"))
    works = run("w", has_gpus=True)
    seen = picture(works, first, second, third, claims=1)
    assert why(first, seen) == (
        "It is the next one of Claims. Claims uses 1 of its 1 GPU, and the others are in use."
    )
    assert why(second, seen) == "“Run a” is before it in the queue of Claims."
    assert why(third, seen) == "2 runs, first “Run a”, are before it in the queue of Claims."
    assert why(second, seen, STRANGERS) == "One run is before it in the queue of Claims."
    assert why(third, seen, STRANGERS) == "2 runs are before it in the queue of Claims."
    assert "no GPU for runs" in why(first, picture(first, claims=1), capacity=0)
    held = replace(seen, shares={"claims": Share(gpus=1, is_held=True)})
    assert "was made smaller" in why(first, held)
    words, next_step = reasons.why(first, picture(works, first), PEOPLE, 4)
    assert "Claims has no GPUs of its own" in words
    assert next_step and "Compute, Cluster" in next_step


def test_the_words_after_an_interruption() -> None:
    other = run("u", "sales", has_gpus=True)
    one = run("a", interruptions=1, interrupted_by="uid-u")
    seen = picture(other, one, claims=1)
    assert why(one, seen).startswith(
        "It was interrupted, because the more urgent run “Run u” took its GPU. It goes on from "
        "its last checkpoint."
    )
    assert "because a more urgent run took its GPU" in why(one, seen, STRANGERS)
    back = replace(one, for_its_share=True)
    assert "because Sales needed GPUs of its own share again" in why(back, seen)
    gone = replace(back, interrupted_by="uid-of-a-run-that-has-ended")
    assert "because Another unit needed" in why(gone, seen)
    third = why(replace(one, interruptions=3), seen)
    assert "for the third time" in third
    assert "no other run of its unit can interrupt it" in third


@pytest.mark.parametrize(
    ("pod", "words"),
    [
        (None, "prepares its place"),
        ({"phase": "Pending", "waits_for": "ImagePullBackOff"}, "cannot load the image"),
        ({"phase": "Pending", "waits_for": "Unschedulable"}, "no GPU is free yet"),
        ({"phase": "Pending", "is_placed": True}, "prepares its place"),
        ({"phase": "Running", "is_leaving": True}, "moves it to another place"),
        ({"phase": "Running"}, "is ready and connects"),
    ],
)
def test_the_words_when_its_turn_has_come(pod: dict[str, Any] | None, words: str) -> None:
    pods = [Pod(uid="p", name="p", created_at="", **pod)] if pod else []
    one = run("a", has_gpus=True, pods=pods)
    assert words in why(one, picture(one, claims=1))


def test_a_run_that_kueue_does_not_take() -> None:
    one = run("a", is_wrong="ClusterQueue nx-claims doesn't exist")
    words, next_step = reasons.why(one, picture(one, claims=1), PEOPLE, 4)
    assert "doesn't exist" in words and next_step == "Ask the administrator of the cluster."


def test_when_runs_start() -> None:
    works = [run(f"w{i}", has_gpus=True) for i in range(2)]
    a, b = run("a", minute=1), run("b", minute=2)
    s = run("s", "sales", minute=3)
    seen = picture(*works, a, b, s, claims=1, sales=1)
    left = {"w0": 100.0, "w1": 40.0, "a": 500.0, "b": 10.0, "s": 5.0}
    found = reasons.starts(seen, left, 2)
    # Sales has room in its share, so its run comes before the next one of Claims.
    assert found == {"s": 40.0, "a": 45.0, "b": 100.0}


def test_nobody_knows_when_a_run_starts_behind_one_without_an_end() -> None:
    seen = picture(run("w", has_gpus=True), run("a", minute=1), claims=1)
    assert reasons.starts(seen, {"w": None, "a": 10.0}, 1) == {"a": None}
    assert reasons.starts(seen, {"w": 0.0, "a": None}, 1) == {"a": 0.0}


def test_two_large_runs_that_wait_for_each_other() -> None:
    """Each needs all GPUs. One gets them, then the other: nothing holds only a part."""
    a, b = run("a", gpus=4), run("b", "sales", minute=1, gpus=4)
    seen = picture(a, b, claims=2, sales=2)
    assert reasons.starts(seen, {"a": 60.0, "b": 60.0}, 4) == {"a": 0.0, "b": 60.0}


def test_protection_only_while_it_works() -> None:
    waits, works = run("a", interruptions=3), run("a", interruptions=3, has_gpus=True)
    assert reasons.wanted_class(waits, RunPriority.NORMAL) == "normal"
    assert reasons.wanted_class(works, RunPriority.NORMAL) == "protected"
    assert reasons.wanted_class(replace(works, interruptions=2), RunPriority.LOW) == "low"


# --- one run ---------------------------------------------------------------


class SampleCare:
    """The cluster as one run sees it, a moment ago."""

    address = "nx.example:8443"

    def __init__(self) -> None:
        self.pods: tuple[Pod, ...] = ()
        self.connected = {"pod-1"}
        self.away: list[str] = []

    def make(self, job: Job, start: str) -> None:
        self.start = start

    def look(self, run_id: str) -> RunView:
        return replace(run(run_id, "claims"), start=self.start, has_gpus=True, pods=self.pods)

    def why(self, run: RunView) -> Waiting:
        return Waiting("It waits.")

    def connected_pods(self, run_id: str) -> set[str]:
        return self.connected

    def send_away(self, run_id: str, pod: str) -> None:
        self.away.append(pod)


def test_a_pod_that_the_app_has_not_seen_yet(tmp_path: Path) -> None:
    """The app looks every few seconds, and a pod can connect before that."""
    care, now = SampleCare(), [0.0]
    job = Job(
        run_id="run-1",
        run_dir=tmp_path,
        model_dir=tmp_path,
        pack_kind=PackKind.TRAINER,
        pack_version="1.0.0",
    )
    worker = OnCluster(cast(Any, care), dict, clock=lambda: now[0]).start(job)
    assert worker.is_running()
    now[0] = UNKNOWN_SECONDS
    assert worker.is_running() and care.away == []

    # One that Kubernetes has given up, and nobody looks after it.
    now[0] = 2 * UNKNOWN_SECONDS
    assert worker.is_running() and care.away == ["pod-1"]

    # And one that was replaced.
    care.away.clear()
    care.connected = {"pod-2"}
    care.pods = tuple(
        Pod(uid=uid, name=uid, created_at="", phase="Running") for uid in ("pod-3", "pod-2")
    )
    assert worker.is_running() and care.away == ["pod-2"]


# --- the API of Kubernetes -------------------------------------------------


def kube(answer: httpx.Response | Exception, token: Path) -> Kube:
    def handle(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    settings = SETTINGS.model_copy(update={"token_file": token})
    return Kube(settings, lambda: SECURITY, transport=httpx.MockTransport(handle))


SECURITY = FakeSecurity()


@pytest.fixture
def token(tmp_path: Path) -> Path:
    file = tmp_path / "token"
    file.write_text("sample-account\n")
    return file


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.ConnectError("made up"), ClusterUnreachableError),
        (httpx.Response(503), ClusterUnreachableError),
        (httpx.Response(429), ClusterUnreachableError),
        (httpx.Response(401, json={"message": "Unauthorized"}), ClusterRightsError),
        (httpx.Response(403, json={"message": "forbidden"}), ClusterRightsError),
        (httpx.Response(404, text="404 page not found\n"), QueueMissingError),
        (httpx.Response(422, json={"message": "spec.x: Invalid"}), RefusedByClusterError),
    ],
)
def test_what_the_cluster_can_answer(
    answer: Any, expected: type[ComputeError], token: Path
) -> None:
    with pytest.raises(expected) as error:
        kube(answer, token).list("/apis/kueue.x-k8s.io/v1beta2/clusterqueues")
    assert error.value.next_step
    # Only these are tried again by themselves.
    assert isinstance(error.value, TargetUnreachableError) == (expected is ClusterUnreachableError)


def test_a_server_without_an_account_for_the_cluster(tmp_path: Path) -> None:
    with pytest.raises(ClusterRightsError, match="no account"):
        kube(httpx.Response(200, json={}), tmp_path / "missing").get("/api/v1/nodes/x")


def test_the_connection_is_allowed_and_counted(token: Path) -> None:
    client = kube(httpx.Response(200, json={"items": []}), token)
    assert client.list("/api/v1/nodes") == []
    client.close()
    last = SECURITY.egress.connections[-1]
    assert last.purpose is EgressPurpose.TRAINING_SERVER
    assert last.bytes_received > 0


def test_only_the_thread_that_may_connect_does_so(
    token: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`security.egress` allows a connection to one thread, and this app has many."""
    where = []

    @contextmanager
    def connection(url: str, purpose: EgressPurpose) -> Iterator[Any]:
        where.append(threading.get_ident())
        yield SimpleNamespace(count=lambda **_: None)
        where.append(threading.get_ident())

    def handle(request: httpx.Request) -> httpx.Response:
        where.append(threading.get_ident())
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr(SECURITY.egress, "connection", connection)
    settings = SETTINGS.model_copy(update={"token_file": token})
    client = Kube(settings, lambda: SECURITY, transport=httpx.MockTransport(handle))
    threads = [threading.Thread(target=client.list, args=("/api/v1/nodes",)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    client.close()
    client.close()  # A second time does nothing.
    assert len(where) == 5 and len(set(where)) == 1
    with pytest.raises(ClusterUnreachableError, match="closing"):
        client.list("/api/v1/nodes")


def test_servers_and_their_gpus(tmp_path: Path, token: Path) -> None:
    there = SampleCluster(tmp_path / "cluster", nodes=2, gpus=4)
    settings = SETTINGS.model_copy(update={"token_file": token})

    def look(**changes: Any) -> Any:
        used = settings.model_copy(update=changes)
        return View(used, Kube(used, lambda: SECURITY, transport=there.transport)).servers()

    found = look()
    assert (found.gpus, found.gpu.name, found.note) == (8, "Sample-GPU", None)
    there.add_node("small", 2, product="Small-GPU", mib=8192)
    there.add_node("no-gpu", 0)
    found = look()
    assert (found.gpus, found.gpu.name) == (10, "Small-GPU")
    assert "2 kinds of GPUs: Sample-GPU, Small-GPU" in found.note
    chosen = look(node_selector={"nvidia.com/gpu.product": "Sample-GPU"})
    assert (chosen.gpus, chosen.note) == (8, None)
    # A server that is down, or closed for new pods, does not count.
    there.things["/api/v1/nodes/node-1"]["status"]["conditions"][0]["status"] = "Unknown"
    assert look().gpus == 6
    there.things["/api/v1/nodes/small"]["spec"] = {"unschedulable": True}
    assert look().gpus == 4
    there.forbidden = ("GET", "/nodes")
    with pytest.raises(ClusterRightsError):
        look()
    given = look(gpus=3, gpu_memory_gib=24, gpu_name="Given")
    assert (given.gpus, given.gpu.name) == (3, "Given")


def test_the_region_of_the_servers(tmp_path: Path, token: Path) -> None:
    there = SampleCluster(tmp_path / "cluster", nodes=2)
    settings = SETTINGS.model_copy(update={"token_file": token})

    def regions(**changes: Any) -> Any:
        used = settings.model_copy(update=changes)
        return View(used, Kube(used, lambda: SECURITY, transport=there.transport)).servers().regions

    assert regions() == {None}
    there.set_region("node-1", "eu-central-1")
    assert regions() == {"eu-central-1", None}  # A run can get either of them.
    there.set_region("node-2", "eu-central-1")
    assert regions() == {"eu-central-1"}
    assert regions(region="eu-west-1") == {"eu-west-1"}
    assert regions(node_selector={"none": "has it"}) == {None}


# --- the job ---------------------------------------------------------------


def test_the_pod_of_a_run_has_no_rights(tmp_path: Path) -> None:
    job = manifests.job(
        SETTINGS,
        run_id="Run_1",
        start="s",
        unit="Claims",
        priority=RunPriority.URGENT,
        interruptions=2,
        certificate="cert",
    )
    pod = job["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert job["metadata"]["name"] == "nx-run-run-1"
    assert job["spec"]["suspend"] is True
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert "hostNetwork" not in pod and "hostPath" not in json.dumps(pod)
    # The token is never in the job, which more people can read than secrets.
    assert "sample-token" not in json.dumps(job)
    secret = manifests.secret("Run_1", "sample-token", {"metadata": {"name": "n", "uid": "u"}})
    assert secret["stringData"] == {"token": "sample-token"}
    # Kubernetes would replace this in a command.
    assert "$(" not in container["command"][-1]
    assert not any(ord(sign) > 127 for sign in container["command"][-1])


# --- the line between a pod and the app ------------------------------------


@pytest.fixture
def lines() -> Iterator[Lines]:
    made = Lines(0, Identity.new, host="127.0.0.1")
    made.open()
    yield made
    made.close()


def call(lines: Lines, who: dict[str, str], certificate: str | None = None) -> ssl.SSLSocket:
    context = ssl.create_default_context(cadata=certificate or lines.certificate)
    context.verify_flags |= ssl.VERIFY_X509_STRICT
    line = socket.create_connection(("127.0.0.1", lines.port), timeout=5)
    safe = context.wrap_socket(line, server_hostname="nx-engine")
    safe.sendall(json.dumps(who).encode() + b"\n")
    return safe


def test_only_a_pod_with_the_token_of_its_run_gets_in(lines: Lines) -> None:
    good = {"run": "run-1", "pod": "p1", "token": lines.token("run-1")}
    with call(lines, good):
        wait_for(lambda: lines.pods("run-1") == {"p1"})
    for wrong in (good | {"token": "x"}, good | {"run": "run-2"}, {"run": "run-1"}):
        with call(lines, wrong) as line:
            assert line.recv(100) == b""
    assert lines.pods("run-2") == set()


def test_a_pod_talks_only_to_this_app(lines: Lines) -> None:
    other = Identity.new()
    with pytest.raises(ssl.SSLCertVerificationError):
        call(lines, {}, other.certificate)
    found = x509.load_pem_x509_certificate(other.certificate.encode())
    assert found.not_valid_after_utc.year - datetime.now(UTC).year >= 19


def test_a_pod_that_is_not_needed_hears_so(lines: Lines) -> None:
    who = {"run": "run-1", "pod": "p1", "token": lines.token("run-1")}
    with call(lines, who) as line:
        wait_for(lambda: lines.pods("run-1"))
        lines.send_away("run-1", "p1")
        assert json.loads(line.recv(100)) == {"do": "end"}
    # It was between two connections.
    lines.send_away("run-1", "p2")
    with call(lines, who | {"pod": "p2"}) as line:
        assert json.loads(line.recv(100)) == {"do": "end"}
    assert lines.pods("run-1") == set()
    with pytest.raises(LineClosedError):
        lines.link("run-1", "p2", "~")


def test_the_same_certificate_after_a_restart() -> None:
    security = FakeSecurity()
    first = Identity.saved(security)
    assert Identity.saved(security) == first
    assert first.token("run-1") != first.token("run-2")
    assert Identity.saved(FakeSecurity()) != first


@NEEDS_LINUX
def test_the_first_program_of_a_pod(lines: Lines, tmp_path: Path) -> None:
    environment = {
        "NX_ENGINE": f"127.0.0.1:{lines.port}",
        "NX_CERTIFICATE": lines.certificate,
        "NX_RUN": "run-1",
        "NX_FOLDER": str(tmp_path),
        "NX_POD": "p1",
        "NX_TOKEN": lines.token("run-1"),
        "HOME": str(tmp_path),
    }
    process = subprocess.Popen(
        [sys.executable, "-I", "-u", "-c", manifests.AGENT.read_text(encoding="utf-8")],
        env=environment,
    )
    try:
        wait_for(lambda: lines.pods("run-1"))
        with lines.link("run-1", "p1", "~") as link:
            link.write("runs/run-1/session.json", b"{}")
            assert (tmp_path / "runs/run-1/session.json").read_bytes() == b"{}"
        wait_for(lambda: lines.pods("run-1"))  # It comes back by itself.
        # Kubernetes wants it to end: the worker is asked to stop at a checkpoint.
        process.terminate()
        control = tmp_path / "runs/run-1/control.json"
        wait_for(control.is_file)
        assert json.loads(control.read_text()) == {"command": "pause"}
        assert (tmp_path / "leaving").is_file()
        assert process.poll() is None
        lines.send_away("run-1", "p1")
        assert process.wait(20) == 3
    finally:
        process.kill()


# --- a cluster of the customer, to which models are sent ---------------------


def customer(handle: Any, **more: Any) -> KubeClient:
    address = ClusterAddress(
        api="https://10.0.0.9:6443", token="sample-token", note="Their cluster"
    )
    return open_cluster(address, lambda: SECURITY, transport=httpx.MockTransport(handle), **more)


def test_a_program_in_a_pod_answers_through_the_cluster() -> None:
    asked: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path.endswith("/busy"):
            return httpx.Response(409, content=b"busy")
        return httpx.Response(200, content=request.content[::-1])

    client = customer(handle)
    pod = "/api/v1/namespaces/models/pods/loader:8080/proxy"
    assert client.send("PUT", f"{pod}/a", b"abc", headers={"X-Key": "k"}) == (200, b"cba")
    assert client.send("GET", f"{pod}/busy") == (409, b"busy")
    client.close()
    assert asked[0].headers["authorization"] == "Bearer sample-token"
    assert asked[0].headers["x-key"] == "k"
    last = SECURITY.egress.connections[-1]
    assert (last.purpose, last.host) == (EgressPurpose.EXPORT, "10.0.0.9")
    assert any(rule.note == "Their cluster" for rule in SECURITY.egress.rules())
    assert "sample-token" not in repr(ClusterAddress(api="https://a", token="sample-token"))


def test_many_answers_arrive_piece_by_piece_at_the_same_time() -> None:
    together = threading.Barrier(3, timeout=10)

    def handle(request: httpx.Request) -> httpx.Response:
        def parts() -> Iterator[bytes]:
            yield b"one "
            together.wait()
            yield b"two"

        return httpx.Response(200, headers={"X-Kind": "k"}, content=parts())

    client = customer(handle, for_questions=True)
    found: list[Any] = []

    def ask() -> None:
        with client.stream("POST", "/api/v1/x", b"{}", headers={}, seconds=10) as reply:
            found.append((reply.status, reply.headers["x-kind"], list(reply.pieces())))

    threads = [threading.Thread(target=ask) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    client.close()
    assert found == [(200, "k", [b"one ", b"two"])] * 3
    last = SECURITY.egress.connections[-1]
    assert (last.purpose, last.bytes_received) == (EgressPurpose.MODEL_CALL, 7)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.ConnectError("made up"), ClusterUnreachableError),
        (httpx.Response(403, json={"message": "forbidden: pods/proxy"}), ClusterRightsError),
    ],
)
def test_what_the_cluster_itself_refuses(
    answer: httpx.Response | Exception, expected: type[ComputeError]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = customer(handle)
    with pytest.raises(expected):
        client.send("GET", "/api/v1/x")
    with (
        pytest.raises(expected),
        client.stream("GET", "/api/v1/x", b"", headers={}, seconds=5) as reply,
    ):
        list(reply.pieces())
    client.close()


def test_a_certificate_that_is_none() -> None:
    address = ClusterAddress(api="https://10.0.0.9:6443", token="t", certificate="not one")
    client = open_cluster(address, lambda: SECURITY)
    with pytest.raises(ClusterRightsError, match="certificate"):
        client.get("/api/v1/namespaces/models")
    client.close()
