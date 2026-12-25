"""Starts the backups of a team server on time, tries the newest one out each month, and says what is wrong with
the backups, the licence and the clock.

Both are jobs, so the screens show them, and a crash there does not stop the engine. Their processes are the only
ones besides the engine that open the database: one to read, the other to fill a schema of its own.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa

from . import db, events, host, jobs, licence
from .backup import BACKUP, LOSE_AT_MOST, RESTORE_WITHIN, TEST, BackupIncompleteError, make
from .backup_place import BackupDamagedError, BackupsOffError, Hold, Place
from .bridge import in_engine
from .errors import AppError, StorageError
from .jobs import FINAL, JobState
from .models import JobRow, ServerRow
from .restore import try_out
from .settings import ServerSettings
from .types import utc_now

log = logging.getLogger(__name__)

TICK = 30.0
TEST_EVERY = timedelta(days=30)
TEST_LATE = timedelta(days=35)
TRY_AGAIN = timedelta(days=1)
"""How long a test waits after one that could not run (proposed)."""
SHOW = 10
"""How many finished backups the list of jobs keeps (proposed)."""
KEEP_FAILED = timedelta(days=35)
TOPIC = "core.backup"
"""Data: `problems`, the codes of all that is wrong with the backups. Published when they change."""
LICENCE_TOPIC = "core.licence"
"""Data: `problems`, the codes of all that is wrong with the licence and the clock. Published when they change."""
NOTE_TIME = timedelta(minutes=10)
"""How often the server writes down how late it is."""


# --- The jobs -----------------------------------------------------------------------------------------------------


@in_engine
def _needs() -> tuple[ServerSettings, list[str]]:
    """Return what the process of a backup may know, and other jobs may not."""
    with db.read_session() as session:
        damaged = session.scalar(sa.select(ServerRow.damaged_pieces))
    return _settings(), damaged or []


@in_engine
def _found(damaged: list[str] | None) -> None:
    with db.session() as session:
        session.execute(sa.update(ServerRow).values(damaged_pieces=damaged))


def _settings() -> ServerSettings:
    server = host.current().server
    if server is None or server.backup is None:
        raise BackupsOffError
    return server


@jobs.handler(BACKUP, title="Back up the server", retries=1)
def back_up(job: jobs.Running, _payload: dict[str, Any]) -> dict[str, Any]:
    """Copy the database and the files, then remove what has expired."""
    server, damaged = _needs()
    place = Place(server, job.folder)
    made = make(server, place, progress=job.progress, distrust=damaged)
    removed = place.clean_up()
    if made.missing:
        raise BackupIncompleteError(made.missing)
    return {
        "backup_id": made.head.id,
        "snapshot_at": made.head.snapshot_at.isoformat(),
        "rows": made.head.rows,
        "files": made.head.files,
        "size": made.head.size,
        "new_pieces": made.written,
        "removed": removed.backups,
    }


@jobs.handler(TEST, title="Try out the newest backup")
def test_restore(job: jobs.Running, _payload: dict[str, Any]) -> dict[str, Any]:
    """Restore the newest backup beside the real data, and take it back."""
    server, _ = _needs()
    place = Place(server, job.folder)
    try:
        report = try_out(server, place, place.find("latest"), progress=job.progress)
    except BackupDamagedError as error:
        _found(list(error.pieces))
        raise
    _found(None)
    return report.as_json()


# --- What is wrong ---------------------------------------------------------------------------------------------------


class BackupLateError(StorageError):
    """More data than agreed would be lost now."""

    code = "core.backup_late"
    title = "The last backup is too old"

    def __init__(self, last: datetime | None) -> None:
        since = f"The last one is of {last:%Y-%m-%d %H:%M} UTC." if last else "There is none yet."
        super().__init__(
            f"There is no backup of the last {_hours(LOSE_AT_MOST)}. {since}",
            next_step="Look at the job “Back up the server”. It says what went wrong.",
        )


class BackupFailedError(StorageError):
    """The last try made no backup."""

    code = "core.backup_failed"
    title = "The last backup failed"


class BackupTestFailedError(StorageError):
    """The newest backup could not be restored."""

    code = "core.backup_test_failed"
    title = "The test of the newest backup failed"


class BackupTestLateError(StorageError):
    """Nobody knows whether the backups can be restored."""

    code = "core.backup_test_late"
    title = "No backup was tried out for a long time"

    def __init__(self) -> None:
        super().__init__(
            f"No backup was restored as a test in the last {TEST_LATE.days} days.",
            next_step="Start the job “Try out the newest backup”, and look at what it says.",
        )


class RestoreTooSlowError(StorageError):
    """A restore would take longer than agreed."""

    code = "core.restore_too_slow"
    title = "A restore would take too long"

    def __init__(self, seconds: float) -> None:
        super().__init__(
            f"The last test took {seconds / 3600:.1f} hours, and a restore has to be done within "
            f"{_hours(RESTORE_WITHIN)}.",
            next_step="Give the database and the server more processors, or a faster network to the backups.",
        )


class OnHoldError(StorageError):
    """The server was restored and waits for its admin."""

    code = "core.on_hold"
    status = 409
    title = "This server was restored and starts no work yet"

    def __init__(self) -> None:
        super().__init__(
            "Jobs, schedules and backups wait, because the old server could still be running and would do the "
            "same things twice.",
            next_step="Make sure that the old server is off. Then let this one start its work.",
        )


def _hours(time: timedelta) -> str:
    hours = time.total_seconds() / 3600
    return f"{hours:.0f} hours" if hours != 1 else "hour"


@dataclass(frozen=True, slots=True, kw_only=True)
class Status:
    """How the backups are."""

    is_on: bool
    on_hold_since: datetime | None = None
    restore: dict[str, Any] | None = None
    """The report of the restore that this server came from."""
    last_backup: jobs.Job | None = None
    """The newest one that is complete."""
    last_test: jobs.Job | None = None
    """The newest one that passed."""
    working: tuple[str, ...] = ()
    """The backups and tests that wait or run now."""
    problems: list[AppError] = field(default_factory=list)


@dataclass
class _History:
    """The jobs of one kind that matter."""

    newest: jobs.Job | None
    passed: jobs.Job | None
    ended: jobs.Job | None
    is_active: bool


def _history(kind: str) -> _History:
    # What ended before a restore says something about the backups of the old server.
    restored = sa.select(ServerRow.restored_at).scalar_subquery()
    counts = sa.or_(JobRow.finished_at.is_(None), restored.is_(None), JobRow.finished_at > restored)

    def newest(*states: JobState) -> jobs.Job | None:
        query = (
            sa.select(JobRow).where(JobRow.kind == kind, counts).order_by(JobRow.id.desc()).limit(1)
        )
        if states:
            query = query.where(JobRow.state.in_(states))
        with db.read_session() as session:
            row = session.scalar(query)
        return jobs.to_job(row) if row else None

    first = newest()
    ended = first if first and first.state in FINAL else newest(*FINAL)
    return _History(first, newest(JobState.SUCCEEDED), ended, bool(first and first != ended))


def status(now: datetime | None = None) -> Status:
    """Return how the backups are, and everything that somebody has to look at."""
    now = now or utc_now()
    with db.read_session() as session:
        row = session.scalars(sa.select(ServerRow)).one()
    server = host.current().server
    if server is None or server.backup is None:
        off: list[AppError] = [BackupsOffError()]
        if row.on_hold_since:
            off.insert(0, OnHoldError())
        return Status(
            is_on=False, on_hold_since=row.on_hold_since, restore=row.restore_report, problems=off
        )
    backups, tests = _history(BACKUP), _history(TEST)
    since = host.current().since or now
    problems: list[AppError] = []
    if row.on_hold_since:
        problems.append(OnHoldError())
    else:
        last = _snapshot_of(backups.passed)
        # A server that was off for a night gets the time for one backup before it complains.
        if now - max(last or row.created_at, since) > LOSE_AT_MOST:
            problems.append(BackupLateError(last))
        if failed := _failure(backups):
            problems.append(_as(BackupFailedError, failed))
        if failed := _failure(tests):
            problems.append(_as(BackupTestFailedError, failed))
        tested = tests.passed.finished_at if tests.passed else None
        if now - (tested or row.restored_at or row.created_at) > TEST_LATE:
            problems.append(BackupTestLateError())
        if tests.passed and tests.passed.result["seconds"] > RESTORE_WITHIN.total_seconds():
            problems.append(RestoreTooSlowError(tests.passed.result["seconds"]))
    return Status(
        is_on=True,
        on_hold_since=row.on_hold_since,
        restore=row.restore_report,
        last_backup=backups.passed,
        last_test=tests.passed,
        working=tuple(it.newest.id for it in (backups, tests) if it.is_active and it.newest),
        problems=problems,
    )


def _snapshot_of(job: jobs.Job | None) -> datetime | None:
    return datetime.fromisoformat(job.result["snapshot_at"]) if job else None


def _failure(history: _History) -> jobs.Job | None:
    ended = history.ended
    return ended if ended and ended.state is JobState.FAILED else None


def _as(kind: type[StorageError], job: jobs.Job) -> StorageError:
    return kind(job.reason or "It stopped.", next_step=job.next_step or "Start it again.")


# --- When --------------------------------------------------------------------------------------------------------------


class Watch:
    """A thread that starts the jobs and tells when something goes wrong. Only the engine has one."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="backups", daemon=True)
        self._told: dict[str, list[str]] = {TOPIC: [], LICENCE_TOPIC: []}
        self._noted: datetime | None = None

    def start(self) -> None:
        """Begin to watch."""
        self._thread.start()

    def stop(self) -> None:
        """End, before the workspace closes."""
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join()

    def wake(self) -> None:
        """Look now."""
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.look()
            except Exception:
                log.exception("The backups could not be looked at. The server tries again soon.")
            self._wake.wait(TICK)
            self._wake.clear()

    def look(self, now: datetime | None = None) -> None:
        """Start what is due, and tell when the list of problems has changed."""
        now = now or utc_now()
        found = status(now)
        if jobs.on_hold() and not found.on_hold_since:  # an admin said so with `--start-work`
            host.current().end_hold()
        if found.is_on and not found.on_hold_since:
            _start_due(now)
            _forget_old(now)
        self._tell(TOPIC, [it for it in found.problems if it.code != BackupsOffError.code])
        self._tell(LICENCE_TOPIC, licence.standing(now).problems)
        if self._noted is None or abs(now - self._noted) >= NOTE_TIME:
            licence.note_time(now)
            self._noted = now

    def _tell(self, topic: str, problems: list[AppError]) -> None:
        """Say once that something is wrong, and once that it is fine again."""
        codes, told = [problem.code for problem in problems], self._told[topic]
        if codes == told:
            return
        for problem in problems:
            if problem.code not in told:
                log.error("ALERT %s: %s %s", problem.code, problem.detail, problem.next_step)
                host.note(f"{topic}_alert", "alert", problem.code)
        if told and not codes:
            log.info("%s: everything is fine again", topic)
        self._told[topic] = codes
        events.publish(topic, {"problems": codes})


