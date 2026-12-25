"""One run in the cluster, from its first wait to its end.

The run is one job of Kubernetes. Kueue lets the job in when it is its turn, and Kubernetes
starts a pod. The pod connects to this app, and from then on it is like a GPU server without a
saved disk: `RemoteWorker` sends everything, follows the worker and brings the results back.

An urgent run can take the GPU, and a server of the cluster can die. Then this pod is gone, the
job goes back into the queue or gets another pod, and the next pod goes on from the newest
checkpoint that is here.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Protocol

from nx_engine.contracts.compute import (
    ComputeError,
    Gpu,
    PackKind,
    RunState,
    TargetUnreachableError,
)
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    ControlCommand,
    ExitCode,
    RunFolder,
    read_control,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.compute.cluster.reasons import out_of_reach
from nx_engine.modules.compute.cluster.view import Pod, RunView
from nx_engine.modules.compute.runs.failures import RESUME
from nx_engine.modules.compute.runs.places import Ending, Job, Waiting
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.servers.place import Others, Pace, RemoteWorker

log = logging.getLogger(__name__)

NAME = "the cluster"
HOME = "~"
"""The disk of the pod. Its job says where that is."""
MOST_LOST = 3
"""Pods that ended by themselves without a new checkpoint in between. Then something is wrong
with the run or with the cluster, and trying again only costs time (proposed)."""
SILENT_SECONDS = 60.0
"""A pod should be connected this long after it has started (proposed)."""
UNKNOWN_SECONDS = 30.0
"""A pod can connect before the app has seen it in the cluster, because the app looks every few
seconds. After this long, it is one that Kubernetes has given up (proposed)."""
POD_PACE = Pace(longest_wait=5.0)
"""The pod comes back by itself, so there is no reason to wait long."""


class Care(Protocol):
    """What the cluster does for one run. `service.Cluster` does it."""

    @property
    def address(self) -> str:
        """How a pod reaches this app."""
        ...

    def make(self, job: Job, start: str) -> None:
        """Put the run into the queue of its unit. Again and again is fine."""
        ...

    def look(self, run_id: str) -> RunView | None:
        """Raises ComputeError when the cluster does not answer."""
        ...

    def why(self, run: RunView) -> Waiting: ...

    def remove(self, run_id: str) -> None:
        """The job with everything that belongs to it."""
        ...

    def connected_pods(self, run_id: str) -> set[str]: ...

    def open(self, run_id: str, pod: str, folder: str) -> Link: ...

    def send_away(self, run_id: str, pod: str) -> None:
        """This pod is not needed any more."""
        ...

    def install(self, link: Link) -> Iterator[str]: ...

    def python(self, link: Link) -> str: ...


class PodAccess:
    """One pod, as `RemoteWorker` needs it."""

    name = NAME
    removes_runs = False
    """There is nothing to remove. The disk goes with the pod."""
    keeps_nothing = True

    def __init__(self, care: Care, run_id: str, pod: str) -> None:
        self._care, self._run_id, self._pod = care, run_id, pod

    def open(self) -> Link:
        return self._care.open(self._run_id, self._pod, HOME)

    def install(self, link: Link) -> Iterator[str]:
        return self._care.install(link)

    def python(self, link: Link, kind: PackKind, version: str) -> str:
        return self._care.python(link)

    def free_gpu(self, link: Link) -> tuple[Gpu | None, Others | None]:
        return None, None  # Kubernetes has given the pod a GPU of its own.

    def begun(self, run_id: str) -> None: ...

    def settled(self, run_id: str, left: Mapping[str, int] | None) -> None: ...


class OnCluster:
    """The place for runs in the cluster."""

    has_a_queue = True

    def __init__(
        self,
        care: Care,
        environment: Callable[[], Mapping[str, str]],
        *,
        pace: Pace = POD_PACE,
        command: Callable[[str, Job, str], Sequence[str]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`command` replaces the worker, for tests."""
        self._care = care
        self._environment = environment
        self._pace = pace
        self._command = command
        self._clock = clock

    def start(self, job: Job) -> ClusterWorker:
        """The job is made with the first look, so a cluster that is away for a moment does
        no harm."""
        return self._worker(job, new_id(), is_made=False)

    def find(self, job: Job) -> ClusterWorker | None:
        return self._worker(job, job.process, is_made=True) if job.process else None

    def _worker(self, job: Job, key: str, *, is_made: bool) -> ClusterWorker:
        return ClusterWorker(
            self._care,
            job,
            key,
            is_made=is_made,
            environment=self._environment,
            pace=self._pace,
            command=self._command,
            clock=self._clock,
        )


