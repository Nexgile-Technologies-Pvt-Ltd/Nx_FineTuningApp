"""The process of one job: `python -I -m nx_engine.core.job_process`. The engine starts it, see `job_runner.py`.

It gets its work through standard input and answers through standard output. Whatever the job itself prints goes to
standard error, so it cannot disturb the talk with the engine. When the engine is gone, the process ends itself.
"""

from __future__ import annotations

import collections
import faulthandler
import importlib
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

from . import artifacts, bridge, db, host, jobs, process_tree, registry
from .errors import NotAvailableError
from .job_pipe import Message, Progress, Start, receive, send
from .server import storage_of
from .workspace import Workspace

BEAT_EVERY = 0.5


class JobStopped(BaseException):
    """Ends the handler because the job was paused or cancelled. `except Exception` does not catch it."""


class NoDatabaseError(NotAvailableError):
    """A job tried to open the database."""

    code = "core.no_database_in_job"

    def __init__(self) -> None:
        super().__init__(
            "This part of the app tried to open the workspace database from a background job.",
            next_step="Developers: put this step in a function, and call it with `job.in_engine(...)`.",
        )


class Engine:
    """The other end of the pipe."""

    def __init__(self, to_engine: BinaryIO, from_engine: BinaryIO) -> None:
        self._out = to_engine
        self._in = from_engine
        self._lock = threading.Lock()
        self._answered = threading.Condition()
        self._answers: dict[int, collections.deque[Message]] = {}
        self._next = 0
        self.stop: str | None = None
        self.told = False
        self.progress: Progress | None = None
        self._last_sent: Progress | None = None

    def tell(self, *message: Any) -> None:
        with self._lock:
            send(self._out, message)

    def first_message(self) -> Start | None:
        """Wait for the work. A very quick user can cancel it before it gets here."""
        while (message := receive(self._in)) is not None and not isinstance(message, Start):
            self.stop = message[1]
        return message

    def listen(self) -> None:
        """Read everything that the engine sends. Runs in a thread of its own until the engine is gone."""
        while (message := receive(self._in)) is not None:
            if message[0] == "stop":
                self.stop = message[1]
                continue
            with self._answered:
                if message[1] in self._answers:
                    self._answers[message[1]].append(message)
                    self._answered.notify_all()
        process_tree.kill_children()
        os._exit(1)

    def beat(self) -> None:
        """Say again and again that this process lives, and how far the job is."""
        while True:
            self.send_progress()
            threading.Event().wait(BEAT_EVERY)

    def send_progress(self) -> None:
        now = self.progress
        self.tell("beat", now if now is not self._last_sent else None)
        self._last_sent = now

    def call(
        self, function: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        """Run a function in the engine and return its result."""
        self.stop_if_cancelled()
        packed = bridge.pack((function, args, kwargs))
        with self._answered:
            self._next += 1
            number = self._next
            self._answers[number] = collections.deque()
        self.tell("call", number, packed)
        answer = self._answer(number)
        if answer[0] == "rows":
            return self._rows(number, answer)
        del self._answers[number]
        self.stop_if_cancelled()
        if answer[0] == "error":
            raise bridge.unpack_error(answer[2])
        return bridge.unpack(answer[2])

    def _answer(self, number: int) -> Message:
        with self._answered:
            while not self._answers[number]:
                self._answered.wait()
            return self._answers[number].popleft()

    def _rows(self, number: int, answer: Message) -> Iterator[Any]:
        """Yield what a function in the engine yields. The engine sends the next part when this one is used up."""
        try:
            while True:
                if answer[0] == "error":
                    raise bridge.unpack_error(answer[2])
                yield from bridge.unpack(answer[2])
                if answer[3]:
                    return
                self.tell("more", number)
                answer = self._answer(number)
        finally:
            del self._answers[number]
            self.tell("enough", number)

    def stop_if_cancelled(self) -> None:
        # Only once, so that the `finally` blocks of the handler can still call the engine.
        if self.stop == "cancel" and not self.told:
            self.told = True
            raise JobStopped


class RunningJob:
    """What the handler gets. See `jobs.Running`."""

    def __init__(self, start: Start, engine: Engine) -> None:
        self.id = start.job_id
        self.project_id = start.project_id
        self.attempt = start.attempt
        self.checkpoint = start.checkpoint
        self.folder = start.folder
        self._engine = engine

    @property
    def stopping(self) -> bool:
        return self._engine.stop is not None

    def progress(self, done: int, total: int | None = None, note: str | None = None) -> None:
        self._engine.progress = Progress(done, total, note)
        self._engine.stop_if_cancelled()

    def save(self, checkpoint: Any) -> None:
        self._engine.send_progress()
        bridge.run_in_engine(save_checkpoint, self.id, jobs.plain(checkpoint, "checkpoint"))
        self.checkpoint = checkpoint
        if self._engine.stop is not None:
            self._engine.told = True
            raise JobStopped

    def in_engine[**Args, Result](
        self, function: Callable[Args, Result], *args: Args.args, **kwargs: Args.kwargs
    ) -> Result:
        return bridge.run_in_engine(function, *args, **kwargs)


def save_checkpoint(job_id: str, checkpoint: Any) -> None:
    """Runs in the engine."""
    jobs.runner().save_checkpoint(job_id, checkpoint)


# --- The core, as a job sees it ----------------------------------------------------------------------------------


class _HostOfJob(host.Host):
    """Knows the folders of the workspace, and nothing else."""

    def __init__(self, start: Start) -> None:
        super().__init__(start.settings, ())
        self._info = start.workspace

    @property
    def workspace(self) -> Workspace:
        return self._info


class _RegistryOfJob(registry.Registry):
    """Hands out stand-ins that pass every call on to the engine."""

    def _make(self, contract: type[Any]) -> Any:
        registry.module_of(contract)  # raises when this is not a contract
        methods = {name: _passed_on(contract, name) for name in _names_of(contract)}
        return type(f"{contract.__name__}InEngine", (), methods)()


def _names_of(contract: type[Any]) -> Iterator[str]:
    return (name for name in dir(contract) if not name.startswith("_"))


def _passed_on(contract: type[Any], name: str) -> Any:
    if isinstance(getattr(contract, name), property):
        return property(lambda _self: bridge.run_in_engine(_read, contract, name))

    def method(_self: object, *args: Any, **kwargs: Any) -> Any:
        return bridge.run_in_engine(
            _call,
            contract,
            name,
            tuple(_as_data(arg) for arg in args),
            {key: _as_data(arg) for key, arg in kwargs.items()},
        )

    method.__name__ = name
    return method


def _as_data(value: Any) -> Any:
    return list(value) if isinstance(value, Iterator) else value


def _call(
    contract: type[Any], name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Any:  # in the engine
    return getattr(registry.get(contract), name)(*args, **kwargs)


def _read(contract: type[Any], name: str) -> Any:  # in the engine
    return getattr(registry.get(contract), name)


def _prepare(start: Start, engine: Engine) -> None:
    """Make the calls of the core work in this process."""
    sys.path[:] = start.path
    bridge.connect(engine.call)
    db.use(None, reason=NoDatabaseError())
    host.use(_HostOfJob(start))
    store: artifacts.Store = artifacts.FolderStore(start.workspace.artifacts)
    if start.settings.server:
        store = storage_of(start.settings.server)
    is_server = start.settings.server is not None
    artifacts.open_store(store, start.folder, is_separate=is_server, project_id=start.project_id)
    artifacts.use_cipher(bridge.unpack(start.cipher))
    registry.use(_RegistryOfJob(start.enabled, allow_fakes=start.settings.allow_fakes))


# --- The process --------------------------------------------------------------------------------------------------


def _take_pipes() -> tuple[BinaryIO, BinaryIO]:
    """Keep the pipes to the engine for this file alone. `print()` goes to standard error from now on."""
    from_engine = os.fdopen(os.dup(0), "rb")
    to_engine = os.fdopen(os.dup(1), "wb")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    return to_engine, from_engine


def main() -> None:
    """Do the job."""
    engine = Engine(*_take_pipes())
    faulthandler.enable()
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s"
    )
    start = engine.first_message()
    if start is None:
        return
    threading.Thread(target=engine.listen, name="engine", daemon=True).start()
    threading.Thread(target=engine.beat, name="beat", daemon=True).start()
    try:
        _prepare(start, engine)
        importlib.import_module(start.module)
        kind = jobs.find_kind(start.kind)
        if kind is None:
            raise LookupError(f"{start.module} has no handler for `{start.kind}`")
        result = kind.run(RunningJob(start, engine), start.payload)
        last: Message = ("done", jobs.plain(result, "result"))
    except JobStopped:
        last = ("stopped",)
    except BaseException as error:
        last = ("failed", bridge.pack_error(error), _where(error))
    engine.send_progress()
    engine.tell(*last)
    sys.stderr.flush()
    # Without this, a thread or a library that the job left behind could keep the process alive.
    os._exit(0)


def _where(error: BaseException) -> str:
    """Say where an error happened. Its text may hold the content of a document, so it stays out of the log."""
    places = []
    trace = error.__traceback__
    while trace is not None:
        code = trace.tb_frame.f_code
        places.append(f"{Path(code.co_filename).name}:{trace.tb_lineno} in {code.co_name}")
        trace = trace.tb_next
    return " > ".join(places[-8:])


if __name__ == "__main__":
    # The file itself has the name `__main__` here. Functions that go through the pipe need their real name.
    from nx_engine.core.job_process import main as named

    named()
