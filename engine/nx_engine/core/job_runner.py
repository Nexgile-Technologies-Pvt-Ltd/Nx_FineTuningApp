"""Starts a process for each job, answers its calls, and ends it when it has to end.

One thread, the watcher, starts jobs and checks the limits twice a second. Each running job has a thread that reads
what it says, one that writes to it, and a few that do its calls. The table `core_jobs` holds the truth about every
job, except for the seconds in which it cannot be saved.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Generator, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO

import sqlalchemy as sa

from . import artifacts, bridge, db, disks, events, jobs, process_tree
from .bridge import pack, pack_error, unpack
from .clock import AwakeClock
from .job_pipe import Progress, Start, receive, send
from .jobs import Job, JobState, Kind, Stop
from .models import JobRow
from .settings import Settings
from .types import utc_now
from .workspace import Workspace

log = logging.getLogger(__name__)

AT_ONCE = 4
"""How many jobs may run at the same time (proposed)."""
CANCEL_GRACE = 5.0
"""Seconds between the request to stop and the end by force. Together with the end itself this stays below 10."""
EXIT_GRACE = 5.0
"""Seconds that a process may take to end after its last message."""
LOOK_EVERY = 0.25
NOTE_TIME_EVERY = 15.0
"""Seconds between two notes of how long a job has worked. After a power cut they tell how much is lost."""
TRY_AGAIN = 5.0
"""Seconds between two tries to save a final state."""
MOST_INTERRUPTIONS = 5
"""After this many stops in a row by the engine or the computer, without a new checkpoint, the job itself is the
likely cause, for example because it takes all the memory."""
ROWS = 200


@dataclass
class _Live:
    """A job that has a process now."""

    job_id: str
    kind: Kind
    title: str
    project_id: str | None
    since: float
    """On the clock of the runner."""
    last_beat: float
    folder: Path
    before: float
    """Seconds that earlier starts took."""
    caller: str | None = None
    tree: process_tree.ProcessTree | None = None
    stop: Stop | None = None
    closing: bool = False
    """The engine asked it to stop, not the user."""
    deadline: float | None = None
    """When it is ended by force."""
    killed_for: str | None = None
    last: tuple[Any, ...] | None = None
    """Its last message."""
    progress: Progress | None = None
    samples: deque[tuple[float, int]] = field(default_factory=lambda: deque(maxlen=200))
    outgoing: queue.SimpleQueue[tuple[Any, ...] | Start | None] = field(
        default_factory=queue.SimpleQueue
    )
    calls: set[threading.Thread] = field(default_factory=set)
    """What the engine is doing for the job."""
    row_streams: dict[int, queue.SimpleQueue[bool]] = field(default_factory=dict)
    exited_at: float | None = None
    ended: bool = False
    is_saved: bool = True
    final: dict[str, Any] | None = None
    not_before: float = 0.0
    """When to start it again, or to try again to save its state."""


class JobRunner:
    """Runs the jobs of one open workspace."""

    def __init__(
        self,
        settings: Settings,
        workspace: Workspace,
        enabled: Sequence[str],
        *,
        held: bool = False,
    ) -> None:
        """While it is `held`, jobs can be added and cancelled, but none starts."""
        self.is_held = held
        self._settings = settings.for_jobs()
        self._workspace = workspace
        self._enabled = tuple(enabled)
        self._clock = AwakeClock()
        self._lock = threading.Condition(threading.RLock())
        self._queue: dict[str, tuple[str, float]] = {}
        """The waiting jobs in their order: the kind, and the time before which not to start."""
        self._live: dict[str, _Live] = {}
        self._closing = False
        self._note_time_at = 0.0
        self._watcher = threading.Thread(target=self._watch, name="jobs", daemon=True)

    def start(self) -> None:
        """Pick up what an earlier engine left, and begin. The modules have to be there."""
        self._pick_up()
        self._watcher.start()

    def close(self) -> None:
        """Stop all jobs. The resumable ones go on when the workspace opens again."""
        with self._lock:
            self._closing = True
            deadline = self._clock.now() + CANCEL_GRACE
            for live in self._live.values():
                live.closing = True
                live.deadline = deadline
                live.outgoing.put(("stop", "pause" if live.kind.resumable else "cancel"))
            self._lock.notify_all()
        if self._watcher.is_alive():
            self._watcher.join()

    def end_hold(self) -> None:
        """Start what waits."""
        with self._lock:
            self.is_held = False
            self._lock.notify_all()

    # --- For `jobs.py` ---

    def added(self, job_id: str, kind: str) -> None:
        with self._lock:
            self._queue[job_id] = (kind, 0.0)
            self._lock.notify_all()

    def stop(self, job_id: str, how: Stop) -> bool:
        with self._lock:
            live = self._live.get(job_id)
            if live is None or live.ended:
                return False
            if live.stop == "cancel":
                return True
            live.stop = how
            if how == "cancel":
                live.deadline = self._clock.now() + CANCEL_GRACE
            live.outgoing.put(("stop", how))
        self._tell(live)
        return True

    def carry_on(self, job_id: str) -> bool:
        with self._lock:
            live = self._live.get(job_id)
            if live is None or live.ended:
                return False
            if live.stop == "pause":
                live.stop = None
                live.outgoing.put(("stop", None))
        self._tell(live)
        return True

    def as_it_is(self, job: Job) -> Job:
        with self._lock:
            live = self._live.get(job.id)
            if live is None or job.state is not JobState.RUNNING:
                return job
            if live.final is not None and not live.is_saved:
                values = {name: value for name, value in live.final.items() if name != "failures"}
                return replace(job, **values, is_saved=False)
            now = self._clock.now()
            return replace(
                job,
                **_shown(live.progress),
                seconds=live.before + now - live.since,
                seconds_left=_seconds_left(live, now),
                stopping=live.stop,
            )

    def would_be_lost(self) -> list[str]:
        """Return the titles of running jobs that would lose their work if the workspace closed now."""
        with self._lock:
            return [live.title for live in self._live.values() if not live.kind.resumable]

    def not_saved(self) -> list[str]:
        """Return the titles of jobs whose last state could not be saved yet."""
        with self._lock:
            return [live.title for live in self._live.values() if not live.is_saved]

    def save_checkpoint(self, job_id: str, checkpoint: Any) -> None:
        """Save a point to go on from. Called by the job through the pipe."""
        live = self._live[job_id]
        with db.session() as session:
            row = session.get_one(JobRow, job_id)
            row.interruptions = 0
            row.checkpoint = checkpoint
            row.seconds = row.saved_seconds = live.before + self._clock.now() - live.since
            for name, value in _shown(live.progress).items():
                setattr(row, name, value)

    # --- The watcher ---

    def _watch(self) -> None:
        while True:
            with self._lock:
                if self._closing and not self._live:
                    return
                self._lock.wait(LOOK_EVERY)
                now = self._clock.now()
                live = list(self._live.values())
            for one in live:
                try:
                    self._look_at(one, now)
                except Exception:
                    log.exception("The job %s could not be checked", one.job_id)
            if not self._closing:
                self._start_waiting(now)
                if now >= self._note_time_at:
                    self._note_time_at = now + NOTE_TIME_EVERY
                    self._note_time(now)

    def _note_time(self, now: float) -> None:
        with self._lock:
            worked = {
                live.job_id: live.before + now - live.since
                for live in self._live.values()
                if live.tree and live.final is None
            }
        if not worked:
            return
        try:
            with db.session() as session:
                for row in session.scalars(sa.select(JobRow).where(JobRow.id.in_(worked))):
                    row.seconds = max(row.seconds, worked[row.id])
        except Exception as error:
            log.warning("The time of the jobs is not saved: %s", type(error).__name__)

    def _look_at(self, live: _Live, now: float) -> None:
        if live.final is not None:
            if not live.is_saved and (now >= live.not_before or self._closing):
                self._save_final(live)
            return
        if live.tree is None:
            return
        if live.tree.process.poll() is not None:
            # The reader ends the job after the last message. It cannot when something that the job started still
            # holds the pipe.
            live.exited_at = live.exited_at or now
            if now - live.exited_at > EXIT_GRACE:
                self._end(live)
            return
        why = None
        if live.deadline is not None and now >= live.deadline:
            why = "stop"
        elif now - live.since > live.kind.time_limit.total_seconds():
            why = "time"
        elif now - live.last_beat > live.kind.silent_limit.total_seconds():
            why = "silent"
        if why and live.killed_for is None:
            log.warning("Ending the process of %s by force (%s)", _name(live), why)
            live.killed_for = why
            live.tree.kill()

    def _start_waiting(self, now: float) -> None:
        while not self.is_held:
            with self._lock:
                running = [live for live in self._live.values() if live.final is None]
                chosen = None
                if len(running) < AT_ONCE:
                    for job_id, (name, not_before) in self._queue.items():
                        kind = jobs.find_kind(name)
                        busy = sum(live.kind.name == name for live in running)
                        ready = now >= not_before and job_id not in self._live
                        if kind and ready and busy < kind.parallel:
                            chosen = job_id, kind
                            break
                if chosen is None:
                    return
                job_id, kind = chosen
                live = _Live(
                    job_id=job_id,
                    kind=kind,
                    title=kind.title,
                    project_id=None,
                    since=now,
                    last_beat=now,
                    folder=self._workspace.temp / "jobs" / job_id,
                    before=0.0,
                )
                self._live[job_id] = live
                del self._queue[job_id]
            if not self._begin(live):
                return

    def _begin(self, live: _Live) -> bool:
        """Start the process of a job. Returns False when that is not possible for now."""
        try:
            with db.session() as session:
                row = session.get(JobRow, live.job_id)
                if row is None or row.state != JobState.QUEUED:  # cancelled or paused meanwhile
                    self._forget(live)
                    return True
                row.state = JobState.RUNNING
                row.attempt += 1
                row.started_at = row.started_at or utc_now()
                row.changed_at = utc_now()
                live.title, live.project_id, live.before = row.title, row.project_id, row.seconds
                live.caller = row.caller
                jobs.tell(row)
                start = self._start_message(live, row)
        except Exception as error:
            log.warning("The job %s cannot start now: %s", live.job_id, type(error).__name__)
            with self._lock:
                self._forget(live)
                self._queue = {
                    live.job_id: (live.kind.name, self._clock.now() + TRY_AGAIN),
                    **self._queue,
                }
            return False
        try:
            live.folder.mkdir(parents=True, exist_ok=True)
            live.tree = process_tree.start(
                [sys.executable, "-I", "-m", "nx_engine.core.job_process"],
                live.job_id,
                folder=str(live.folder),
            )
        except OSError as error:
            log.exception("The process of %s did not start", _name(live))
            problem = jobs.JobFailedError(
                f"The computer could not start another process: {error.strerror}.",
                next_step="Close other programs, then start this again.",
                code="core.job_not_started",
            )
            self._finish(live, *_failed(problem))
            return True
        live.outgoing.put(start)
        process = live.tree.process
        assert process.stdin and process.stdout and process.stderr
        for work, stream in (
            (self._write, process.stdin),
            (self._read, process.stdout),
            (_copy_log, process.stderr),
        ):
            threading.Thread(target=work, args=(live, stream), name="job", daemon=True).start()
        return True

    def _start_message(self, live: _Live, row: JobRow) -> Start:
        return Start(
            job_id=row.id,
            kind=row.kind,
            module=live.kind.run.__module__,
            payload=row.payload,
            project_id=row.project_id,
            attempt=row.attempt,
            checkpoint=row.checkpoint,
            path=sys.path,
            settings=self._settings,
            workspace=self._workspace,
            enabled=self._enabled,
            folder=live.folder,
            cipher=pack(artifacts.cipher()),
        )

    # --- Talking to the process ---

    def _write(self, live: _Live, stream: BinaryIO) -> None:
        with contextlib.suppress(OSError, ValueError):  # the process is gone
            while (message := live.outgoing.get()) is not None:
                send(stream, message)
        with contextlib.suppress(OSError, ValueError):
            stream.close()

    def _read(self, live: _Live, stream: BinaryIO) -> None:
        try:
            while (message := receive(stream)) is not None:
                live.last_beat = self._clock.now()
                match message:
                    case ("beat", progress):
                        if progress is not None:
                            self._note_progress(live, progress)
                    case ("call", number, packed):
                        threading.Thread(
                            target=self._do_call,
                            args=(live, number, packed),
                            name="job-call",
                            daemon=True,
                        ).start()
                    case ("more", number):
                        live.row_streams[number].put(True)
                    case ("enough", number):
                        if waiting := live.row_streams.pop(number, None):
                            waiting.put(False)
                    case _:
                        live.last = message
                        live.deadline = live.last_beat + EXIT_GRACE
        except Exception:
            log.exception("The messages of %s could not be read", _name(live))
        finally:
            for waiting in list(live.row_streams.values()):
                waiting.put(False)
        assert live.tree
        try:
            live.tree.process.wait(EXIT_GRACE)
        except subprocess.TimeoutExpired:
            live.deadline = 0.0  # it lives, but nobody can talk to it any more
        else:
            self._end(live)

    def _note_progress(self, live: _Live, progress: Progress) -> None:
        if live.progress is None or progress.total != live.progress.total:
            live.samples.clear()
        live.progress = progress
        now = self._clock.now()
        live.samples.append((now, progress.done))
        events.publish(
            "jobs.progress",
            {
                "id": live.job_id,
                "done": progress.done,
                "total": progress.total,
                "seconds_left": _seconds_left(live, now),
            },
            latest=live.job_id,
        )

    def _do_call(self, live: _Live, number: int, packed: bytes) -> None:
        """Run a function of a module for the job, and send what it returns."""
        live.calls.add(threading.current_thread())
        jobs.calling.asked_to_stop = lambda: live.stop == "cancel" or live.closing or live.ended
        try:
            function, args, kwargs = unpack(packed)
            with (
                jobs.as_caller(live.caller, live.project_id),
                artifacts.working_for(live.project_id),
            ):
                result = function(*args, **kwargs)
                if isinstance(result, Iterator):
                    self._send_rows(live, number, result)
                else:
                    live.outgoing.put(("result", number, pack(result)))
        except Exception as error:
            live.outgoing.put(("error", number, pack_error(error)))
        finally:
            live.calls.discard(threading.current_thread())

    def _send_rows(self, live: _Live, number: int, rows: Iterator[Any]) -> None:
        """Send what a function yields in parts, the next one when the job asks for it."""
        wanted: queue.SimpleQueue[bool] = queue.SimpleQueue()
        live.row_streams[number] = wanted
        part: list[Any] = []
        try:
            for row in rows:
                if len(part) == ROWS:
                    live.outgoing.put(("rows", number, pack(part), False))
                    part = []
                    if not _next_part_wanted(live, wanted):
                        return
                part.append(row)
            live.outgoing.put(("rows", number, pack(part), True))
        finally:
            if isinstance(rows, Generator):
                rows.close()  # now, not when Python gets to it, because it may hold a database session

    # --- The end of a job ---

    def _end(self, live: _Live) -> None:
        """Tidy up after a process that is gone, and write down what became of the job. Works once."""
        with self._lock:
            if live.ended:
                return
            live.ended = True
        assert live.tree
        code = live.tree.process.returncode
        live.tree.kill()  # what it started may still run
        live.tree.forget()
        live.outgoing.put(None)
        # A call that is still saving something ends first, so that the last word is the state of the job.
        until = time.monotonic() + 2
        for call in list(live.calls):
            call.join(max(0.0, until - time.monotonic()))
        self._finish(live, *self._outcome(live, code))

    def _outcome(self, live: _Live, exit_code: int | None) -> tuple[JobState, dict[str, Any]]:
        last = live.last or ("",)
        if last[0] == "done":
            return JobState.SUCCEEDED, {"result": last[1]}
        if live.stop == "cancel":
            return JobState.CANCELLED, {}
        if live.closing and not live.kind.resumable:
            return _failed(_Interrupted(live.title))
        if last[0] == "failed":
            log.warning("%s failed with %s at %s", _name(live), last[1]["name"], last[2])
            error = bridge.unpack_error(last[1])
            if getattr(error, "detail", None) and getattr(error, "next_step", None):
                return _failed(error)
            return self._try_again(live, _Unexpected(live.title, last[1]["name"]))
        if live.stop == "pause":
            return JobState.PAUSED, {}
        if live.closing or last[0] == "stopped":  # or the user took a pause back a moment too late
            return JobState.QUEUED, {}
        if live.killed_for == "time":
            return _failed(_TooLong(live.title, live.kind.time_limit.total_seconds()))
        if live.killed_for == "silent":
            return self._try_again(live, _Silent(live.title))
        log.warning("The process of %s ended with code %s", _name(live), exit_code)
        return self._try_again(live, _Crashed(live.title, exit_code))

    def _try_again(
        self, live: _Live, error: jobs.JobFailedError
    ) -> tuple[JobState, dict[str, Any]]:
        with db.read_session() as session:
            failures = session.get_one(JobRow, live.job_id).failures + 1
        if failures > live.kind.retries:
            state, values = _failed(error)
            return state, {**values, "failures": failures}
        live.not_before = self._clock.now() + min(2.0**failures, 60.0)
        return JobState.QUEUED, {"failures": failures}

    def _finish(self, live: _Live, state: JobState, values: dict[str, Any]) -> None:
        now = self._clock.now()
        final = {
            "state": state,
            "seconds": live.before + now - live.since,
            **_shown(live.progress),
            **values,
        }
        if state in jobs.FINAL:
            final["finished_at"] = utc_now()
        with contextlib.suppress(OSError):
            disks.patiently(lambda: shutil.rmtree(live.folder), seconds=2)
        not_before = live.not_before
        with self._lock:
            live.ended = True
            live.final = final
        self._save_final(live)
        if state is JobState.QUEUED and not self._closing:
            with self._lock:
                self._queue[live.job_id] = (live.kind.name, not_before)
                self._lock.notify_all()

    def _save_final(self, live: _Live) -> None:
        """Save how a job ended. When that is not possible, for example on a full disk, keep it and try again."""
        assert live.final is not None
        try:
            jobs.change(live.job_id, [JobState.RUNNING], **live.final)
        except Exception as error:
            if live.is_saved:
                log.warning(
                    "The state of %s is not saved yet: %s", _name(live), type(error).__name__
                )
                live.is_saved = False
                self._tell(live)
            live.not_before = self._clock.now() + TRY_AGAIN
            if not self._closing:
                return
        self._forget(live)

    def _forget(self, live: _Live) -> None:
        with self._lock:
            self._live.pop(live.job_id, None)
            self._lock.notify_all()

    def _tell(self, live: _Live) -> None:
        state = live.final["state"] if live.final else JobState.RUNNING
        jobs.tell_about(live.job_id, live.kind.name, state, live.project_id)

    # --- After a restart ---

    def _pick_up(self) -> None:
        """Go on with the jobs of an earlier engine, or say why that is not possible."""
        query = sa.select(JobRow).where(JobRow.state.in_([JobState.RUNNING, JobState.QUEUED]))
        with db.read_session() as session:
            rows = list(session.scalars(query.order_by(JobRow.id)))
        for row in rows:
            was_running = row.state == JobState.RUNNING
            if was_running:
                process_tree.kill_leftovers(row.id)
            kind = jobs.find_kind(row.kind)
            interruptions = row.interruptions + was_running
            if kind is None:
                state, values = _failed(_NotInThisVersion(row.title))
            elif not was_running or (kind.resumable and interruptions <= MOST_INTERRUPTIONS):
                state, values = JobState.QUEUED, dict[str, Any]()
                if was_running and self._settings.interrupted_jobs == "ask":
                    state = JobState.PAUSED
                    values = _why(_CanGoOn(row.title, row.seconds - row.saved_seconds))
            else:
                state, values = _failed(_Interrupted(row.title))
            if state is JobState.FAILED:
                values["finished_at"] = utc_now()
            if was_running or state is JobState.FAILED:
                jobs.change(
                    row.id,
                    [JobState(row.state)],
                    state=state,
                    interruptions=interruptions,
                    **values,
                )
            if state is JobState.QUEUED:
                self._queue[row.id] = (row.kind, 0.0)


# --- Small helpers ------------------------------------------------------------------------------------------------


def _next_part_wanted(live: _Live, wanted: queue.SimpleQueue[bool]) -> bool:
    while not live.ended:
        with contextlib.suppress(queue.Empty):
            return wanted.get(timeout=1)
    return False


def _name(live: _Live) -> str:
    return f"the job {live.job_id} ({live.kind.name})"


def _shown(progress: Progress | None) -> dict[str, Any]:
    if progress is None:
        return {}
    return {"done": progress.done, "total": progress.total, "note": progress.note}


def _seconds_left(live: _Live, now: float) -> float | None:
    """Estimate from the speed since this start. None before there are 5 steps over 10 seconds."""
    if live.progress is None or live.progress.total is None or len(live.samples) < 5:
        return None
    (first, done_first), (last, done_last) = live.samples[0], live.samples[-1]
    if last - first < 10 or done_last <= done_first:
        return None
    each = (last - first) / (done_last - done_first)
    return max(0.0, (live.progress.total - done_last) * each - (now - last))


def _copy_log(live: _Live, stream: BinaryIO) -> None:
    """Pass on what the job prints and logs."""
    with contextlib.suppress(ValueError, OSError):
        for line in stream:
            log.info("[%s] %s", live.kind.name, line.decode(errors="replace").rstrip()[:2000])


def _failed(error: Any) -> tuple[JobState, dict[str, Any]]:
    return JobState.FAILED, _why(error)


def _why(error: Any) -> dict[str, Any]:
    return {
        "code": getattr(error, "code", "core.job_failed"),
        "reason": error.detail,
        "next_step": error.next_step,
    }


class _Interrupted(jobs.JobFailedError):
    code = "core.job_interrupted"

    def __init__(self, title: str) -> None:
        super().__init__(
            f"“{title}” stopped when the app or the computer was shut down, and cannot go on from there.",
            next_step="Start it again.",
        )


class _CanGoOn(jobs.JobFailedError):
    """Not a failure: the user decides whether the job goes on."""

    code = "core.job_interrupted"

    def __init__(self, title: str, lost: float) -> None:
        super().__init__(
            f"The app or the computer stopped while “{title}” worked. "
            f"{_about(lost)} of work since the last saved point are lost.",
            next_step="Let it go on from the last saved point, or stop it.",
        )


class _TooLong(jobs.JobFailedError):
    code = "core.job_too_long"

    def __init__(self, title: str, seconds: float) -> None:
        super().__init__(
            f"“{title}” took longer than its limit of {_hours(seconds)} and was stopped.",
            next_step="Start it again with less to do at once.",
        )


class _Silent(jobs.JobFailedError):
    code = "core.job_silent"

    def __init__(self, title: str) -> None:
        super().__init__(
            f"“{title}” stopped answering and was ended.",
            next_step="Start it again. If it happens again, create a diagnostics file for support.",
        )


class _Crashed(jobs.JobFailedError):
    code = "core.job_crashed"

    def __init__(self, title: str, exit_code: int | None) -> None:
        if exit_code == -9:
            super().__init__(
                f"The system ended “{title}”, most likely because the memory was full.",
                next_step="Close other programs, then start it again.",
            )
        else:
            super().__init__(
                f"“{title}” stopped without warning (code {exit_code}).",
                next_step="Start it again. If it happens again, create a diagnostics file for support.",
            )


class _Unexpected(jobs.JobFailedError):
    code = "core.job_error"

    def __init__(self, title: str, name: str) -> None:
        super().__init__(
            f"“{title}” stopped because of a mistake in the app ({name}).",
            next_step="Start it again. If it happens again, create a diagnostics file for support.",
        )


class _NotInThisVersion(jobs.JobFailedError):
    code = "core.job_kind_unknown"

    def __init__(self, title: str) -> None:
        super().__init__(
            f"The part of the app that does “{title}” is not in this version.",
            next_step="Update the app, then start it again.",
        )


def _about(seconds: float) -> str:
    if seconds >= 5400:
        return f"About {seconds / 3600:.0f} hours"
    if seconds >= 90:
        return f"About {seconds / 60:.0f} minutes"
    return "Less than 2 minutes"


def _hours(seconds: float) -> str:
    if seconds >= 3600:
        return f"{seconds / 3600:g} hours"
    return f"{seconds / 60:g} minutes" if seconds >= 60 else f"{seconds:g} seconds"