def _start_due(now: datetime) -> None:
    server = _settings()
    assert server.backup
    backups, tests = _history(BACKUP), _history(TEST)
    every = timedelta(minutes=server.backup.every_minutes)
    if not backups.is_active and (
        backups.newest is None or now - backups.newest.created_at >= every
    ):
        jobs.submit(BACKUP)
    if not tests.is_active and backups.passed and _test_is_due(tests, backups.passed, now):
        jobs.submit(TEST)


def _test_is_due(tests: _History, backup: jobs.Job, now: datetime) -> bool:
    last = tests.ended
    if last is None or last.finished_at is None:
        return True
    if last.state is JobState.SUCCEEDED:
        return now - last.finished_at >= TEST_EVERY
    if last.code == BackupDamagedError.code:  # The next backup writes the damaged parts again.
        return backup.created_at > last.finished_at
    return now - last.finished_at >= TRY_AGAIN


def _forget_old(now: datetime) -> None:
    """A backup every half hour would fill the list of jobs."""
    mine = JobRow.kind == BACKUP
    passed = sa.and_(mine, JobRow.state == JobState.SUCCEEDED)
    keep = sa.select(JobRow.id).where(passed).order_by(JobRow.id.desc()).limit(SHOW)
    old = sa.and_(mine, JobRow.state.in_(FINAL), JobRow.finished_at < now - KEEP_FAILED)
    with db.session() as session:
        kept = list(session.scalars(keep))
        if len(kept) == SHOW:
            session.execute(sa.delete(JobRow).where(passed, JobRow.id < kept[-1]))
        session.execute(sa.delete(JobRow).where(old, JobRow.id.not_in(kept)))


# --- For the routes ----------------------------------------------------------------------------------------------------


def start_now(kind: str) -> str:
    """Start a backup or a test, unless one is waiting or running, and return the ID of the job."""
    _settings()
    history = _history(kind)
    if history.is_active and history.newest:
        return history.newest.id
    return jobs.submit(kind)


def with_place[Result](work: Callable[[Place], Result]) -> Result:
    """Do something short in the place for backups."""
    scratch = host.workspace().temp / "backups"
    scratch.mkdir(parents=True, exist_ok=True)
    return work(Place(_settings(), scratch))


def hold(backup_id: str, reason: str) -> Hold:
    """Keep a backup until `let_go`, whatever its age."""
    return with_place(lambda place: place.hold(backup_id, reason))


def let_go(backup_id: str) -> None:
    """Let a backup expire like the others."""
    with_place(lambda place: place.let_go(backup_id))
