"""What the console knows, and what it can do (ADM-6).

There is one for the engine, and it does not belong to a workspace: it also answers when the
database cannot be opened, because then it is needed most.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Final

from nx_engine import __version__
from nx_engine.contracts.security import (
    THE_APP,
    AuditCategory,
    AuditEntry,
    AuditFilter,
    AuditResult,
    SecurityError,
)
from nx_engine.core import backup, backup_watch, disks, host, jobs
from nx_engine.core import workspace as files
from nx_engine.core.errors import AppError
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.modules.security.console.capacity import Gpus
from nx_engine.modules.security.console.checks import all_checks
from nx_engine.modules.security.console.tasks import (
    BACKUP_TESTED,
    CHECK_LOG,
    LOG_CHECKED,
    TEST_BACKUP,
    NoBackupError,
)
from nx_engine.modules.security.console.views import (
    ActionName,
    ConsoleBackups,
    ConsoleCapacity,
    ConsoleEntry,
    ConsoleJob,
    ConsolePart,
    ConsoleState,
    ConsoleView,
)
from nx_engine.modules.security.console.watch import EVERY, Answer, Part, PartState, Watch
from nx_engine.modules.security.identity import who

if TYPE_CHECKING:
    from nx_engine.modules.security.service import SecurityService

_log = logging.getLogger(__name__)

ASKED: Final = "security.console_parts_asked"
EVERYBODY_OUT: Final = "security.console_everybody_signed_out"
STOPPED: Final = "security.part_stopped_working"
WORKS_AGAIN: Final = "security.part_works_again"
_OF_THE_CONSOLE: Final = "security.console_"
_SHOWN: Final = 10

_JOB_OF: Final[Mapping[ActionName, tuple[str, str]]] = {
    "check_log": (CHECK_LOG, LOG_CHECKED),
    "test_backup": (TEST_BACKUP, BACKUP_TESTED),
}


def _jobs_here() -> Mapping[ActionName, tuple[str, str]]:
    """A team server tests its backups with a job of the core."""
    if host.current().is_server:
        return {**_JOB_OF, "test_backup": (backup.TEST, BACKUP_TESTED)}
    return _JOB_OF


class Console:
    def __init__(self) -> None:
        self.gpus = Gpus()
        self.started_at = utc_now()
        self._start = threading.Lock()
        self._write = threading.Lock()
        self.watch = Watch(all_checks(_security, self.gpus), tell=_tell, after=self.write_down)

    # -- what there is to see ---------------------------------------------------- #

    def everything(self) -> ConsoleView:
        self.watch.ask_if_old()
        return ConsoleView(
            **dict(self.state()),
            running=_if_it_works(self.working) or [],
            latest=_if_it_works(self.latest) or [],
        )

    def state(self) -> ConsoleState:
        engine, capacity = host.current(), self.gpus.capacity
        return ConsoleState(
            now=utc_now(),
            ask_every_seconds=int(EVERY),
            version=__version__,
            is_server=engine.is_server,
            people_sign_in=engine.mode == "server",
            started_at=self.started_at,
            parts=[ConsolePart.of(part) for part in self.watch.parts()],
            capacity=ConsoleCapacity.of(capacity) if capacity else None,
            backups=_if_it_works(self.backups),
        )

    def write_down(self) -> None:
        """For the command, which also works when nobody can reach or open the console."""
        file = state_file(host.packs_dir().parent)
        part = file.with_suffix(".part")
        with self._write:  # two screens may ask at the same time
            part.write_text(self.state().model_dump_json(), "utf-8")
            disks.replace(part, file)

    def backups(self) -> ConsoleBackups:
        if host.current().is_server:
            return _of_the_server(backup_watch.status())
        found = files.list_backups(host.workspace())
        if not found:
            return _none("There is no copy yet. The app makes one each day.", None)
        tested = _last(BACKUP_TESTED)
        return ConsoleBackups(
            count=len(found),
            last_at=found[0].made_at,
            last_size_bytes=found[0].size,
            tested_at=tested.at if tested else None,
            test_was_good=tested.result is AuditResult.SUCCEEDED if tested else None,
            says="The copies hold the database, and not the stored files. They are on the same disk.",
            next_step="Copy the folder of the workspace to another disk from time to time.",
        )

    def working(self) -> list[ConsoleJob]:
        found: list[ConsoleJob] = []
        for action, (kind, _) in _jobs_here().items():
            page = jobs.find(PageRequest(limit=1), states=jobs.ACTIVE, kind=kind)
            found += [
                ConsoleJob(
                    action=action,
                    job_id=job.id,
                    started_at=job.created_at,
                    started_by=str(job.payload.get("by", "")),
                )
                for job in page.items
            ]
        return found

    def latest(self) -> list[ConsoleEntry]:
        """What admins did here last, so that a second one sees it."""
        wanted = AuditFilter(text=_OF_THE_CONSOLE)
        found = _security().audit.search(wanted, cursor=None, limit=_SHOWN).entries
        return [
            ConsoleEntry(at=it.at, by=it.actor.name, action=it.action, result=it.result)
            for it in found
        ]

    # -- what an admin can do ---------------------------------------------------- #

    def ask_now(self) -> list[Part]:
        _security().audit.record(ASKED, "console", "console", category=AuditCategory.SECURITY)
        self.watch.ask()
        return self.watch.parts()

    def run(self, action: ActionName) -> ConsoleJob:
        """Start a long action. When it runs already, return that one and start nothing."""
        kind, entry = _jobs_here()[action]
        with self._start:
            if running := next((it for it in self.working() if it.action == action), None):
                return running
            if action == "test_backup" and not self.backups().last_at:
                raise NoBackupError("There is no copy of the database that the app could test.")
            by = who.current().name
            # First the entry, then the job: without the log nothing happens.
            _security().audit.record(
                entry, "console", "console",
                category=AuditCategory.SECURITY, result=AuditResult.STARTED,
            )  # fmt: skip
            job_id = jobs.submit(kind, {"by": by})
        return ConsoleJob(action=action, job_id=job_id, started_at=utc_now(), started_by=by)

    def sign_everybody_out(self) -> int:
        """Everybody but the person who asks for it."""
        caller = who.caller()
        if caller is None or caller.session_id is None:
            raise who.SignInNeededError("Everybody here works without signing in.")
        return _security().identity.sessions.end_others(caller.session_id, EVERYBODY_OUT)


def state_file(data_folder: Path) -> Path:
    return data_folder / "console.json"


def _if_it_works[T](ask: Callable[[], T]) -> T | None:
    """The state of the part itself says what is wrong."""
    try:
        return ask()
    except (AppError, SecurityError):
        return None


def _security() -> SecurityService:
    from nx_engine.modules.security.service import for_workspace

    return for_workspace()


def _of_the_server(status: backup_watch.Status) -> ConsoleBackups:
    """The core makes them, watches them and restores one each month as a test (E02.3)."""
    last, tested, problems = status.last_backup, status.last_test, status.problems
    test_failed = any(isinstance(it, backup_watch.BackupTestFailedError) for it in problems)
    return ConsoleBackups(
        count=None if last else 0,
        last_at=last.result["snapshot_at"] if last else None,
        last_size_bytes=last.result["size"] if last else None,
        tested_at=tested.finished_at if tested else None,
        test_was_good=not test_failed if tested or test_failed else None,
        says=problems[0].detail
        if problems
        else "The copies hold the database and the stored files, encrypted, in a place of their own.",
        next_step=problems[0].next_step if problems else None,
    )


def _none(says: str, next_step: str | None) -> ConsoleBackups:
    return ConsoleBackups(
        count=0, last_at=None, last_size_bytes=None, tested_at=None, test_was_good=None,
        says=says, next_step=next_step,
    )  # fmt: skip


def _last(action: str) -> AuditEntry | None:
    """The last result of this action."""
    wanted = AuditFilter(action=action, results=(AuditResult.SUCCEEDED, AuditResult.FAILED))
    found = _security().audit.search(wanted, cursor=None, limit=1).entries
    return found[0] if found else None


def _tell(part: Part, answer: Answer) -> None:
    """The app itself writes this down, for the time after a restart and for the SIEM."""
    works = answer.state not in (PartState.BROKEN, PartState.NO_ANSWER)
    try:
        _security().audit.record(
            WORKS_AGAIN if works else STOPPED, "part", part.check.id, {"state": answer.state.value},
            category=AuditCategory.SYSTEM,
            result=AuditResult.SUCCEEDED if works else AuditResult.FAILED,
            actor=THE_APP,
        )  # fmt: skip
    except (AppError, SecurityError) as error:
        _log.warning("%s: %s. The activity log could not be written.", part.check.id, error)


_lock = threading.Lock()
_console: Console | None = None


def console() -> Console:
    global _console
    with _lock:
        if _console is None:
            _console = Console()
        return _console


def start() -> None:
    """The server asks all the time. The desktop app asks while the console is open."""
    forget()
    if host.current().is_server:
        console().watch.start()


def forget() -> None:
    """The next workspace has a console of its own."""
    global _console
    with _lock:
        old, _console = _console, None
    if old:
        old.watch.stop()
