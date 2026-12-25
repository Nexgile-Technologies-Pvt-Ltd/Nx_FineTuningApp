"""Slow work, which goes on in the background and survives a restart.

Write a function at the top level of a module, and import that file in your `service.py`:

    from nx_engine.core import jobs

    @jobs.handler("sources.read", title="Read documents", resumable=True, retries=1)
    def read(job: jobs.Running, payload: dict[str, Any]) -> None:
        done = job.checkpoint or 0
        for number, document_id in enumerate(payload["documents"][done:], done + 1):
            text = parse(document_id)                    # runs in the process of the job
            job.in_engine(save_text, document_id, text)  # runs in the engine, where `db.session()` works
            job.progress(number, len(payload["documents"]))
            job.save(number)

Start it with `jobs.submit("sources.read", {"documents": ids}, project_id)`.

Each job runs in a process of its own, so a crash there never stops the engine. That process may not open the
database. `registry.get()`, `events.publish()` and `artifacts` work in it as they do in the engine.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session

from . import artifacts, db, events
from .bridge import in_engine
from .errors import AppError, ConflictError, NotFoundError, StorageError
from .ids import new_id
from .models import JobRow
from .types import Page, PageRequest, utc_now

log = logging.getLogger(__name__)

LARGEST = 1024 * 1024
"""The most that a payload, a checkpoint or a result may take. Put more into `core.artifacts`."""


class JobState(StrEnum):
    """Where a job is."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE = (JobState.QUEUED, JobState.RUNNING, JobState.PAUSED)
FINAL = (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)

Stop = Literal["pause", "cancel"]


@dataclass(frozen=True, slots=True)
class Job:
    """One piece of slow work, as it is now."""

    id: str
    kind: str
    title: str
    """In plain words, for example `Train Claims triage`."""
    state: JobState
    project_id: str | None
    screen_path: str | None
    """The screen that shows it."""
    payload: dict[str, Any]
    attempt: int
    done: int | None
    total: int | None
    note: str | None
    checkpoint: Any
    result: Any
    code: str | None
    reason: str | None
    """Why it failed, in plain words."""
    next_step: str | None
    seconds: float
    """How long it has worked. The time it waited, or the computer slept, does not count."""
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    changed_at: datetime
    can_pause: bool = False
    seconds_left: float | None = None
    """None as long as there is too little history to say."""
    stopping: Stop | None = None
    """What the job was asked to do, and has not done yet."""
    is_saved: bool = True
    """False when the last change could not be saved, for example because the disk is full."""


class JobNotFoundError(NotFoundError):
    """There is no such job."""

    code = "core.job_not_found"
    title = "This job does not exist"

    def __init__(self) -> None:
        super().__init__("This job is not in the workspace.", next_step="Load the list again.")


class JobStateError(ConflictError):
    """The job is in a state that does not allow this."""

    code = "core.job_state"
    title = "This job cannot do that now"


class JobFailedError(AppError):
    """Raise this in a handler to end the job with a reason that the user can act on. Any `AppError` works too."""

    code = "core.job_failed"
    title = "The work stopped"


# --- Kinds of jobs ----------------------------------------------------------------------------------------------


class Running(Protocol):
    """What a handler can do with its own job."""

    @property
    def id(self) -> str: ...

    @property
    def project_id(self) -> str | None: ...

    @property
    def attempt(self) -> int:
        """1 for the first start."""
        ...

    @property
    def checkpoint(self) -> Any:
        """What `save()` got last, also before a restart. None when there is nothing yet."""
        ...

    @property
    def folder(self) -> Path:
        """A folder for temporary files. It is deleted when the job ends, however it ends."""
        ...

    @property
    def stopping(self) -> bool:
        """True when the user paused or cancelled the job, or the app closes. Call `save()` soon."""
        ...

    def progress(self, done: int, total: int | None = None, note: str | None = None) -> None:
        """Say how far the job is. Call it as often as you like: the screens get two updates a second."""
        ...

    def save(self, checkpoint: Any) -> None:
        """Keep a point to go on from, as plain data. A resumable job stops here when it was asked to."""
        ...

    def in_engine[**Args, Result](
        self, function: Callable[Args, Result], *args: Args.args, **kwargs: Args.kwargs
    ) -> Result:
        """Run a top-level function inside the engine, where `db.session()` works. Keep it short."""
        ...


