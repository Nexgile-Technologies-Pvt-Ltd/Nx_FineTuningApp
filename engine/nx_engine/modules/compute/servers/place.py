"""Runs a worker on a GPU server or in a pod: send, start, follow, bring back, clean up.

    <folder of the app on the server>/
      packs/trainer/2026.12.1/     the training software
      models/<name>/               base models and teachers, kept for the next run
      runs/<run id>/               one run, the same files as in its folder here

Every step looks at what is there already. So it does not matter where the connection was
lost or the app was closed: the next look goes on from there. The worker is started once,
because the server keeps the key of each start.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path, PurePosixPath
from typing import Protocol

from nx_engine.contracts.compute import (
    ComputeError,
    Gpu,
    PackKind,
    RunState,
    TargetUnreachableError,
)
from nx_engine.contracts.security import SecurityError
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    BaseModelRef,
    ControlCommand,
    ExitCode,
    RunFolder,
    load_run_file,
    read_control,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs.archives import safe_relative
from nx_engine.modules.compute.packs.files import is_disk_full
from nx_engine.modules.compute.runs.code import worker_code
from nx_engine.modules.compute.runs.places import CACHE, CODE, LOG, Ending, Job, command_line
from nx_engine.modules.compute.servers.link import (
    Copy,
    Download,
    Link,
    RefusedError,
    ServerDiskFullError,
    Transfer,
    Upload,
    files_below,
)

log = logging.getLogger(__name__)

SENT = "sent.json"
"""Written when every file of the run has arrived."""
SPARE_BYTES = 2 * 1024**3
"""What has to stay free on the server for checkpoints and other programs (proposed)."""
_OURS = {SENT, "session.json", "exit.json", CODE, "control.json", "events.jsonl", LOG}
_SAME = {"run.yaml", "inputs.json"}
"""Files that the engine wrote here. They never come back from the server."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Pace:
    """How often to do things, in seconds. All proposed."""

    look_every: float = 1.0
    step: float = 1.0
    """How long a copy goes on before the worker or the user is looked at again."""
    first_wait: float = 2.0
    longest_wait: float = 60.0
    """Between two tries to connect. The wait doubles each time."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Others:
    """Programs of other people on a GPU."""

    words: str


class Access(Protocol):
    """One saved server or one pod, as a run needs it."""

    @property
    def name(self) -> str: ...

    @property
    def removes_runs(self) -> bool:
        """Whether nothing of a run stays on the server when it has ended."""
        ...

    @property
    def keeps_nothing(self) -> bool:
        """Its disk goes with it, as in a pod. So the software comes with each start, and each
        checkpoint comes back as soon as it is made."""
        ...

    def open(self) -> Link: ...

    def install(self, link: Link) -> Iterator[str]:
        """Bring the software of the run, in small steps that say what is done now. Only asked
        when `keeps_nothing`: on a saved server the user installs it."""
        ...

    def python(self, link: Link, kind: PackKind, version: str) -> str:
        """The Python of the pack, as a path from the folder of the app. Raises
        PackMissingError."""
        ...

    def free_gpu(self, link: Link) -> tuple[Gpu | None, Others | None]:
        """The GPU for a run, and who else uses it."""
        ...

    def begun(self, run_id: str) -> None:
        """From now on, files of this run can be on the server."""
        ...

    def settled(self, run_id: str, left: Mapping[str, int] | None) -> None:
        """The app has nothing more to do for this run there. `left` is what could not be
        removed, or None when the user wants to keep the files."""
        ...


class OnServer:
    """The place for runs on one server."""

    has_a_queue = False

    def __init__(
        self,
        access: Access,
        environment: Callable[[], Mapping[str, str]],
        *,
        pace: Pace | None = None,
        command: Callable[[str, Job, str], Sequence[str]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`command` replaces the worker, for tests. It gets the Python, the run and the
        folder of the run on the server."""
        self._access = access
        self._environment = environment
        self._pace = pace or Pace()
        self._command = command
        self._clock = clock

    def start(self, job: Job) -> RemoteWorker:
        return self._worker(job, new_id())

    def find(self, job: Job) -> RemoteWorker | None:
        """Only the server knows how the worker is, so this does not ask yet."""
        return self._worker(job, job.process) if job.process and job.is_there else None

    def bring_back(self, job: Job) -> RemoteWorker:
        """For a run that has ended here while the server could not be reached: end its
        worker, bring back what is there, and clean up."""
        return self._worker(job, job.process or "", only_bring_back=True)

    def _worker(self, job: Job, key: str, *, only_bring_back: bool = False) -> RemoteWorker:
        return RemoteWorker(
            self._access,
            job,
            key,
            environment=self._environment,
            pace=self._pace,
            command=self._command,
            clock=self._clock,
            only_bring_back=only_bring_back,
        )