class ClusterWorker:
    """Does one small step at each `is_running`. Not for several threads."""

    def __init__(
        self,
        care: Care,
        job: Job,
        key: str,
        *,
        is_made: bool,
        environment: Callable[[], Mapping[str, str]],
        pace: Pace,
        command: Callable[[str, Job, str], Sequence[str]] | None,
        clock: Callable[[], float],
    ) -> None:
        self._care = care
        self._job = job
        self._start, _, self._last_pod = key.partition("/")
        self._is_made = is_made
        self._environment = environment
        self._pace = pace
        self._command = command
        self._clock = clock
        self._folder = RunFolder(job.run_dir)
        self._worker: RemoteWorker | None = None
        self._pod: str | None = None
        """The pod that `_worker` looks after."""
        self._done_with: set[str] = set()
        self._lost = 0
        self._saved = self._checkpoints()
        self._running_since: tuple[str, float] | None = None
        self._unknown: dict[str, float] = {}
        """Pods that have connected and that the cluster does not list, with the time."""
        self._comes_back = False
        """The app was closed. The pod works on, and has not connected again yet."""
        self._waiting = (
            None if self._last_pod else Waiting("It goes into the queue of the cluster.")
        )
        self._ending: Ending | None = None
        self._code: int | None = None
        self._memory: int | None = None
        self._is_over = False

    # --- what the manager asks ---

    @property
    def key(self) -> str:
        return f"{self._start}/{self._last_pod}" if self._last_pod else self._start

    @property
    def is_connected(self) -> bool:
        return self._worker.is_connected if self._worker else not self._comes_back

    @property
    def where(self) -> str:
        return NAME

    @property
    def step(self) -> str | None:
        return self._worker.step if self._worker else None

    @property
    def waiting(self) -> Waiting | None:
        return self._waiting

    @property
    def ending(self) -> Ending | None:
        return self._ending

    @property
    def exit_code(self) -> int | None:
        return self._code

    def memory_bytes(self) -> int | None:
        return self._worker.memory_bytes() if self._worker else self._memory

    def is_running(self) -> bool:
        if not self._is_over:
            try:
                self._go_on()
            except TargetUnreachableError as error:
                # The run goes on in the cluster, or keeps its place in the queue.
                if self._worker is None:
                    self._waiting = Waiting(f"{error.detail} The app tries again.", error.next_step)
            except ComputeError as error:
                self._end(Ending(RunState.FAILED, error.detail, error.next_step))
            except BaseException:
                self.leave()
                raise
        return not self._is_over

    def end(self) -> bool:
        """End it now. What the pod has not sent yet is lost."""
        try:
            self._care.remove(self._job.run_id)
        except ComputeError:
            return False
        self._end(None)
        return True

    def leave(self) -> None:
        if self._worker is not None:
            self._worker.leave()

    # --- one step ---

    def _go_on(self) -> None:
        if self._worker is not None and not self._worker.is_running():
            self._worker_is_over(self._worker)
            return
        if not self._is_made:
            if self._stopped_in_the_queue():
                return
            self._care.make(self._job, self._start)
            self._is_made = True
        run = self._care.look(self._job.run_id)
        if self._worker is None and self._stopped_in_the_queue():
            return
        if run is None or run.start != self._start:
            self._end(
                Ending(
                    RunState.PAUSED,
                    "Somebody removed the job of this run from the cluster.",
                    "Resume the run. It goes on from its last checkpoint.",
                )
            )
        elif self._worker is not None and self._pod is not None:
            self._look_after(run, self._worker, self._pod)
        else:
            self._look_for_a_pod(run)

    def _stopped_in_the_queue(self) -> bool:
        """The user paused or cancelled it while it waited."""
        command = read_control(self._folder)
        if command is None:
            return False
        self._care.remove(self._job.run_id)
        is_cancelled = command is ControlCommand.CANCEL
        self._end(Ending(RunState.CANCELLED if is_cancelled else RunState.PAUSED))
        return True

    def _look_for_a_pod(self, run: RunView) -> None:
        connected, self._comes_back = self._care.connected_pods(self._job.run_id), False
        newest = run.pods[0] if run.pods else None
        for uid in connected:
            if uid in self._done_with or self._is_old(uid, run):
                self._care.send_away(self._job.run_id, uid)
        if newest is None or newest.uid in self._done_with:
            self._waiting = self._care.why(replace(run, pods=()))
        elif newest.is_over:
            self._pod_is_lost(newest)
        elif newest.is_usable and newest.uid in connected:
            self._take(newest.uid)
        elif newest.is_usable and self._is_silent(newest):
            reason, next_step = out_of_reach(newest, self._care.address)
            self._waiting = replace(self._care.why(run), reason=reason, next_step=next_step)
        elif newest.is_usable and newest.uid == self._last_pod:
            self._waiting, self._comes_back = None, True
        else:
            self._waiting = self._care.why(run)

    def _is_old(self, uid: str, run: RunView) -> bool:
        """For example on a server of the cluster that was away and has come back."""
        if any(pod.uid == uid for pod in run.pods):
            return uid != run.pods[0].uid
        now = self._clock()
        return now - self._unknown.setdefault(uid, now) > UNKNOWN_SECONDS

    def _is_silent(self, pod: Pod) -> bool:
        if self._running_since is None or self._running_since[0] != pod.uid:
            self._running_since = (pod.uid, self._clock())
        return self._clock() - self._running_since[1] > SILENT_SECONDS

    def _take(self, pod: str) -> None:
        self._pod = self._last_pod = pod
        self._waiting = None
        self._worker = RemoteWorker(
            PodAccess(self._care, self._job.run_id, pod),
            # When the connection breaks, the app waits for this pod instead of giving up.
            replace(self._job, is_there=True),
            pod,
            environment=self._environment,
            pace=self._pace,
            command=self._command,
            clock=self._clock,
            only_bring_back=False,
        )

    def _look_after(self, run: RunView, worker: RemoteWorker, uid: str) -> None:
        pod = next((one for one in run.pods if one.uid == uid), None)
        if pod is None or pod.is_over:
            # Its last words may still be on the way.
            if not worker.is_connected:
                self._pod_is_lost(pod)
        elif pod.is_leaving:
            newer = run.pods[0]
            is_replaced = newer.uid != uid and newer.is_usable
            is_gone = not worker.is_connected and (pod.is_silent or is_replaced)
            if is_gone or not worker.is_training:
                self._drop(uid)
                self._waiting = self._care.why(run)

    # --- the end of a pod or of the run ---

    def _worker_is_over(self, worker: RemoteWorker) -> None:
        assert self._pod
        is_stopped = read_control(self._folder) is not None
        has_ended = worker.exit_code not in (None, ExitCode.PAUSED) or worker.ending is not None
        if worker.is_leaving and not is_stopped and not has_ended:
            # It was interrupted, and has saved everything. The job is in the queue again.
            self._drop(self._pod)
            self._waiting = Waiting("It was interrupted and goes back into the queue.")
            return
        self._code, self._memory = worker.exit_code, worker.memory_bytes()
        self._care.remove(self._job.run_id)
        self._end(worker.ending)

    def _drop(self, pod: str) -> None:
        """This app is done with the pod. The run goes on in another one."""
        if self._worker is not None:
            self._worker.leave()
        self._worker = self._pod = None
        self._done_with.add(pod)
        self._care.send_away(self._job.run_id, pod)

    def _pod_is_lost(self, pod: Pod | None) -> None:
        """It ended without a word: its server died, or Kubernetes ended it."""
        uid = pod.uid if pod else self._pod
        assert uid
        self._drop(uid)
        reason = pod.ended_by if pod else None
        if reason == "OOMKilled":
            self._care.remove(self._job.run_id)
            self._end(
                Ending(
                    RunState.FAILED,
                    "The run needed more memory than its place in the cluster has.",
                    "Ask the administrator of this server to raise `cluster.memory`, or choose "
                    "a smaller model. Then resume the run.",
                )
            )
            return
        saved = self._checkpoints()
        was_interrupted = pod is not None and pod.is_leaving
        if saved != self._saved:
            self._lost = 0
        elif not was_interrupted:
            self._lost += 1
        self._saved = saved
        if self._lost >= MOST_LOST:
            self._care.remove(self._job.run_id)
            why = f" The last reason was “{reason}”." if reason else ""
            self._end(
                Ending(
                    RunState.FAILED,
                    f"The place of this run in the cluster was lost {self._lost} times before "
                    f"the run could save a checkpoint.{why}",
                    RESUME,
                )
            )
            return
        self._waiting = Waiting(
            "Its place in the cluster was lost. The run starts again in another one, from its "
            "last checkpoint."
        )

    def _checkpoints(self) -> set[str]:
        """The complete ones that are here."""
        found = self._folder.checkpoints.rglob(CHECKPOINT_FILE)
        return {str(file.parent.relative_to(self._folder.checkpoints)) for file in found}

    def _end(self, ending: Ending | None) -> None:
        self.leave()
        if self._pod is not None:
            self._care.send_away(self._job.run_id, self._pod)
        self._worker = self._pod = None
        self._waiting, self._ending, self._is_over = None, ending, True