type Handler = Callable[[Running, dict[str, Any]], object]


@dataclass(frozen=True, slots=True)
class Kind:
    """How jobs of one kind run."""

    name: str
    title: str
    run: Handler
    resumable: bool
    retries: int
    time_limit: timedelta
    silent_limit: timedelta
    parallel: int
    on_end: Callable[[Job], None] | None


_kinds: dict[str, Kind] = {}


def handler(
    kind: str,
    *,
    title: str,
    resumable: bool = False,
    retries: int = 0,
    time_limit: timedelta = timedelta(hours=12),
    silent_limit: timedelta = timedelta(minutes=2),
    parallel: int = 1,
    on_end: Callable[[Job], None] | None = None,
) -> Callable[[Handler], Handler]:
    """Mark the function that does jobs of this kind, named `<module>.<what it does>`.

    - `resumable`: it can start again from its last `job.save()`. Such a job can be paused, and goes on after a
      restart. Without this, a restart ends the job as failed, and the user can start it again.
    - `retries`: how often to try again after a crash or an unexpected error. An `AppError` ends the job at once.
    - `time_limit`: the longest that one start may work, without the time that the computer slept.
    - `silent_limit`: end the process when it gives no sign of life for this long. That sign comes by itself, also
      during a long step. It is missing only when the process hangs as a whole.
    - `parallel`: how many jobs of this kind may run at once.
    - `on_end`: called in the engine when a job has succeeded, failed or was cancelled, in the same
      `db.session()` block that saves this.
    """

    def register(function: Handler) -> Handler:
        if "<" in function.__qualname__:
            raise TypeError(
                f"The handler of `{kind}` has to be written at the top level of a module"
            )
        before = _kinds.get(kind)
        if before and _name_of(before.run) != _name_of(function):
            raise ValueError(f"`{kind}` already has a handler: {_name_of(before.run)}")
        _kinds[kind] = Kind(
            name=kind,
            title=title,
            run=function,
            resumable=resumable,
            retries=retries,
            time_limit=time_limit,
            silent_limit=silent_limit,
            parallel=parallel,
            on_end=on_end,
        )
        return function

    return register


def _name_of(function: Handler) -> str:
    return f"{function.__module__}.{function.__qualname__}"


def find_kind(name: str) -> Kind | None:
    """Return how jobs of this kind run, or None when no enabled module knows it."""
    return _kinds.get(name)


# --- What the engine does with them ------------------------------------------------------------------------------


class Runner(Protocol):
    """Starts and watches the processes. See `job_runner.py`."""

    @property
    def is_held(self) -> bool:
        """Whether no job starts. See `on_hold`."""
        ...

    def added(self, job_id: str, kind: str) -> None: ...

    def stop(self, job_id: str, how: Stop) -> bool:
        """Ask a running job to stop. Returns False when it is not running."""
        ...

    def carry_on(self, job_id: str) -> bool:
        """Take back a pause that has not happened yet. Returns False when the job is not running."""
        ...

    def as_it_is(self, job: Job) -> Job:
        """Add what only the runner knows, such as the progress of this second."""
        ...

    def save_checkpoint(self, job_id: str, checkpoint: Any) -> None: ...

    def not_saved(self) -> list[str]:
        """Return the titles of jobs whose last state could not be saved yet."""
        ...


_runner: Runner | None = None


def use(runner: Runner | None) -> None:
    """Make this the runner of the open workspace. The host calls this."""
    global _runner
    _runner = runner


