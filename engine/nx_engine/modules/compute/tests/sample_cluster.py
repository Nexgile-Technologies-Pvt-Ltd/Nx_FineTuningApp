"""A made-up cluster for tests: it answers like Kubernetes with Kueue, as far as this app asks.

Its GPUs are only numbers. Its pods are processes on this computer: the real first program of a
pod, with the environment that its job asks for. What it does with queues is what Kueue 0.21.2
did on a real small cluster (docs/decisions/E15.9.md). `test_real_cluster.py` runs the same
steps there.
"""

from __future__ import annotations

import contextlib
import copy
import itertools
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx

from .sample_server import send_all

Thing = dict[str, Any]

GPU = "nvidia.com/gpu"
QUEUES = "/apis/kueue.x-k8s.io/v1beta2"
QUEUE, PRIORITY = "kueue.x-k8s.io/queue-name", "kueue.x-k8s.io/priority-class"


class SampleCluster:
    """For all threads. It does something only when somebody asks, like a slow cluster."""

    def __init__(self, folder: Path, namespace: str = "runs", nodes: int = 2, gpus: int = 2):
        """`gpus` for each node."""
        self.folder = folder
        self.namespace = namespace
        self.things: dict[str, Thing] = {}
        """By their path."""
        self.pods: dict[str, SamplePod] = {}
        self.grace_seconds = 20.0
        self.is_away = False
        self.has_kueue = True
        self.forbidden: tuple[str, str] | None = None
        """A method and a part of a path that this account may not use."""
        self.asked: list[tuple[str, str]] = []
        self.tokens: set[str] = set()
        self._lock = threading.RLock()
        self._numbers = itertools.count(1)
        self._begin = datetime.now(UTC)
        for number in range(1, nodes + 1):
            self.add_node(f"node-{number}", gpus)

    # --- for the test ---

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def set_region(self, node: str, region: str) -> None:
        labels = self.things[f"/api/v1/nodes/{node}"]["metadata"]["labels"]
        labels["topology.kubernetes.io/region"] = region

    def add_node(self, name: str, gpus: int, product: str = "Sample-GPU", mib: int = 24576) -> None:
        labels = {
            "kubernetes.io/hostname": name,
            "nvidia.com/gpu.product": product,
            "nvidia.com/gpu.memory": str(mib),
        }
        self._keep(
            f"/api/v1/nodes/{name}",
            {
                "metadata": {"name": name, "labels": labels},
                "status": {
                    "conditions": [{"type": "Ready", "status": "True"}],
                    "allocatable": {"cpu": "64", GPU: str(gpus)},
                    "nodeInfo": {"architecture": "amd64"},
                },
            },
        )

    def kinds(self, kind: str) -> list[Thing]:
        with self._lock:
            return [t for path, t in sorted(self.things.items()) if path.split("/")[-2] == kind]

    def job(self, run_id: str) -> Thing | None:
        with self._lock:
            jobs = self.kinds("jobs")
            return next((j for j in jobs if j["metadata"]["labels"][RUN] == run_id), None)

    def pod(self, run_id: str) -> SamplePod | None:
        """The one that works for this run now."""
        with self._lock:
            found = [p for p in self.pods.values() if p.run_id == run_id and not p.is_over]
            return found[-1] if found else None

    def remove(self, kind: str, name: str) -> None:
        """As an administrator of the cluster does it."""
        with self._lock:
            (path,) = [path for path in self.things if path.endswith(f"/{kind}/{name}")]
            self._remove(path)
            self._go_on()

    def shrink(self) -> None:
        """To one node with one GPU."""
        self.fail_node("node-2")
        self.add_node("node-1", 1)

    def freeze_node(self, name: str) -> None:
        """It hangs: nothing there goes on, and no connection breaks. After a while Kubernetes
        gives the job a pod elsewhere."""
        with self._lock:
            self.things[f"/api/v1/nodes/{name}"]["status"]["conditions"][0]["status"] = "Unknown"
            for pod in self.pods.values():
                if pod.node == name:
                    pod.freeze()
            self._go_on()

    def fail_node(self, name: str) -> None:
        """Its programs are gone without a word."""
        with self._lock:
            del self.things[f"/api/v1/nodes/{name}"]
            for uid, pod in list(self.pods.items()):
                if pod.node == name:
                    pod.kill()
                    del self.pods[uid]
            self._go_on()

    def is_empty(self) -> bool:
        """No pod is left. Kubernetes tidies up also when nobody asks."""
        with self._lock:
            self._go_on()
            return not self.pods

    def in_use(self) -> int:
        with self._lock:
            return sum(_gpus(job) for job in self.kinds("jobs") if _has_gpus(job))

    def close(self) -> None:
        with self._lock:
            for pod in self.pods.values():
                pod.kill()

    # --- the API ---

    def _answer(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            path = request.url.path
            self.asked.append((request.method, path))
            self.tokens.add(request.headers["Authorization"])
            if self.is_away:
                raise httpx.ConnectTimeout("made up", request=request)
            if self.forbidden and request.method == self.forbidden[0] and self.forbidden[1] in path:
                return _refusal(403, "jobs is forbidden: User cannot do that")
            if path.startswith(QUEUES) and not self.has_kueue:
                return httpx.Response(404, text="404 page not found\n")
            body = json.loads(request.content) if request.content else {}
            answer = getattr(self, f"_{request.method.lower()}")(path, body, request)
            self._go_on()
            assert isinstance(answer, httpx.Response)
            return answer

    def _get(self, path: str, body: Thing, request: httpx.Request) -> httpx.Response:
        if path in self.things:
            return httpx.Response(200, json=self.things[path])
        kind = path.rsplit("/", 1)[1]
        if kind in PLURALS:
            self._go_on()
            wanted = _selector(request)
            found = self._pods() if kind == "pods" else self._below(path)
            fitting = [
                thing
                for thing in found
                if wanted.items() <= thing["metadata"].get("labels", {}).items()
            ]
            return httpx.Response(200, json={"kind": "List", "items": fitting})
        return _refusal(404, f'{path.split("/")[-2]} "{kind}" not found')

    def _below(self, path: str) -> list[Thing]:
        if path.endswith("/workloads"):
            return [_workload(job) for job in self.kinds("jobs")]
        return [thing for place, thing in self.things.items() if place.rsplit("/", 1)[0] == path]

    def _post(self, path: str, body: Thing, request: httpx.Request) -> httpx.Response:
        place = f"{path}/{body['metadata']['name']}"
        if place in self.things:
            return _refusal(409, "already exists")
        return httpx.Response(201, json=self._keep(place, body))

    def _patch(self, path: str, body: Thing, request: httpx.Request) -> httpx.Response:
        if "apply-patch" in request.headers["Content-Type"]:
            assert parse_qs(request.url.query.decode())["fieldManager"] == ["nx-finetuning"]
            return httpx.Response(200, json=self._keep(path, body))
        if path not in self.things:
            return _refusal(404, f'jobs.batch "{path.rsplit("/", 1)[1]}" not found')
        _merge(self.things[path], body)
        return httpx.Response(200, json=self.things[path])

    def _delete(self, path: str, body: Thing, request: httpx.Request) -> httpx.Response:
        if path not in self.things:
            return _refusal(404, f'jobs.batch "{path.rsplit("/", 1)[1]}" not found')
        self._remove(path)
        return httpx.Response(200, json={"kind": "Status", "status": "Success"})

    def _remove(self, path: str) -> None:
        thing = self.things.pop(path)
        uid = thing["metadata"]["uid"]
        for place, other in list(self.things.items()):
            if any(o["uid"] == uid for o in other["metadata"].get("ownerReferences", ())):
                del self.things[place]
        for pod in self.pods.values():
            if pod.job == uid:
                pod.leave(self.grace_seconds)

    def _keep(self, path: str, thing: Thing) -> Thing:
        thing = copy.deepcopy(thing)
        number = next(self._numbers)
        before = self.things.get(path, {}).get("metadata", {})
        # Kubernetes counts in seconds. Here each thing has a second of its own.
        moment = self._begin + timedelta(seconds=number)
        thing["metadata"]["uid"] = before.get("uid", f"00000000-0000-4000-8000-{number:012}")
        thing["metadata"]["creationTimestamp"] = before.get(
            "creationTimestamp", moment.isoformat(timespec="seconds").replace("+00:00", "Z")
        )
        thing.setdefault("status", {})
        self.things[path] = thing
        return thing

    # --- Kueue ---

    def _go_on(self) -> None:
        self._clean()
        for _ in range(100):
            if not self._one_decision():
                break
        self._start_pods()

    def _one_decision(self) -> bool:
        queues = {q["metadata"]["name"]: q for q in self.kinds("clusterqueues")}
        nominal = {name: _quota(queue) for name, queue in queues.items()}
        pool = sum(_quota(cohort) for cohort in self.kinds("cohorts"))
        used = dict.fromkeys(queues, 0)
        working: list[Thing] = []
        heads: dict[str, Thing] = {}
        jobs = [job for job in self.kinds("jobs") if job["metadata"]["labels"][QUEUE] in queues]
        for job in sorted(jobs, key=self._order):
            name = job["metadata"]["labels"][QUEUE]
            if _has_gpus(job):
                used[name] += _gpus(job)
                working.append(job)
            elif queues[name]["spec"]["stopPolicy"] == "None":
                heads.setdefault(name, job)
        free = pool + sum(nominal.values()) - sum(used.values())
        # Kueue looks first at the queues that have room in their own share.
        first = sorted(heads, key=lambda name: used[name] + _gpus(heads[name]) > nominal[name])
        for name in first:
            job = heads[name]
            if _gpus(job) <= free:
                _condition(job, "QuotaReserved", True, "QuotaReserved", "")
                return True
        for name, job in heads.items():
            fits = used[name] + _gpus(job) <= nominal[name]
            mine = self._order(job)[0]
            victims = [
                (other, "InClusterQueue")
                for other in working
                if other["metadata"]["labels"][QUEUE] == name and self._order(other)[0] > mine
            ]
            if fits:
                victims += [
                    (other, "InCohortReclamation")
                    for other in working
                    if used[theirs := other["metadata"]["labels"][QUEUE]] > nominal[theirs]
                ]
            if victims:
                victim, reason = max(victims, key=lambda found: self._order(found[0]))
                self._interrupt(victim, job, reason)
                return True
        return False

    def _order(self, job: Thing) -> tuple[int, str]:
        name = job["metadata"]["labels"][PRIORITY]
        classes = self.kinds("workloadpriorityclasses")
        value = next(c["value"] for c in classes if c["metadata"]["name"] == name)
        return -value, job["metadata"]["creationTimestamp"]

    def _interrupt(self, job: Thing, by: Thing, reason: str) -> None:
        uid = by["metadata"]["uid"]
        words = f"Preempted to accommodate a workload (UID: 1, JobUID: {uid}) due to {reason}"
        _condition(job, "QuotaReserved", False, "Pending", words)
        _condition(job, "Preempted", True, reason, words)
        job["status"]["evictions"] = job["status"].get("evictions", 0) + 1
        for pod in self.pods.values():
            if pod.job == job["metadata"]["uid"]:
                pod.leave(self.grace_seconds)

    # --- Kubernetes ---

    def _clean(self) -> None:
        for uid, pod in list(self.pods.items()):
            pod.look()
            if pod.is_leaving and pod.is_over:
                del self.pods[uid]

    def _start_pods(self) -> None:
        for job in self.kinds("jobs"):
            pods = [
                pod
                for pod in self.pods.values()
                if pod.job == job["metadata"]["uid"] and not pod.is_frozen
            ]
            if _has_gpus(job) and all(pod.is_over for pod in pods):
                self._start_pod(job)

    def _start_pod(self, job: Thing) -> None:
        for node in self.kinds("nodes"):
            name = node["metadata"]["name"]
            if node["status"]["conditions"][0]["status"] != "True":
                continue
            on_it = [pod for pod in self.pods.values() if pod.node == name]
            taken = sum(pod.gpus for pod in on_it if not pod.is_over)
            if int(node["status"]["allocatable"][GPU]) - taken >= _gpus(job):
                break
        else:
            return  # An interrupted pod still saves its checkpoint.
        number = next(self._numbers)
        uid = f"00000000-0000-4000-9000-{number:012}"
        spec = job["spec"]["template"]["spec"]["containers"][0]
        folder = self.folder / f"pod-{number}"
        folder.mkdir(parents=True)
        environment = {}
        for one in spec["env"]:
            given = one.get("valueFrom", {})
            if "secretKeyRef" in given:
                place = (
                    f"/api/v1/namespaces/{self.namespace}/secrets/{given['secretKeyRef']['name']}"
                )
                if place not in self.things:
                    folder.rmdir()
                    return  # Kubernetes waits for it as well.
                value = self.things[place]["stringData"][given["secretKeyRef"]["key"]]
            elif "fieldRef" in given:
                assert given["fieldRef"]["fieldPath"] == "metadata.uid"
                value = uid
            else:
                value = one["value"]
            environment[one["name"]] = str(folder) if value == "/work" else value
        created = self._begin + timedelta(seconds=number)
        self.pods[uid] = SamplePod(
            uid, job, name, _gpus(job), folder, spec["command"], environment, created
        )

    def _pods(self) -> list[Thing]:
        return [pod.thing() for pod in self.pods.values()]


class SamplePod:
    def __init__(
        self,
        uid: str,
        job: Thing,
        node: str,
        gpus: int,
        folder: Path,
        command: Sequence[str],
        environment: Mapping[str, str],
        created: datetime,
    ) -> None:
        self.uid, self.job, self.node = uid, job["metadata"]["uid"], node
        self.run_id = job["metadata"]["labels"][RUN]
        self.gpus, self.folder = gpus, folder
        self.labels = job["spec"]["template"]["metadata"]["labels"]
        self.created = created
        self.is_leaving = False
        self.is_over = self.is_frozen = False
        self.ended_by = "Error"
        self._ends_at = float("inf")
        self.log = folder / "agent.log"
        with self.log.open("wb") as log:
            self.process = subprocess.Popen(
                [sys.executable, *command[1:]],
                env={"PATH": os.environ.get("PATH", ""), **environment},
                cwd=folder,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )

    def look(self) -> None:
        if (not self.is_over and self.process.poll() is not None) or (
            not self.is_over and time.monotonic() > self._ends_at
        ):
            self.kill()

    def leave(self, seconds: float) -> None:
        """Kubernetes tells the first program of the pod, and waits for it."""
        if not self.is_leaving:
            self.is_leaving, self._ends_at = True, time.monotonic() + seconds
            with contextlib.suppress(ProcessLookupError):
                self.process.send_signal(signal.SIGTERM)

    def freeze(self) -> None:
        self.is_frozen = self.is_leaving = True
        for number in (self.process.pid, self.worker()):
            if number:
                send_all(number, "SIGSTOP")

    def worker(self) -> int | None:
        for session in self.folder.glob("runs/*/session.json"):
            with contextlib.suppress(OSError, ValueError, KeyError):
                return int(json.loads(session.read_text())["process"])
        return None

    def kill(self) -> None:
        """Everything in it ends together, as in a container."""
        self.is_over = True
        for number in (self.process.pid, self.worker()):
            if number:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    send_all(number)
        self.process.wait()

    def thing(self) -> Thing:
        state = {"terminated": {"reason": self.ended_by}} if self.is_over else {"running": {}}
        metadata = {
            "uid": self.uid,
            "name": f"pod-{self.uid[-3:]}",
            "labels": self.labels,
            "creationTimestamp": self.created.isoformat().replace("+00:00", "Z"),
        }
        if self.is_leaving:
            metadata["deletionTimestamp"] = metadata["creationTimestamp"]
        return {
            "metadata": metadata,
            "spec": {"nodeName": self.node},
            "status": {
                "phase": "Failed" if self.is_over else "Running",
                "containerStatuses": [{"state": state}],
                "conditions": [
                    {"type": "Ready", "status": "False" if self.is_frozen else "True"},
                    {"type": "ContainersReady", "status": "True"},
                ],
            },
        }


RUN = "nx-finetuning/run"
PLURALS = {
    "clusterqueues",
    "cohorts",
    "jobs",
    "localqueues",
    "nodes",
    "pods",
    "resourceflavors",
    "workloadpriorityclasses",
    "workloads",
}


def _refusal(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"kind": "Status", "code": status, "message": message})