class _Phase(Enum):
    ASKING = auto()
    """What is on the server already?"""
    INSTALLING = auto()
    SENDING = auto()
    FOLLOWING = auto()
    BRINGING = auto()
    OVER = auto()


class RemoteWorker:
    """Does one small step at each `is_running`. Not for several threads."""

    def __init__(
        self,
        access: Access,
        job: Job,
        key: str,
        *,
        environment: Callable[[], Mapping[str, str]],
        pace: Pace,
        command: Callable[[str, Job, str], Sequence[str]] | None,
        clock: Callable[[], float],
        only_bring_back: bool,
    ) -> None:
        self._access = access
        self._job = job
        self._key = key
        self._environment = environment
        self._pace = pace
        self._command = command
        self._clock = clock
        self._only_bring_back = only_bring_back
        self._here = RunFolder(job.run_dir)
        self._there = f"runs/{job.run_id}"
        self._model = ""
        self._teachers: list[str] = []
        self._gpu: Gpu | None = None
        self._link: Link | None = None
        self._has_begun = job.is_there
        self._phase = _Phase.ASKING
        self._copy: Transfer | None = None
        self._installation: Iterator[str] | None = None
        self._has_new_checkpoint = access.keeps_nothing
        self._is_leaving = False
        self._step: str | None = None
        self._ending: Ending | None = None
        self._code: int | None = None
        self._memory: int | None = None
        self._passed_on = b""
        """The command that the worker on the server has got."""
        self._next_look = 0.0
        self._next_try = 0.0
        self._wait = pace.first_wait
        self._problem: str | None = None

    # --- what the manager asks ---

    @property
    def key(self) -> str:
        return self._key

    @property
    def is_connected(self) -> bool:
        return self._link is not None

    @property
    def where(self) -> str:
        return self._access.name

    @property
    def step(self) -> str | None:
        return self._problem if self._link is None and self._problem else self._step

    @property
    def waiting(self) -> None:
        return None

    @property
    def ending(self) -> Ending | None:
        return self._ending

    @property
    def exit_code(self) -> int | None:
        return self._code

    @property
    def is_leaving(self) -> bool:
        """Kubernetes wants this pod to end. Its first program has told the worker to save."""
        return self._is_leaving

    @property
    def is_training(self) -> bool:
        """The worker was started. Before, nothing of the run can be lost."""
        return self._phase not in (_Phase.ASKING, _Phase.INSTALLING, _Phase.SENDING)

    def memory_bytes(self) -> int | None:
        return self._memory

    def is_running(self) -> bool:
        """One step. False when the worker has ended and its files are here."""
        if self._is_over:
            return False
        try:
            if self._link is None and not self._connect():
                return True
            self._go_on()
        except TargetUnreachableError as lost:
            self._lost(lost)
        except ServerDiskFullError as full:
            self._over(Ending(RunState.PAUSED, full.detail, full.next_step))
        except ComputeError as error:
            self._over(Ending(RunState.FAILED, error.detail, error.next_step))
        except OSError as error:
            if not is_disk_full(error):
                raise
            # The run goes on there. Its events wait until they fit on this disk.
            self._lost(ComputeError("The disk of this computer is full."))
        except BaseException:
            self.leave()
            raise
        return not self._is_over

    @property
    def _is_over(self) -> bool:
        return self._phase is _Phase.OVER

    def end(self) -> bool:
        """End the worker now. Its files come back with the next steps."""
        try:
            if self._link is None and not self._connect(now=True):
                return False
            assert self._link
            return bool(self._link.ask("end", folder=self._there)[0]["gone"])
        except ComputeError as error:
            if isinstance(error, TargetUnreachableError):
                self._lost(error)
            return False

    def leave(self) -> None:
        """Close the connection. The worker goes on."""
        if self._link is not None:
            self._link.close()
            self._link = None

    # --- the connection ---

    def _connect(self, *, now: bool = False) -> bool:
        if not now and self._clock() < self._next_try:
            return False
        try:
            self._link = self._access.open()
        except (ComputeError, SecurityError) as error:
            if not self._has_begun:
                # Nothing has begun, so nothing has to be waited for.
                self._over(Ending(RunState.PAUSED, error.detail, error.next_step))
                return False
            self._lost(error)
            return False
        self._wait, self._problem = self._pace.first_wait, None
        # What was sent and started is looked at again.
        if self._phase in (_Phase.INSTALLING, _Phase.SENDING, _Phase.FOLLOWING):
            self._phase, self._copy = _Phase.ASKING, None
        return True

    def _lost(self, error: ComputeError | SecurityError) -> None:
        self.leave()
        self._next_try = self._clock() + self._wait
        self._wait = min(self._wait * 2, self._pace.longest_wait)
        self._problem = f"{error.detail} The app tries again."

    # --- one step ---

    def _go_on(self) -> None:
        assert self._link
        if self._phase is _Phase.ASKING:
            self._ask(self._link)
        elif self._phase is _Phase.INSTALLING:
            self._install(self._link)
        elif self._phase is _Phase.SENDING:
            self._send(self._link)
        elif self._phase is _Phase.FOLLOWING:
            self._follow(self._link)
        elif self._phase is _Phase.BRINGING:
            self._bring(self._link)

    def _ask(self, link: Link) -> None:
        state = link.ask("look", folder=self._there, key=self._key, files={})[0]
        if self._only_bring_back:
            link.ask("end", folder=self._there)
            self._phase = _Phase.BRINGING
        elif state["known"]:
            self._phase = _Phase.FOLLOWING
        elif not self._stopped_before():
            self._prepare(link)

    def _prepare(self, link: Link) -> None:
        """Everything that can be known before the first byte is sent."""
        if not link.ask("end", folder=self._there)[0]["gone"]:
            raise ComputeError(
                "An older start of this run still works on the server, and it cannot be ended.",
                next_step="Restart the server. Then resume the run.",
            )
        self._gpu, others = self._access.free_gpu(link)
        if others is not None and not self._job.even_if_busy:
            self._over(
                Ending(
                    RunState.PAUSED,
                    f"Somebody else uses the GPU of {self._access.name}: {others.words}.",
                    "Wait until the GPU is free. “Resume” starts the run in any case.",
                    is_busy=True,
                )
            )
            return
        if self._access.keeps_nothing:
            self._installation, self._phase = self._access.install(link), _Phase.INSTALLING
        else:
            self._access.python(link, self._job.pack_kind, self._job.pack_version)
            self._begin_to_send(link)

    def _install(self, link: Link) -> None:
        assert self._installation
        if self._stopped_before():
            return
        self._step = next(self._installation, None)
        if self._step is None:
            self._installation = None
            self._begin_to_send(link)

    def _begin_to_send(self, link: Link) -> None:
        files = self._missing_models(link)
        there = link.files(self._there)
        if SENT not in there:
            files += self._run_files(there)
        size = sum(file.size for file in files)
        free = link.ask("disk")[0]["free"]
        if free < size + SPARE_BYTES:
            raise ServerDiskFullError(
                f"The disk of {self._access.name} is too full. {text(size + SPARE_BYTES)} is "
                f"needed, and {text(free)} is free."
            )
        self._has_begun = True
        self._access.begun(self._job.run_id)
        self._copy, self._phase = Upload(files), _Phase.SENDING

    def _missing_models(self, link: Link) -> list[Copy]:
        """The base model and the teachers. One that is both is sent once."""
        spec = load_run_file(self._here.run_file)
        self._model, missing = self._missing_model(link, spec.base_model, self._job.model_dir)
        sent = {self._model: missing}
        self._teachers = []
        for model, folder in zip(spec.teachers, self._job.teacher_dirs, strict=True):
            place, missing = self._missing_model(link, model, folder)
            self._teachers.append(place)
            sent.setdefault(place, missing)
        return [file for files in sent.values() for file in files]

    @staticmethod
    def _missing_model(link: Link, model: BaseModelRef, folder: Path) -> tuple[str, list[Copy]]:
        """Its folder on the server, and what is not in it yet."""
        name = f"{model.id}@{model.commit}"
        files = files_below(folder, "")
        shape = json.dumps([name, [(file.there, file.size) for file in files]])
        digest = hashlib.sha256(shape.encode()).hexdigest()[:12]
        place = f"models/{re.sub(r'[^A-Za-z0-9._-]+', '-', model.id)}-{digest}"
        there = link.files(place)
        return place, [
            Copy(here=file.here, there=f"{place}/{file.there}", size=file.size)
            for file in files
            if there.get(file.there) != file.size
        ]

    def _run_files(self, there: Mapping[str, int]) -> list[Copy]:
        code = self._job.run_dir / CODE
        if not code.is_file():
            code.write_bytes(worker_code(self._job.pack_kind))
        left_out = {"control.json", SENT, "session.json", "exit.json"}
        return [
            file
            for file in files_below(self._job.run_dir, self._there)
            if (name := PurePosixPath(file.there).relative_to(self._there)).parts[0] != CACHE
            and str(name) not in left_out
            and not name.name.endswith(".part")
            and there.get(str(name)) != file.size
        ]

    def _send(self, link: Link) -> None:
        assert self._copy
        if self._stopped_before():
            return
        self._step = f"Sending the model and the data to {self._access.name}: {self._copy.words}"
        if not self._copy.step(link, self._pace.step):
            return
        self._copy = None
        self._step = f"Starting the training software on {self._access.name}"
        link.write(f"{self._there}/{SENT}", b"{}")
        link.remove(f"{self._there}/control.json")
        root = link.hello.root
        run, cache = f"{root}/{self._there}", f"{root}/{self._there}/{CACHE}"
        python = self._access.python(link, self._job.pack_kind, self._job.pack_version)
        python = f"{root}/{python}"
        environment = dict(self._environment()) | {
            "HF_HOME": cache,
            "TORCH_HOME": cache,
            "XDG_CACHE_HOME": cache,
            # Libraries write copies of rows there too. They go with the run.
            "TMPDIR": cache,
            "PATH": f"{PurePosixPath(python).parent}:/usr/bin:/bin:/usr/sbin:/sbin",
        }
        if self._gpu is not None:
            environment["CUDA_VISIBLE_DEVICES"] = self._gpu.id
        link.write(f"{self._there}/{CACHE}/.keep", b"")
        try:
            link.ask(
                "start",
                folder=self._there,
                key=self._key,
                command=list(self._words(python, root, run)),
                environment=environment,
                log=LOG,
            )
        except RefusedError as refusal:
            if refusal.reason != "leaving":
                raise
            self._is_leaving = True
            self._over(None)
            return
        self._phase = _Phase.FOLLOWING

    def _words(self, python: str, root: str, run: str) -> Sequence[str]:
        if self._command is not None:
            return self._command(python, self._job, run)
        model, teachers = f"{root}/{self._model}", [f"{root}/{one}" for one in self._teachers]
        return command_line(python, f"{run}/{CODE}", run, model, teachers)

    def _stopped_before(self) -> bool:
        """The user can change their mind while files are sent."""
        command = read_control(self._here)
        if command is None:
            return False
        cancelled = command is ControlCommand.CANCEL
        if cancelled:
            assert self._link
            self._clean(self._link)
        self._over(Ending(RunState.CANCELLED if cancelled else RunState.PAUSED))
        return True

    def _follow(self, link: Link) -> None:
        self._step = None
        if self._copy is not None:
            self._bring_checkpoint(link, self._copy)
        if self._clock() < self._next_look:
            return
        self._next_look = self._clock() + self._pace.look_every
        command = self._here.control.read_bytes() if self._here.control.is_file() else b""
        if command and command != self._passed_on:
            link.write(f"{self._there}/control.json", command)
            self._passed_on = command
        grow = [self._here.events, self._job.run_dir / LOG]
        while True:
            sizes = {file.name: _size(file) for file in grow}
            state, data = link.ask("look", folder=self._there, key=self._key, files=sizes)
            for name, count in state["news"]:
                piece, data = data[:count], data[count:]
                if piece:
                    with (self._job.run_dir / name).open("ab") as file:
                        file.write(piece)
                    if self._access.keeps_nothing and b'"checkpoint"' in piece:
                        self._has_new_checkpoint = True
            if not any(count for _, count in state["news"]):
                break
        self._memory = state["memory"] or self._memory
        self._is_leaving = self._is_leaving or state["leaving"]
        if state["running"]:
            if self._has_new_checkpoint and self._copy is None:
                self._has_new_checkpoint = False
                self._copy = Download(self._new_checkpoints(link))
            return
        self._copy = None
        self._code = state["exit_code"]
        if state["restarted"]:
            self._over(Ending(RunState.QUEUED, f"{self._access.name} was restarted."))
        elif state["problem"]:
            raise ComputeError(
                f"The training software cannot be started on the server ({state['problem']}).",
                next_step="Open the server in Compute, and install the training software again.",
            )
        elif not state["known"]:
            raise ComputeError(
                f"Somebody removed the files of this run from {self._access.name}.",
                next_step="Resume the run. It goes on from the last checkpoint on this computer.",
            )
        else:
            self._phase = _Phase.BRINGING

    def _new_checkpoints(self, link: Link) -> list[Copy]:
        """The files of complete checkpoints that are not here yet."""
        files = [f for f in self._results(link) if self._here.checkpoints in f.here.parents]
        whole = {file.here.parent for file in files if file.here.name == CHECKPOINT_FILE}
        new = {folder for folder in whole if not (folder / CHECKPOINT_FILE).is_file()}
        return [file for file in files if new & set(file.here.parents)]

    def _bring_checkpoint(self, link: Link, copy: Transfer) -> None:
        """While the worker goes on. If this does not work, the next checkpoint may."""
        try:
            if copy.step(link, self._pace.step):
                self._copy = None
                self._forget_old_checkpoints(link)
        except TargetUnreachableError:
            raise
        except ComputeError as error:
            # Often because the worker has removed it for a newer one.
            log.info("A checkpoint could not be copied (%s)", error.code)
            self._copy, self._has_new_checkpoint = None, True

    # --- the end ---

    def _bring(self, link: Link) -> None:
        if self._copy is None:
            self._copy = Download(self._results(link))
        self._step = f"Bringing the result back from {self._access.name}: {self._copy.words}"
        if not self._copy.step(link, self._pace.step):
            return
        self._copy = None
        self._forget_old_checkpoints(link)
        # A paused run goes on there, with what is there.
        is_paused = self._code == ExitCode.PAUSED and not self._only_bring_back
        if self._access.removes_runs and not is_paused:
            self._clean(link)
        elif not is_paused:
            self._access.settled(self._job.run_id, None)
        self._over(None)

    def _results(self, link: Link) -> list[Copy]:
        """All that the worker made. The file that makes a checkpoint complete comes last."""
        found = []
        for name, size in link.files(self._there).items():
            try:
                # A name must not lead out of the folder of the run here.
                path = PurePosixPath(safe_relative(name))
            except ValueError:
                raise ComputeError(
                    "The server has files with names that this app does not accept."
                ) from None
            if path.parts[0] in (CACHE, "data") or name in _OURS | _SAME:
                continue
            if path.name.endswith((".part", ".new")):
                continue
            there = f"{self._there}/{name}"
            found.append(Copy(here=self._job.run_dir / path, there=there, size=size))
        return sorted(found, key=lambda file: (file.here.name == CHECKPOINT_FILE, file.there))

    def _forget_old_checkpoints(self, link: Link) -> None:
        """The worker keeps only the newest ones, so the others go here too."""
        there = {
            PurePosixPath(name).parts[:-1]
            for name in link.files(f"{self._there}/checkpoints")
            if name.endswith(CHECKPOINT_FILE)
        }
        if not there:
            return
        for file in self._here.checkpoints.rglob(CHECKPOINT_FILE):
            if file.parent.relative_to(self._here.checkpoints).parts not in there:
                shutil.rmtree(file.parent, ignore_errors=True)

    def _clean(self, link: Link) -> None:
        left = link.remove(self._there)
        self._access.settled(self._job.run_id, left)

    def _over(self, ending: Ending | None) -> None:
        self._ending, self._phase, self._step = ending, _Phase.OVER, None
        self.leave()


def _size(file: Path) -> int:
    try:
        return file.stat().st_size
    except FileNotFoundError:
        return 0