def runner() -> Runner:
    """Return the runner of the open workspace."""
    if _runner is None:
        db.current()  # says why no workspace is open
        raise AssertionError("a workspace is open without a job runner")
    return _runner


def on_hold() -> bool:
    """Say whether a team server was restored from a backup and waits until its admin confirms that the old one is
    off. No job starts until then. Send nothing outside either: the old server could still do the same."""
    return runner().is_held


def _nobody() -> str | None:
    return None


def _as_nobody(_caller: str | None, _project_id: str | None) -> AbstractContextManager[Any]:
    return nullcontext()


type ActAs = Callable[[str | None, str | None], AbstractContextManager[Any]]
"""Gets what `read` returned for the job, and the ID of its project."""

_who_calls: Callable[[], str | None] = _nobody
_as_caller: ActAs = _as_nobody


def use_caller(
    read: Callable[[], str | None] | None,
    act_as: ActAs | None = None,
) -> None:
    """Let each job remember who started it. `security` calls this when it starts.

    What `read` returns is saved with a new job. Whatever the job later does in the engine then runs inside
    `act_as(...)` with the same text and the project of the job. So the activity log names that person, and the
    job reaches no other project.
    """
    global _who_calls, _as_caller
    _who_calls = read or _nobody
    _as_caller = act_as or _as_nobody


def as_caller(caller: str | None, project_id: str | None = None) -> AbstractContextManager[Any]:
    """Act in the name of whoever started a job, and in its project."""
    return _as_caller(caller, project_id)


@in_engine
def submit(
    kind: str,
    payload: Mapping[str, object] | None = None,
    project_id: str | None = None,
    *,
    title: str | None = None,
    key: str | None = None,
    screen_path: str | None = None,
    files: Sequence[str] = (),
) -> str:
    """Put a job in the queue and return its ID. Inside a `db.session()` block it starts once the block is saved.

    - `title`: what the user sees, such as `Train Claims triage`. Without it, the title of the kind.
    - `key`: a value that belongs to one click, such as an ID that the screen made. A second call with the same
      key adds nothing and returns the first job, whatever became of it.
    - `files`: digests that the job needs. They stay in `core.artifacts` until the job has ended.
    """
    known = _kinds.get(kind)
    if known is None:
        raise LookupError(
            f"No handler for `{kind}`. Is it marked with `@jobs.handler`, and does `service.py` import that file?"
        )
    row = JobRow(
        id=new_id(),
        kind=kind,
        title=title or known.title,
        project_id=project_id,
        screen_path=screen_path,
        payload=plain(dict(payload or {}), "payload"),
        key=key,
        caller=_who_calls(),
        state=JobState.QUEUED,
        attempt=0,
        interruptions=0,
        failures=0,
        seconds=0.0,
        created_at=(now := utc_now()),
        changed_at=now,
    )
    try:
        with db.session() as session:
            if key and (first := _with_key(session, kind, key)):
                return first
            session.add(row)
            session.flush()
            for digest in files:
                artifacts.use(digest, FILE_USER, row.id, label=row.title, project_id=row.project_id)
            tell(row)
            db.after_commit(lambda: runner().added(row.id, kind))
    except sa.exc.IntegrityError:
        # On PostgreSQL two transactions can add the same key at once. The second one ends up here.
        with db.read_session() as session:
            if key and (first := _with_key(session, kind, key)):
                return first
        raise
    return row.id


FILE_USER = "core.job"
"""How `core.artifacts` names a job that needs a file."""


def _with_key(session: Session, kind: str, key: str) -> str | None:
    found = session.execute(sa.select(JobRow.id, JobRow.kind).where(JobRow.key == key)).first()
    if found is None:
        return None
    if found.kind != kind:
        raise ValueError(f"The key of a `{found.kind}` job was used again for `{kind}`")
    return str(found.id)


