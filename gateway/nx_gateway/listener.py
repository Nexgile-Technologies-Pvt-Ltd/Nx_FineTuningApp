"""The port that agents have stored. The gateway never moves to another one by itself."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import sys
import time
from collections.abc import Generator
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

import uvicorn

from nx_gateway.certificate import Certificate
from nx_gateway.settings import Listen

logger = logging.getLogger(__name__)

RETRY_SECONDS = 2.0
CERTIFICATE_SECONDS = 60.0
"""Kubernetes itself needs about a minute until a changed secret is in the pod."""


class State(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PORT_TAKEN = "port_taken"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Status:
    state: State
    reason: str
    next_step: str | None = None


class PortTakenError(OSError):
    pass


class Server(uvicorn.Server):
    """One of several servers in this process, so it leaves the signals alone."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def make_server(
    app: Any, *, graceful_seconds: int | None = None, certificate: Certificate | None = None
) -> Server:
    return Server(
        uvicorn.Config(
            app,
            ssl_context_factory=(lambda *_: certificate.context) if certificate else None,
            log_config=None,
            access_log=False,
            server_header=False,
            lifespan="off",
            ws="none",
            http="h11",
            proxy_headers=False,
            # Longer than clients keep an idle connection, so that they close it first.
            timeout_keep_alive=75,
            timeout_graceful_shutdown=graceful_seconds,
        )
    )


def open_socket(host: str, port: int) -> socket.socket:
    """Take the port, or raise PortTakenError.

    On Windows and macOS two programs can hold the same port at different addresses,
    and then it is chance who gets a request. So ask first if anybody answers.
    """
    if port != 0 and _answers(port):
        raise PortTakenError(f"port {port} is taken")
    # asyncio only turns off the delay for small packets (TCP_NODELAY) when the socket
    # names its protocol. Without that, each answer can come 40 ms late.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(2048)
    except OSError as error:
        sock.close()
        raise PortTakenError(str(error)) from error
    sock.setblocking(False)
    return sock


def _answers(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


class Listener:
    def __init__(self, app: Any, certificate: Certificate | None = None) -> None:
        self._app = app
        self._certificate = certificate
        self._wanted: Listen | None = None
        self._changed = asyncio.Event()
        self._servers: set[asyncio.Task[None]] = set()
        self._current: tuple[Listen, Server] | None = None
        self.status = Status(State.STARTING, "The gateway waits for its settings.")

    def want(self, listen: Listen) -> None:
        if listen != self._wanted:
            self._wanted = listen
            self.status = Status(State.STARTING, f"The gateway takes port {listen.port}.")
            self._changed.set()

    async def run(self) -> None:
        """Hold the wanted port. When it is taken, try again until it is free."""
        looked = time.monotonic()
        while True:
            self._changed.clear()
            wanted = self._wanted
            if self._certificate and time.monotonic() - looked >= CERTIFICATE_SECONDS:
                looked = time.monotonic()
                await asyncio.to_thread(self._certificate.look_again)
            if wanted is not None and (self._current is None or self._current[0] != wanted):
                await self._move(wanted)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(RETRY_SECONDS):
                    await self._changed.wait()

    async def close(self, *, drain_seconds: float) -> None:
        """Take no new requests, and give the open ones time to end."""
        self._release()
        self.status = Status(State.STOPPED, "The gateway has stopped.")
        if self._servers:
            _, late = await asyncio.wait(self._servers, timeout=drain_seconds)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)

    async def _move(self, wanted: Listen) -> None:
        if self._current is not None:
            # The old address closes first: both use the same port. Open requests go on.
            old = self._current[1]
            self._release()
            while any(server.is_serving() for server in old.servers):
                await asyncio.sleep(0.02)
        # Every address of this computer, but only after the user has allowed it.
        host = "0.0.0.0" if wanted.network_access else "127.0.0.1"  # noqa: S104
        try:
            sock = await asyncio.to_thread(open_socket, host, wanted.port)
        except PortTakenError:
            if self.status.state is not State.PORT_TAKEN:
                logger.warning("Port %d is taken.", wanted.port)
            self.status = Status(
                State.PORT_TAKEN,
                f"Another program on this computer uses port {wanted.port}, so agents get no "
                "answer from the gateway.",
                "Close the other program. The gateway then starts by itself. You can also "
                "choose another port, but then each agent needs its new address.",
            )
            return
        server = make_server(self._app, certificate=self._certificate)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        self._servers.add(task)
        task.add_done_callback(self._servers.discard)
        while not server.started and not task.done():
            await asyncio.sleep(0.005)
        self._current = (wanted, server)
        if wanted != self._wanted:
            return
        where = "this computer and the local network" if wanted.network_access else "this computer"
        self.status = Status(State.RUNNING, f"The gateway answers requests from {where}.")

    def _release(self) -> None:
        if self._current is not None:
            self._current[1].should_exit = True
            self._current = None

    def describe(self) -> dict[str, Any]:
        status = replace(self.status)
        return {
            "state": status.state,
            "reason": status.reason,
            "next_step": status.next_step,
            "port": self._wanted.port if self._wanted else None,
            "network_access": self._wanted.network_access if self._wanted else False,
        }
