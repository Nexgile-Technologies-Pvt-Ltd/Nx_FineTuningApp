"""What the cluster says about our runs, their queues and its GPUs.

Every open run asks every second. So one picture is read for all of them, at most every few
seconds. The app asks again and again instead of keeping a watch open: a watch needs a second
way for the time when it breaks, and a few small lists every 3 seconds are no load.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from nx_engine.contracts.compute import ClusterRightsError, Gpu, GpuVendor
from nx_engine.modules.compute.cluster import manifests
from nx_engine.modules.compute.cluster.kube import KUEUE, Kube, Thing
from nx_engine.modules.compute.cluster.queues import (
    OWNER_LABEL,
    PRIORITY_LABEL,
    QUEUE_LABEL,
    Queues,
    Share,
)
from nx_engine.modules.compute.cluster.settings import ClusterSettings
from nx_engine.modules.compute.detect import judge_nvidia

FRESH_SECONDS = 3.0
"""How old a picture may be (proposed)."""
SERVERS_SECONDS = 60.0
"""The servers of a cluster and their GPUs change seldom (proposed)."""

DRIVER_BYTES = 600 * 1024**2
"""What the driver of NVIDIA keeps of each GPU, so that no run counts with it (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Pod:
    uid: str
    name: str
    created_at: str
    phase: str
    is_leaving: bool = False
    """Kubernetes wants it to end."""
    is_silent: bool = False
    """Its server does not answer any more, so Kubernetes does not know how it is."""
    is_placed: bool = False
    """It has a server."""
    waits_for: str | None = None
    """The word of Kubernetes for why it does not start, such as `ImagePullBackOff`."""
    ended_by: str | None = None
    """The word of Kubernetes for its end, such as `OOMKilled`."""

    @property
    def is_over(self) -> bool:
        return self.phase in ("Succeeded", "Failed")

    @property
    def is_usable(self) -> bool:
        return self.phase == "Running" and not self.is_leaving and not self.is_silent


@dataclass(frozen=True, slots=True, kw_only=True)
class RunView:
    """One run in the cluster."""

    run_id: str
    start: str
    """Which start of the run this job belongs to."""
    uid: str
    queue: str
    priority: str
    """The class that it has now, without the prefix."""
    created_at: datetime
    gpus: int = 1
    has_gpus: bool = False
    """Kueue has let it in."""
    is_wrong: str | None = None
    """What Kueue says when this run can never start as it is."""
    interruptions: int = 0
    interrupted_by: str | None = None
    """The `uid` of the job that took its GPU last."""
    for_its_share: bool = False
    """Another unit took back what belongs to it. Otherwise it was a more urgent run."""
    pods: Sequence[Pod] = ()
    """The newest first."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Picture:
    runs: Mapping[str, RunView] = field(default_factory=dict)
    shares: Mapping[str, Share] = field(default_factory=dict)
    """By the name of the queue."""
    pool: int = 0
    taken_at: float = 0.0

    def in_use(self) -> dict[str, int]:
        """GPUs by queue."""
        used: dict[str, int] = {}
        for run in self.runs.values():
            if run.has_gpus:
                used[run.queue] = used.get(run.queue, 0) + run.gpus
        return used

    def by_uid(self, uid: str | None) -> RunView | None:
        return next((run for run in self.runs.values() if run.uid == uid), None) if uid else None


REGION_LABEL = "topology.kubernetes.io/region"
"""https://kubernetes.io/docs/reference/labels-annotations-taints/#topologykubernetesioregion"""


@dataclass(frozen=True, slots=True, kw_only=True)
class Servers:
    """The GPUs that runs can use."""

    gpus: int
    gpu: Gpu | None
    architecture: str = "amd64"
    note: str | None = None
    regions: frozenset[str | None] = frozenset({None})
    """None stands for a server that does not say where it is."""


class View:
    """For all threads."""

    def __init__(
        self,
        settings: ClusterSettings,
        kube: Kube,
        *,
        clock: Callable[[], float] = time.monotonic,
        fresh_seconds: float = FRESH_SECONDS,
    ) -> None:
        self._settings = settings
        self._kube = kube
        self._queues = Queues(settings)
        self._clock = clock
        self._fresh = fresh_seconds
        self._lock = threading.Lock()
        self._picture: Picture | None = None
        self._servers: tuple[float, Servers] | None = None
        self._labels = {OWNER_LABEL: settings.prefix}

    def picture(self, *, newer_than: float = float("-inf")) -> Picture:
        """Raises ComputeError when the cluster does not answer. `newer_than` is the time of the
        last change that the picture has to show."""
        with self._lock:
            now = self._clock()
            oldest = max(now - self._fresh, newer_than)
            if self._picture is None or self._picture.taken_at < oldest:
                self._picture = self._read(now)
            return self._picture

    def now(self) -> float:
        return self._clock()

    def _read(self, now: float) -> Picture:
        namespace = self._settings.namespace
        jobs = self._kube.list(f"/apis/batch/v1/namespaces/{namespace}/jobs", self._labels)
        pods = self._kube.list(f"/api/v1/namespaces/{namespace}/pods", self._labels)
        loads = self._kube.list(f"{KUEUE}/namespaces/{namespace}/workloads")
        queues = self._kube.list(f"{KUEUE}/clusterqueues", self._labels)
        cohort = self._kube.get(f"{KUEUE}/cohorts/{self._settings.prefix}")
        by_job = {
            owner["uid"]: load
            for load in loads
            for owner in load["metadata"].get("ownerReferences") or ()
        }
        by_run: dict[str, list[Pod]] = {}
        for pod in pods:
            run_id = pod["metadata"]["labels"].get(manifests.RUN_LABEL, "")
            by_run.setdefault(run_id, []).append(_pod(pod))
        runs = (
            self._run(job, by_job.get(job["metadata"]["uid"]), by_run)
            for job in jobs
            if not job["metadata"].get("deletionTimestamp")
        )
        return Picture(
            runs={run.run_id: run for run in runs},
            shares={q["metadata"]["name"]: self._queues.share_of(q) for q in queues},
            pool=self._queues.share_of(cohort).gpus if cohort else 0,
            taken_at=now,
        )

    def _run(self, job: Thing, load: Thing | None, pods: Mapping[str, Sequence[Pod]]) -> RunView:
        labels, notes = job["metadata"]["labels"], job["metadata"].get("annotations") or {}
        run_id = labels[manifests.RUN_LABEL]
        status = (load or {}).get("status") or {}
        conditions = {one["type"]: one for one in status.get("conditions") or ()}
        reserved = conditions.get("QuotaReserved", {})
        preempted = conditions.get("Preempted", {})
        evictions = (status.get("schedulingStats") or {}).get("evictions") or ()
        limits = job["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
        return RunView(
            run_id=run_id,
            start=notes.get(manifests.START_NOTE, ""),
            uid=job["metadata"]["uid"],
            queue=labels.get(QUEUE_LABEL, ""),
            priority=labels.get(PRIORITY_LABEL, "").removeprefix(f"{self._settings.prefix}-"),
            created_at=datetime.fromisoformat(job["metadata"]["creationTimestamp"]),
            gpus=int(limits.get(self._settings.gpu_resource, 1)),
            has_gpus=reserved.get("status") == "True",
            is_wrong=_wrong(reserved),
            interruptions=int(notes.get(manifests.EARLIER_NOTE, 0))
            + sum(one["count"] for one in evictions if one["reason"] == "Preempted"),
            interrupted_by=_after(preempted.get("message", ""), "JobUID: "),
            for_its_share=preempted.get("reason") == "InCohortReclamation",
            pods=sorted(pods.get(run_id, ()), key=lambda pod: pod.created_at, reverse=True),
        )

    # --- the servers ---

    def servers(self) -> Servers:
        """Raises ComputeError when the cluster does not answer."""
        with self._lock:
            now = self._clock()
            if self._servers is None or now - self._servers[0] > SERVERS_SECONDS:
                self._servers = (now, self._read_servers())
            return self._servers[1]

    def _read_servers(self) -> Servers:
        settings = self._settings
        try:
            nodes = self._kube.list("/api/v1/nodes", settings.node_selector)
        except ClusterRightsError:
            if settings.gpus is None or settings.gpu_memory_gib is None:
                raise
            nodes = []
        with_gpus = [(node, _count(node, settings.gpu_resource)) for node in nodes]
        with_gpus = [(node, count) for node, count in with_gpus if count and _takes_pods(node)]
        cards = [card for node, _ in with_gpus if (card := self._card(node))]
        # A run can get any of them, so the estimate counts with the smallest one.
        gpu = min(cards, key=lambda card: card.memory_total_bytes or 0, default=self._card(None))
        kinds = {card.name for card in cards}
        first = with_gpus[0][0]["status"]["nodeInfo"]["architecture"] if with_gpus else "amd64"
        note = (
            f"The cluster has {len(kinds)} kinds of GPUs: {', '.join(sorted(kinds))}. The app "
            "counts with the smallest one."
        )
        return Servers(
            gpus=settings.gpus if settings.gpus is not None else sum(n for _, n in with_gpus),
            gpu=gpu,
            architecture=first,
            note=note if len(kinds) > 1 else None,
            regions=self._regions([node for node, _ in with_gpus]),
        )

    def _regions(self, nodes: Sequence[Thing]) -> frozenset[str | None]:
        if self._settings.region:
            return frozenset({self._settings.region})
        labels = [node["metadata"].get("labels") or {} for node in nodes]
        return frozenset(one.get(REGION_LABEL) for one in labels) or frozenset({None})

    def _card(self, node: Thing | None) -> Gpu | None:
        """From the settings, or from the labels of NVIDIA's GPU Feature Discovery
        (https://github.com/NVIDIA/k8s-device-plugin/tree/main/docs/gpu-feature-discovery)."""
        labels = node["metadata"].get("labels") or {} if node else {}
        name = self._settings.gpu_name or labels.get("nvidia.com/gpu.product")
        megabytes = labels.get("nvidia.com/gpu.memory", "")
        memory = int(megabytes) * 1024**2 if megabytes.isdigit() else None
        if self._settings.gpu_memory_gib is not None:
            memory = round(self._settings.gpu_memory_gib * 1024**3)
        if node is None and memory is None:
            return None
        capability = [labels.get(f"nvidia.com/gpu.compute.{part}") for part in ("major", "minor")]
        return judge_nvidia(
            Gpu(
                id="cluster",
                vendor=GpuVendor.NVIDIA,
                name=name or "GPU of the cluster",
                memory_total_bytes=memory,
                memory_free_bytes=max(0, memory - DRIVER_BYTES) if memory else None,
                compute_capability=".".join(filter(None, capability)) or None,
            )
        )


def _count(node: Thing, resource: str) -> int:
    value = (node["status"].get("allocatable") or {}).get(resource, "0")
    return int(value) if str(value).isdigit() else 0


def _takes_pods(node: Thing) -> bool:
    """Not when it is down, or when an administrator has closed it for new pods."""
    states = {one["type"]: one["status"] for one in node["status"].get("conditions") or ()}
    return states.get("Ready") == "True" and not node.get("spec", {}).get("unschedulable")


def _wrong(reserved: Thing) -> str | None:
    """These words of Kueue mean that waiting does not help."""
    if reserved.get("status") == "False" and reserved.get("reason") in (
        "Misconfigured",
        "NoMatchingFlavor",
        "ExceedsMaxQuota",
    ):
        return str(reserved.get("message", ""))
    return None


def _after(text: str, word: str) -> str | None:
    """The value behind a word in a message, up to the next sign that is no part of an ID."""
    _, found, rest = text.partition(word)
    return rest.partition(")")[0].partition(";")[0].strip() if found else None


def _pod(pod: Thing) -> Pod:
    status = pod.get("status") or {}
    waits = ended = None
    for one in status.get("containerStatuses") or ():
        state = one.get("state") or {}
        waits = (state.get("waiting") or {}).get("reason") or waits
        ended = (state.get("terminated") or {}).get("reason") or ended
    conditions = {one["type"]: one for one in status.get("conditions") or ()}
    scheduled = conditions.get("PodScheduled", {})
    if scheduled.get("status") == "False":
        waits = scheduled.get("reason") or "Unschedulable"
    # Kubernetes itself says "not ready" when a server is silent. The containers there cannot
    # say anything, so their last word stays "ready".
    is_ready = [conditions.get(name, {}).get("status") for name in ("Ready", "ContainersReady")]
    return Pod(
        uid=pod["metadata"]["uid"],
        name=pod["metadata"]["name"],
        created_at=pod["metadata"]["creationTimestamp"],
        phase=status.get("phase", "Pending"),
        is_leaving="deletionTimestamp" in pod["metadata"],
        is_silent=is_ready == ["False", "True"],
        is_placed=bool(pod["spec"].get("nodeName")),
        waits_for=waits,
        ended_by=ended or status.get("reason"),
    )