def _selector(request: httpx.Request) -> dict[str, str]:
    given = parse_qs(request.url.query.decode()).get("labelSelector", [""])[0]
    return dict(part.split("=", 1) for part in given.split(",") if part)


def _merge(thing: Thing, difference: Thing) -> None:
    for name, value in difference.items():
        if isinstance(value, dict):
            _merge(thing.setdefault(name, {}), value)
        else:
            thing[name] = value


def _gpus(job: Thing) -> int:
    limits = job["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
    return int(limits[GPU])


def _quota(queue: Thing) -> int:
    for group in queue["spec"]["resourceGroups"]:
        if group["coveredResources"] == [GPU]:
            return int(group["flavors"][0]["resources"][0]["nominalQuota"])
    return 0


def _condition(job: Thing, kind: str, is_true: bool, reason: str, message: str) -> None:
    conditions = job["status"].setdefault("conditions", {})
    conditions[kind] = {
        "type": kind,
        "status": "True" if is_true else "False",
        "reason": reason,
        "message": message,
    }


def _has_gpus(job: Thing) -> bool:
    found = job["status"].get("conditions", {}).get("QuotaReserved", {})
    return bool(found.get("status") == "True")


def _workload(job: Thing) -> Thing:
    evictions = [{"reason": "Preempted", "count": job["status"].get("evictions", 0)}]
    return {
        "metadata": {"ownerReferences": [{"uid": job["metadata"]["uid"]}]},
        "status": {
            "conditions": list(job["status"].get("conditions", {}).values()),
            "schedulingStats": {"evictions": evictions},
        },
    }


@contextlib.contextmanager
def closing(cluster: SampleCluster, *more: Callable[[], None]) -> Iterator[SampleCluster]:
    try:
        yield cluster
    finally:
        for close in more:
            close()
        cluster.close()
