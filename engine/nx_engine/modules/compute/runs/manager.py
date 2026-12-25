"""Queues runs, starts one at a time on each computer, follows them, and picks them up
again after a restart of the app.

The worker is a process of its own and goes on when the app is closed (DSK-10). This part
only watches: it reads the events, passes on pause and cancel, ends a worker that no
longer answers, and writes the state into the workspace.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from nx_engine.contracts.compute import (
    ComputeError,
    ComputeRun,
    InstalledPack,
    Override,
    PackKind,
    RunEvent,
    RunNotFoundError,
    RunState,
    RunStateError,
)
from nx_engine.contracts.security import AuditCategory, AuditResult, Security
from nx_engine.contracts.training import (
    ControlCommand,
    ExitCode,
    RunFolder,
    clear_control,
    read_control,
    write_control,
)
from nx_engine.core.types import utc_now
from nx_engine.modules.compute.models import RunRow
from nx_engine.modules.compute.runs.events import EventFile, Line
from nx_engine.modules.compute.runs.failures import RESUME, explain
from nx_engine.modules.compute.runs.places import CACHE, LOG, Job, Place, Running
from nx_engine.modules.compute.settings import Sessions

log = logging.getLogger(__name__)

Publish = Callable[[str, Mapping[str, Any]], None]
Ended = Callable[[str, Iterable[Line], int | None], None]
"""Gets the ID of a run, its events, and the most memory that the worker has had."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """How long a worker may be silent, in seconds. All proposed."""

    look_every: float = 0.5
    before_training: float = 3600.0
    """Loading a large model from a slow disk writes no events."""
    while_training: float = 1800.0
    """A step, a check or a checkpoint can take minutes on a small GPU."""
    times_the_longest_gap: float = 20.0
    """A run whose steps take 5 minutes gets 100 minutes."""
    after_a_command: float = 300.0
    """To save a checkpoint after "cancel". Then the worker is ended."""
    longest_pause: float = 5.0
    """More than this between two looks means that the computer slept. It does not count."""


@dataclass(slots=True)
class _Followed:
    """A run that has a worker now, or gets one soon."""

    cancel: bool = False
    connected: bool = True
    memory_bytes: int | None = None
    thread: threading.Thread | None = None


@dataclass(slots=True)
class _Silence:
    """Counts how long the worker has said nothing, without the time the computer slept."""

    limits: Limits
    clock: Callable[[], float]
    seconds: float = 0.0
    longest_gap: float = 0.0
    training: bool = False
    last: float = field(init=False)

    def __post_init__(self) -> None:
        self.last = self.clock()

    def look(self, events: Sequence[Line]) -> None:
        now = self.clock()
        self.seconds += min(now - self.last, self.limits.longest_pause)
        self.last = now
        if not events:
            return
        if self.training:
            self.longest_gap = max(self.longest_gap, self.seconds)
        for event in events:
            if event["type"] == "step":
                self.training = True
            elif event["type"] == "phase":
                self.training = False
        self.seconds = 0.0

    @property
    def limit(self) -> float:
        if not self.training:
            return self.limits.before_training
        return max(self.limits.while_training, self.longest_gap * self.limits.times_the_longest_gap)

    @property
    def is_too_long(self) -> bool:
        return self.seconds > self.limit


@dataclass(frozen=True, slots=True)
class _End:
    state: RunState
    reason: str | None = None
    next_step: str | None = None


class Runs:
    def __init__(
        self,
        session: Sessions,
        read_session: Sessions,
        place: Callable[[str], Place],
        security: Callable[[], Security],
        *,
        publish: Publish = lambda topic, data: None,
        ended: Ended = lambda run_id, events, memory_bytes: None,
        limits: Limits | None = None,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        """`place` gives the computer for the ID of a target."""
        self._session = session
        self._read_session = read_session
        self._place = place
        self._security = security
        self._publish = publish
        self._ended = ended
        self._limits = limits or Limits()
        self._clock = clock
        self._wait = wait
        self._lock = threading.RLock()
        self._followed: dict[str, _Followed] = {}
        self._files: dict[str, EventFile] = {}
        self._closing = threading.Event()

    # --- what there is ---

    def get(self, run_id: str) -> ComputeRun:
        with self._read_session() as session:
            row = session.get(RunRow, run_id)
        if row is None:
            raise RunNotFoundError(f"There is no run with the ID {run_id}.")
        return self._to_run(row)

    def all(self, *states: RunState) -> list[ComputeRun]:
        """The runs in these states, or all of them, oldest first."""
        query = sa.select(RunRow).order_by(RunRow.id)
        if states:
            query = query.where(RunRow.state.in_([state.value for state in states]))
        with self._read_session() as session:
            return [self._to_run(row) for row in session.scalars(query)]

    def at_work(self, target_id: str) -> tuple[str, int | None] | None:
        """The run that has a worker there now, and the memory that its worker has had."""
        for run in self.all(RunState.RUNNING):
            if run.target_id == target_id:
                followed = self._followed.get(run.id)
                return run.id, followed.memory_bytes if followed else None
        return None

    def users_of(self, kind: PackKind, version: str) -> list[str]:
        """The names of the runs that still need this pack."""
        ended = [state.value for state in RunState if state.is_final]
        query = sa.select(RunRow.name).where(
            RunRow.pack_kind == kind.value,
            RunRow.pack_version == version,
            RunRow.state.not_in(ended),
        )
        with self._read_session() as session:
            return list(session.scalars(query))

    def events(self, run_id: str, *, after: int = 0, limit: int = 1000) -> list[RunEvent]:
        run = self.get(run_id)
        assert run.run_dir is not None
        return [
            RunEvent(run_id=run_id, number=line["seq"], data=line)
            for line in self._file(run_id, run.run_dir).after(after, limit)
        ]

    def _file(self, run_id: str, run_dir: Path) -> EventFile:
        with self._lock:
            return self._files.setdefault(run_id, EventFile(RunFolder(run_dir).events))

    def _to_run(self, row: RunRow) -> ComputeRun:
        followed = self._followed.get(row.id)
        return ComputeRun(
            id=row.id,
            target_id=row.target_id,
            state=RunState(row.state),
            created_at=row.created_at,
            started_at=row.started_at,
            ended_at=row.ended_at,
            run_dir=Path(row.run_dir),
            reason=row.reason,
            next_step=row.next_step,
            gpu_seconds=row.gpu_seconds,
            connected=followed.connected if followed else True,
        )

    # --- what a user does ---

    def submit(
        self,
        *,
        run_id: str,
        name: str,
        target_id: str,
        run_dir: Path,
        model_dir: Path,
        pack: InstalledPack,
        override: Override | None = None,
    ) -> ComputeRun:
        with self._session() as session:
            row = session.get(RunRow, run_id)
            if row is None:
                row = RunRow(
                    id=run_id,
                    name=name,
                    target_id=target_id,
                    state=RunState.QUEUED.value,
                    pack_kind=pack.kind.value,
                    pack_version=pack.version,
                    run_dir=str(run_dir),
                    model_dir=str(model_dir),
                    override_reason=override.reason if override else None,
                    override_actor=override.actor if override else None,
                    gpu_seconds=0,
                    created_at=utc_now(),
                )
                session.add(row)
                self._security().audit.record(
                    "compute.run_submitted",
                    "run",
                    run_id,
                    {
                        "target_id": target_id,
                        "pack_version": pack.version,
                        "over_the_limit": override is not None,
                        "override_reason": override.reason[:300] if override else None,
                    },
                    category=AuditCategory.JOB,
                    session=session,
                )
        self._start_waiting()
        return self.get(run_id)

    def pause(self, run_id: str) -> ComputeRun:
        run = self.get(run_id)
        if run.state is RunState.PAUSED:
            return run
        if run.state not in (RunState.QUEUED, RunState.RUNNING):
            raise RunStateError(f"The run is {run.state.value}, so it cannot be paused.")
        self._record(run_id, "paused")
        # A run that waits has no worker to ask.
        if not self._move(run_id, RunState.QUEUED, RunState.PAUSED):
            self._tell(run, ControlCommand.PAUSE)
        return self.get(run_id)

    def resume(self, run_id: str) -> ComputeRun:
        """Also after a failure: the same command goes on from the last checkpoint."""
        run = self.get(run_id)
        if run.state in (RunState.QUEUED, RunState.RUNNING):
            return run
        if run.state not in (RunState.PAUSED, RunState.FAILED):
            raise RunStateError(f"The run is {run.state.value}, so it cannot go on.")
        self._record(run_id, "resumed")
        if self._move(run_id, run.state, RunState.QUEUED):
            self._start_waiting()
        return self.get(run_id)

    def cancel(self, run_id: str) -> ComputeRun:
        run = self.get(run_id)
        if run.state.is_final:
            return run
        self._record(run_id, "cancelled")
        waiting = (RunState.QUEUED, RunState.PAUSED)
        if not any(self._move(run_id, state, RunState.CANCELLED) for state in waiting):
            with self._lock:
                followed = self._followed.get(run_id)
                if followed:
                    followed.cancel = True
            self._tell(run, ControlCommand.CANCEL)
        return self.get(run_id)

    def _tell(self, run: ComputeRun, command: ControlCommand) -> None:
        assert run.run_dir is not None
        write_control(RunFolder(run.run_dir), command)

    def _record(self, run_id: str, verb: str) -> None:
        self._security().audit.record(
            f"compute.run_{verb}", "run", run_id, category=AuditCategory.JOB
        )

    def _move(self, run_id: str, before: RunState, after: RunState) -> bool:
        """Change the state, but only from `before`. So two clicks cannot clash."""
        with self._session() as session:
            row = session.get(RunRow, run_id)
            if row is None or row.state != before.value:
                return False
            row.state = after.value
            if after is RunState.QUEUED:
                row.reason = row.next_step = row.ended_at = None
            if after.is_final:
                row.ended_at = utc_now()
        self._say(run_id, after)
        return True

    def _say(self, run_id: str, state: RunState) -> None:
        self._publish("compute.run_changed", {"run_id": run_id, "state": state.value})

    # --- workers ---

    def pick_up(self) -> None:
        """At the start of the engine: find the workers that are still running, and queue
        the runs whose worker is gone, because the computer was shut down."""
        for run in self.all(RunState.RUNNING):
            with self._lock:
                if run.id not in self._followed:
                    self._follow(run.id)
        self._start_waiting()

    def close(self, seconds: float = 5.0) -> None:
        """Stop watching. The workers go on."""
        self._closing.set()
        with self._lock:
            threads = [f.thread for f in self._followed.values() if f.thread is not None]
        until = time.monotonic() + seconds
        for thread in threads:
            thread.join(max(until - time.monotonic(), 0.0))

    def join(self, run_id: str, seconds: float = 60.0) -> ComputeRun:
        """Wait until nobody works on this run. For tests and scripts."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            with self._lock:
                followed = self._followed.get(run_id)
            if followed is None or followed.thread is None:
                break
            followed.thread.join(until - time.monotonic())
        return self.get(run_id)

    def _start_waiting(self) -> None:
        """Start the oldest waiting run on each computer that is free."""
        with self._lock:
            if self._closing.is_set():
                return
            busy = {self.get(run_id).target_id for run_id in self._followed}
            for run in self.all(RunState.QUEUED):
                if run.target_id not in busy and run.id not in self._followed:
                    busy.add(run.target_id)
                    self._follow(run.id)

    def _follow(self, run_id: str) -> None:
        followed = _Followed()
        followed.thread = threading.Thread(
            target=self._work, args=(run_id, followed), name=f"run-{run_id[-6:]}", daemon=True
        )
        self._followed[run_id] = followed
        followed.thread.start()

    def _work(self, run_id: str, followed: _Followed) -> None:
        """Runs in a thread of its own, from the start of the worker to its end."""
        end: _End | None = None
        try:
            end = self._run(run_id, followed)
        except ComputeError as error:
            end = _End(RunState.FAILED, error.detail, error.next_step)
        except Exception as error:
            log.exception("A run ended with an unexpected error")
            end = _End(
                RunState.FAILED,
                f"The app ran into an error that it did not expect ({type(error).__name__}).",
                RESUME,
            )
        finally:
            try:
                if end is not None and not self._closing.is_set():
                    self._finish(run_id, end)
                    self._report(run_id, followed)
            finally:
                with self._lock:
                    self._followed.pop(run_id, None)
                self._start_waiting()

    def _run(self, run_id: str, followed: _Followed) -> _End | None:
        with self._read_session() as session:
            row = session.get_one(RunRow, run_id)
        place = self._place(row.target_id)
        job = Job(
            run_id=row.id,
            run_dir=Path(row.run_dir),
            model_dir=Path(row.model_dir),
            pack_kind=PackKind(row.pack_kind),
            pack_version=row.pack_version,
            process=row.process,
        )
        file = self._file(run_id, job.run_dir)
        folder = RunFolder(job.run_dir)
        file.read_new()
        if row.state == RunState.RUNNING.value:
            command = read_control(folder)
            followed.cancel = command is ControlCommand.CANCEL
            running = place.find(job)
            if running is not None:
                return self._watch(run_id, job, running, file, followed, row.events_before)
            # The worker ended while nobody watched. It may have finished its work.
            file.read_new()
            end = _end_after(file, row.events_before)
            if end is not None:
                return end
            if command is not None:
                return _End(RunState.CANCELLED if followed.cancel else RunState.PAUSED)
            self._move(run_id, RunState.RUNNING, RunState.QUEUED)
        clear_control(folder)
        # From here on, "pause" and "cancel" go to the worker. If the user was faster, stop.
        if not self._move(run_id, RunState.QUEUED, RunState.RUNNING):
            return None
        before = file.last_number
        self._note_start(run_id, None, before)
        running = place.start(job)
        self._note_start(run_id, running.key, before)
        return self._watch(run_id, job, running, file, followed, before)

    def _note_start(self, run_id: str, process: str | None, events_before: int) -> None:
        with self._session() as session:
            row = session.get_one(RunRow, run_id)
            row.process, row.events_before = process, events_before
            row.started_at = row.started_at or utc_now()

    def _watch(
        self,
        run_id: str,
        job: Job,
        running: Running,
        file: EventFile,
        followed: _Followed,
        before: int,
    ) -> _End | None:
        silence = _Silence(self._limits, self._clock)
        told_at: float | None = None
        while True:
            is_running = running.is_running()
            events = file.read_new()
            for event in events:
                self._publish(f"compute.run.{run_id}", event)
            followed.connected = running.is_connected
            followed.memory_bytes = max(
                (size for size in (followed.memory_bytes, running.memory_bytes()) if size),
                default=None,
            )
            if not is_running:
                return _end_after(file, before) or self._crashed(running, job, followed)
            if self._closing.is_set():
                return None
            silence.look(events if followed.connected else [{"type": "wait"}])
            if followed.cancel:
                told_at = told_at if told_at is not None else self._clock()
                if self._clock() - told_at > self._limits.after_a_command:
                    running.end()
                    return _end_after(file, before) or _End(RunState.CANCELLED)
            if silence.is_too_long:
                return self._silent(running, silence)
            self._wait(self._limits.look_every)

    def _silent(self, running: Running, silence: _Silence) -> _End:
        minutes = round(silence.limit / 60)
        reason = f"The training software did not answer for {minutes} minutes, so it was ended."
        if running.end():
            return _End(RunState.FAILED, reason, RESUME)
        return _End(
            RunState.FAILED,
            "The training software did not answer, and the system could not end it.",
            "Restart the computer to free the GPU. Then resume the run.",
        )

    def _crashed(self, running: Running, job: Job, followed: _Followed) -> _End:
        if followed.cancel or running.exit_code == ExitCode.CANCELLED:
            return _End(RunState.CANCELLED)
        # A worker can leave helpers behind that still hold GPU memory.
        running.end()
        return _End(RunState.FAILED, *explain(running.exit_code, job.run_dir / LOG))

    def _finish(self, run_id: str, end: _End) -> None:
        with self._session() as session:
            row = session.get_one(RunRow, run_id)
            run_dir = Path(row.run_dir)
            last = _last(self._file(run_id, run_dir))
            row.state, row.process = end.state.value, None
            row.reason, row.next_step = end.reason, end.next_step
            row.gpu_seconds = round(float(last.get("elapsed_s", 0))) if last else 0
            row.ended_at = utc_now() if end.state.is_final else None
            if end.state is not RunState.PAUSED:
                results = {
                    RunState.SUCCEEDED: AuditResult.SUCCEEDED,
                    RunState.CANCELLED: AuditResult.CANCELLED,
                }
                self._security().audit.record(
                    "compute.run_ended",
                    "run",
                    run_id,
                    {"gpu_seconds": row.gpu_seconds},
                    category=AuditCategory.JOB,
                    result=results.get(end.state, AuditResult.FAILED),
                    session=session,
                )
        # Libraries kept copies of the rows there.
        shutil.rmtree(run_dir / CACHE, ignore_errors=True)
        self._say(run_id, end.state)

    def _report(self, run_id: str, followed: _Followed) -> None:
        """What the run used, for the next estimate. The run itself does not depend on it."""
        try:
            self._ended(run_id, self._all_events(run_id), followed.memory_bytes)
        except Exception:
            log.exception("The use of a run could not be kept")

    def _all_events(self, run_id: str) -> Iterator[Line]:
        run, after = self.get(run_id), 0
        assert run.run_dir is not None
        file = self._file(run_id, run.run_dir)
        while lines := file.after(after, 1000):
            yield from lines
            after = lines[-1]["seq"]


def _last(file: EventFile) -> Line | None:
    lines = file.after(file.last_number - 1, 1)
    return lines[0] if lines else None


def _end_after(file: EventFile, before: int) -> _End | None:
    """What this worker said about its end, if the last thing it wrote is an `end` event.
    An event up to number `before` came from an earlier worker of the same run."""
    last = _last(file)
    if last is None or last["type"] != "end" or last["seq"] <= before:
        return None
    try:
        state = RunState(last["state"])
    except (KeyError, ValueError):
        return None
    if state is RunState.SUCCEEDED:
        return _End(state)
    return _End(state, last.get("message"), last.get("next_step"))