def plain(value: Any, what: str) -> Any:
    """Return a copy as plain data, so that nobody can change it later. Raises when it is too large."""
    text = json.dumps(value)
    if len(text) > LARGEST:
        raise ValueError(
            f"The {what} of a job is larger than {LARGEST} bytes. Put it into `core.artifacts` and send the digest."
        )
    return json.loads(text)


@in_engine
def get(job_id: str) -> Job:
    """Return a job. Raises `JobNotFoundError`."""
    with db.read_session() as session:
        row = session.get(JobRow, job_id)
    if row is None:
        raise JobNotFoundError
    return runner().as_it_is(to_job(row))


@in_engine
def find(
    page: PageRequest,
    *,
    states: Sequence[JobState] = (),
    project_id: str | None = None,
    kind: str | None = None,
) -> Page[Job]:
    """Return jobs, the newest first."""
    query = sa.select(JobRow)
    if states:
        query = query.where(JobRow.state.in_(states))
    if project_id:
        query = query.where(JobRow.project_id == project_id)
    if kind:
        query = query.where(JobRow.kind == kind)
    with db.read_session() as session:
        rows = db.paginate(session, query, page, key=JobRow.id, newest_first=True)
    return Page[Any](
        items=[runner().as_it_is(to_job(row)) for row in rows.items], next_cursor=rows.next_cursor
    )


@in_engine
def pause(job_id: str) -> Job:
    """Stop a job so that it can go on later. A running job stops at its next `save()`."""

    def step(job: Job) -> bool:
        if job.state in FINAL:
            raise _over(job)
        if job.state is JobState.QUEUED:
            return change(job_id, [JobState.QUEUED], state=JobState.PAUSED)
        if job.state is JobState.RUNNING:
            if not job.can_pause:
                raise JobStateError(
                    f"“{job.title}” cannot be paused, because it could not go on from the same place.",
                    next_step="Let it finish, or cancel it and start it again later.",
                    code="core.job_cannot_pause",
                )
            return runner().stop(job_id, "pause")
        return True

    return _until_done(job_id, step)


@in_engine
def resume(job_id: str) -> Job:
    """Let a paused job go on."""

    def step(job: Job) -> bool:
        if job.state in FINAL:
            raise _over(job)
        if job.state is JobState.PAUSED:
            return _put_back(job, [JobState.PAUSED], code=None, reason=None, next_step=None)
        return job.state is JobState.QUEUED or runner().carry_on(job_id)

    return _until_done(job_id, step)


@in_engine
def cancel(job_id: str) -> Job:
    """Stop a job for good. A running one gets a few seconds to tidy up. An ended one stays as it is."""

    def step(job: Job) -> bool:
        if job.state in FINAL:
            return True
        if job.state is JobState.RUNNING:
            return runner().stop(job_id, "cancel")
        waiting = [JobState.QUEUED, JobState.PAUSED]
        return change(job_id, waiting, state=JobState.CANCELLED, finished_at=utc_now())

    return _until_done(job_id, step)


@in_engine
def start_again(job_id: str) -> Job:
    """Put a failed or cancelled job back in the queue. A resumable one goes on from its last checkpoint."""

    def step(job: Job) -> bool:
        kind = _kinds.get(job.kind)
        if kind is None:
            raise JobStateError(
                f"The part of the app that does “{job.title}” is not in this version.",
                next_step="Update the app, then try again.",
                code="core.job_kind_unknown",
            )
        if job.state is JobState.SUCCEEDED:
            raise _over(job)
        if job.state in ACTIVE:  # a second click
            return True
        fresh: dict[str, Any] = {
            "interruptions": 0,
            "failures": 0,
            "code": None,
            "reason": None,
            "next_step": None,
            "finished_at": None,
            "caller": _who_calls(),
        }
        if not kind.resumable:
            fresh.update(checkpoint=None, done=None, total=None, note=None)
        return _put_back(job, [JobState.FAILED, JobState.CANCELLED], **fresh)

    return _until_done(job_id, step)


