"""What every kind of model server has in common, whether llama.cpp or vLLM."""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.compute import Compute, ComputeError, Gpu, PackKind, PackProgram
from nx_engine.contracts.serving import Engine, ServingError, StartFailedError
from nx_engine.modules.serving.conversion import (
    AdapterSource,
    CancelledError,
    Precision,
    Reads,
    tail,
)
from nx_engine.modules.serving.door import Upstream

log = logging.getLogger(__name__)

LOADING_SECONDS = 30 * 60.0
"""A large model from a slow disk needs minutes. After this the server hangs (proposed)."""
LOGS_KEPT = 10
PORTS_TRIED = 5
HEALTH_EVERY = 5.0
DEAF_SECONDS = 60.0
"""A server that did not answer for so long is ended and started again (proposed)."""


@dataclass(frozen=True, slots=True)
class LoadedAdapter:
    digest: str
    """Of the weights that the registry has checked. The door chooses it by this."""
    path: Path
    size_bytes: int
    rank: int = 0
    sha256: str | None = None
    """Of the file that this app made from it, if it made one."""


@dataclass(frozen=True, slots=True)
class LoadedModel:
    path: Path
    size_bytes: int
    reads: Reads | None = None
    """What its server has to make of a short chat."""
    sha256: str | None = None
    """Of the file that this app made, if it made one."""
    made_with: str | None = None
    """The tool behind that file, with its version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Load:
    """One model with its adapters, ready to be loaded. Every file in it was checked."""

    model: LoadedModel
    adapters: tuple[LoadedAdapter, ...] = ()
    context_tokens: int
    """For each request."""
    slots: int
    """Requests that are answered at the same time."""
    cache_bytes: int
    """For the context of all these requests together."""
    on_gpu: bool
    only_on: Gpu | None = None
    """For a copy: this GPU and no other. Without it, the one that the user has chosen."""


class Processes(Protocol):
    """Notes which servers run, so that the next start of the app can end a forgotten one."""

    def add(self, key: str) -> None: ...

    def remove(self, key: str) -> None: ...


type IsCancelled = Callable[[], bool]
type Client = Callable[[], httpx.Client]
type Weights = Callable[[], AbstractContextManager[LocalModel]]
"""Opens the folder with the safetensors files of a model."""


class RunningServer:
    """A server that has answered at least once."""

    def __init__(
        self,
        program: PackProgram,
        upstream: Upstream,
        adapters: frozenset[str],
        client: Client,
        why: Callable[[], ServingError],
        forget: Callable[[], None],
    ) -> None:
        self.upstream = upstream
        self.upstream.adapters = adapters
        self.why = why
        """Why it ended, from its exit code and its log."""
        self.load_adapter: Callable[[LoadedAdapter], bool] | None = None
        """See `add`. An engine sets this when its server can do it."""
        self._program = program
        self._client = client
        self._forget = forget

    @property
    def adapters(self) -> frozenset[str]:
        return self.upstream.adapters or frozenset()

    def add(self, adapter: LoadedAdapter) -> bool:
        """Load one more adapter while the server runs. False when that needs a new server.
        Raises ServingError when the adapter does not fit its model."""
        if self.load_adapter is None or not self.load_adapter(adapter):
            return False
        self.upstream.adapters = self.adapters | {adapter.digest}
        return True

    def is_running(self) -> bool:
        return self._program.is_running()

    def is_healthy(self, timeout: float = 5.0) -> bool:
        return answers(self._client, f"{self.upstream.base_url}/health", timeout)

    def knows_our_key(self) -> bool:
        """False when another program answers at this port."""
        headers = {"Authorization": f"Bearer {self.upstream.key}"}
        return answers(self._client, f"{self.upstream.base_url}/v1/models", 5.0, headers)

    def end(self) -> None:
        if self._program.end():
            self._forget()
        else:
            log.warning("A model server did not end. The next start of the app tries again.")


@dataclass(slots=True)
class Health:
    """Looks at a server every few seconds."""

    last_good: float = field(default_factory=time.monotonic)
    last_look: float = field(default_factory=time.monotonic)

    def is_good(self, server: RunningServer) -> bool:
        if not server.is_running():
            return False
        now = time.monotonic()
        if now - self.last_look >= HEALTH_EVERY:
            self.last_look = now
            if server.is_healthy():
                self.last_good = time.monotonic()
        return now - self.last_good < DEAF_SECONDS


class ServerEngine(Protocol):
    """The one interface to llama.cpp and vLLM. Each method takes as long as it needs."""

    engine: Engine
    adds_adapters: bool
    """Its server takes a new adapter while it runs, into memory that it has already."""

    def prepare_model(
        self, digest: str, weights: Weights, precision: Precision, is_cancelled: IsCancelled
    ) -> LoadedModel: ...

    def prepare_adapter(
        self, source: AdapterSource, base: Weights, is_cancelled: IsCancelled
    ) -> LoadedAdapter: ...

    def let_go(self, prepared: Sequence[LoadedModel | LoadedAdapter]) -> None:
        """No server uses these any more. Each one is there as often as it was prepared."""
        ...

    def start(self, load: Load, is_cancelled: IsCancelled) -> RunningServer:
        """Return when it answers. Raises CancelledError, or StartFailedError with a reason."""
        ...


class Launcher:
    """Starts a program of a pack as a server, and waits until it answers."""

    def __init__(
        self,
        compute: Callable[[], Compute],
        client: Client,
        processes: Processes,
        logs: Path,
        free_port: Callable[[], int],
        *,
        look_every: float = 0.1,
    ) -> None:
        self._compute = compute
        self._client = client
        self._processes = processes
        self._logs = logs
        self._free_port = free_port
        self._look_every = look_every

    def start(
        self,
        kind: PackKind,
        program: str,
        arguments: Callable[[int], Sequence[str]],
        *,
        key_name: str,
        folder: Path,
        environment: Mapping[str, str] | None = None,
        make_upstream: Callable[[str, str], Upstream],
        adapters: frozenset[str],
        explain: Callable[[int | None, bytes], ServingError],
        is_port_taken: Callable[[bytes], bool],
        is_cancelled: IsCancelled,
    ) -> RunningServer:
        self._remove_old_logs()
        for _ in range(PORTS_TRIED):
            port, key = self._free_port(), secrets.token_urlsafe(32)
            log_file = self._logs / f"{time.time_ns()}.log"
            try:
                started = self._compute().start_program(
                    kind,
                    program,
                    arguments(port),
                    folder=folder,
                    log=log_file,
                    used_by="a model that is running",
                    environment={**(environment or {}), key_name: key},
                )
            except ComputeError as error:
                raise StartFailedError(error.detail, next_step=error.next_step) from None
            self._processes.add(started.key)
            server = RunningServer(
                started,
                make_upstream(f"http://127.0.0.1:{port}", key),
                adapters,
                self._client,
                lambda started=started, log_file=log_file: explain(  # type: ignore[misc]
                    started.exit_code, tail(log_file)
                ),
                lambda started=started: self._processes.remove(started.key),  # type: ignore[misc]
            )
            try:
                if self._wait(server, is_cancelled):
                    return server
            except BaseException:
                server.end()
                raise
            server.end()
            if not is_port_taken(tail(log_file)):
                raise server.why()
        raise StartFailedError(
            "Other programs took every port that the model server tried.",
            next_step="Restart the computer, then try again.",
        )

    def _wait(self, server: RunningServer, is_cancelled: IsCancelled) -> bool:
        """True when it answers. False when it has ended."""
        until = time.monotonic() + LOADING_SECONDS
        while server.is_running():
            if is_cancelled():
                raise CancelledError
            if server.is_healthy(1.0) and server.knows_our_key():
                return True
            if time.monotonic() > until:
                raise StartFailedError("The model was not loaded after 30 minutes.")
            time.sleep(self._look_every)
        return False

    def _remove_old_logs(self) -> None:
        self._logs.mkdir(parents=True, exist_ok=True)
        for old in sorted(self._logs.glob("*.log"))[: -LOGS_KEPT + 1]:
            try:
                old.unlink()
            except OSError:
                continue  # Windows keeps the file of a server that still runs.


def answers(
    client: Client, url: str, timeout: float, headers: Mapping[str, str] | None = None
) -> bool:
    try:
        with client() as http:
            return http.get(url, timeout=timeout, headers=headers).status_code == 200
    except httpx.HTTPError:
        return False