def _put_back(job: Job, only_from: Sequence[JobState], **values: Any) -> bool:
    with db.session():
        changed = change(job.id, only_from, state=JobState.QUEUED, **values)
        if changed:
            db.after_commit(lambda: runner().added(job.id, job.kind))
    return changed


def _until_done(job_id: str, step: Callable[[Job], bool]) -> Job:
    """Take a step, and take it again when the job was just changing from one state to the next."""
    until = time.monotonic() + 5
    while not step(get(job_id)):
        if time.monotonic() > until:
            raise JobStateError("This job is just ending.", next_step="Try again in a moment.")
        time.sleep(0.02)
    return get(job_id)


def asked_to_stop() -> bool:
    """Say whether the job that this function works for was cancelled.

    For a function that a job runs with `in_engine` and that takes long, such as a download.
    """
    return calling.asked_to_stop()


class _Calling(threading.local):
    asked_to_stop: Callable[[], bool] = staticmethod(lambda: False)


calling = _Calling()
"""The job that this thread of the engine works for. The runner sets it."""


def _over(job: Job) -> JobStateError:
    return JobStateError(
        f"“{job.title}” has already ended.",
        next_step="Start it again if you need it once more.",
        code="core.job_ended",
    )


def wait(job_id: str, seconds: float = 60) -> Job:
    """Wait until a job has ended. For tests."""
    until = time.monotonic() + seconds
    while (job := get(job_id)).state not in FINAL:
        if time.monotonic() > until:
            raise TimeoutError(f"The job {job.title} is still {job.state} after {seconds} seconds")
        time.sleep(0.02)
    return job


# --- The table ---------------------------------------------------------------------------------------------------


def change(job_id: str, only_from: Sequence[JobState], **values: Any) -> bool:
    """Change a job, and tell the screens. Returns False when it is in another state by now."""
    with db.session() as session:
        row = session.get(JobRow, job_id, with_for_update=True)
        if row is None or row.state not in only_from:
            return False
        for name, value in values.items():
            setattr(row, name, value)
        row.changed_at = utc_now()
        if row.state in FINAL:
            artifacts.release(FILE_USER, job_id)
            session.flush()
            _tell_owner(row)
        tell(row)
    return True


def _tell_owner(row: JobRow) -> None:
    kind = _kinds.get(row.kind)
    if kind and kind.on_end:
        try:
            with db.session():
                kind.on_end(to_job(row))
        except StorageError:
            raise  # nothing can be saved now, so the runner tries all of it again later
        except Exception:
            log.exception("`on_end` of `%s` failed. The job ends without it.", row.kind)


def tell(row: JobRow) -> None:
    """Tell the screens that a job has changed."""
    tell_about(row.id, row.kind, row.state, row.project_id)


def tell_about(job_id: str, kind: str, state: str, project_id: str | None) -> None:
    """Publish `jobs.changed`."""
    data = {"id": job_id, "kind": kind, "state": state, "project_id": project_id}
    events.publish("jobs.changed", data)


def to_job(row: JobRow) -> Job:
    """Turn a row into what the other modules see."""
    kind = _kinds.get(row.kind)
    return Job(
        id=row.id,
        kind=row.kind,
        title=row.title,
        state=JobState(row.state),
        project_id=row.project_id,
        screen_path=row.screen_path,
        payload=row.payload,
        attempt=row.attempt,
        done=row.done,
        total=row.total,
        note=row.note,
        checkpoint=row.checkpoint,
        result=row.result,
        code=row.code,
        reason=row.reason,
        next_step=row.next_step,
        seconds=row.seconds,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        changed_at=row.changed_at,
        can_pause=kind is not None and kind.resumable,
    )


__all__ = [
    "Job",
    "JobFailedError",
    "JobNotFoundError",
    "JobState",
    "JobStateError",
    "Kind",
    "Running",
    "asked_to_stop",
    "cancel",
    "find",
    "get",
    "handler",
    "pause",
    "resume",
    "start_again",
    "submit",
    "wait",
]
