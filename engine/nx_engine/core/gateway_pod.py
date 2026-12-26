"""Runs the gateway of a team server in a pod of its own: `python -I -m nx_engine --mode gateway` (E02.5).

It starts `nx_gateway` as the desktop app does, starts it again when it crashes, and gives the engine a way to it
(`gateways.py`). The pod has no connection to the database and holds one secret, `gateway-key`.

**When Kubernetes stops the pod,** the new one is ready already, and no request may get lost:

1. `/ready` says no. For some seconds everything goes on, until no part of the cluster sends new requests here. Each
   answer closes its connection, so that the next request of that agent goes to the new pod.
2. The gateway takes no new connections and ends its open answers, also long streams, up to `drain_seconds`.
3. The engine fetches the last entries of the log. When it is away, they wait up to `drain_seconds` too.

| Variable | What it is |
| --- | --- |
| `NX_SECRETS_DIR` | the folder with `gateway-key`, at least 32 characters |
| `NX_DATA_DIR` | a folder for the last settings and the log. It may be empty at each start |
| `NX_GATEWAY_ENGINE` | the name of the engine in the cluster, for its model servers |
| `NX_CA_FILE` | more certificates to trust (PEM), for models with a certificate of the company |
| `NX_TLS_DIR` | a folder with `tls.crt` and `tls.key`, so that agents call the pod with HTTPS. Empty: without |
| `NX_GATEWAY_DRAIN_SECONDS` | how long an answer may still take when the pod stops, 300 if empty |
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client  # egress: only to the gateway in the same pod
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import pipes
from .errors import InvalidError
from .gateways import CONTROL_PORT, MODEL_PORT
from .own_certificate import OwnCertificate
from .server_settings import SettingsMissingError, certificate_in, trust_more

log = logging.getLogger(__name__)
gateway_log = logging.getLogger("nx_gateway")

HEALTH_PORT = 17862
QUIET_SECONDS = 5.0
"""How long a cluster may take until every node knows that this pod gets no new requests. (proposed)"""
START_SECONDS = 20.0
WAITS = (0.5, 1.0, 2.0, 5.0, 10.0)
"""Before the gateway is started again."""
LONG_ENOUGH = 60.0
"""A gateway that ran this long was fine, so the next waiting is short again."""


@dataclass(frozen=True, slots=True)
class PodSettings:
    """What the chart decided."""

    key: pipes.Key
    folder: Path
    engine: str
    drain_seconds: float = 300.0
    quiet_seconds: float = QUIET_SECONDS
    address: str = pipes.EVERYWHERE
    certificate: Path | None = None
    """The folder with the certificate for the port that agents call, and for the one of Kubernetes."""


def read(environment: Mapping[str, str]) -> PodSettings:
    """The settings of the pod. Raises an error that names what is missing."""
    key = pipes.key_from(Path(environment.get("NX_SECRETS_DIR") or "/run/nx/secrets"))
    engine = environment.get("NX_GATEWAY_ENGINE", "")
    if key is None or not engine:
        missing = "The secret `gateway-key`" if key is None else "NX_GATEWAY_ENGINE"
        raise InvalidError(
            f"{missing} is missing, or it is too short.",
            next_step="Correct the values of the Helm chart, then install again.",
        )
    data = Path(environment.get("NX_DATA_DIR") or "/data")
    if ca_file := environment.get("NX_CA_FILE"):
        trust_more(Path(ca_file), data)
    problems: list[str] = []
    certificate = certificate_in(environment.get("NX_TLS_DIR", ""), problems)
    if problems:
        raise SettingsMissingError(problems)
    return PodSettings(
        key=key,
        folder=data / "gateway",
        engine=engine,
        drain_seconds=float(environment.get("NX_GATEWAY_DRAIN_SECONDS") or 300),
        certificate=certificate,
    )


class GatewayPod:
    """The gateway, its doors, and its end."""

    def __init__(self, settings: PodSettings) -> None:
        self._settings = settings
        self._process: asyncio.subprocess.Process | None = None
        self._control: int | None = None
        """The port of the control door of the gateway, in this pod."""
        self._stopping = asyncio.Event()
        self._to_engine = settings.key.context(listens=False)
        self._ports: dict[int, asyncio.Server] = {}
        self._listening: asyncio.Task[None] | None = None
        self._is_idle = False
        """This version of the engine has no work for a gateway."""

    async def run(self) -> None:
        """Work until the pod has to stop, and then until everything is done."""
        s = self._settings
        context = s.key.context(listens=True)
        control = await pipes.listen(s.address, CONTROL_PORT, context, self._take)
        own = OwnCertificate(s.certificate) if s.certificate else None
        if own:
            own.keep_looking()
        health = await asyncio.start_server(
            self._say_health, s.address, HEALTH_PORT, ssl=own.context if own else None
        )
        running = asyncio.create_task(self._keep_running())
        await self._stopping.wait()
        log.info("The gateway stops. It ends its open answers first")
        # Agents keep their connections for the next request. From now on each answer asks them for a new one.
        await self._ask("POST", "/control/leave")
        await asyncio.sleep(s.quiet_seconds)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await self._end_gateway(s.drain_seconds)
        await self._hand_over()
        for server in (control, health, *self._ports.values()):
            server.close()
        if own:
            own.stop()

    def stop(self) -> None:
        """Kubernetes wants the pod to end."""
        self._stopping.set()

    # --- The gateway ---

    async def _keep_running(self) -> None:
        failures = 0
        while True:
            try:
                await self._start()
                assert self._process
                began = time.monotonic()
                code = await self._process.wait()
                if time.monotonic() - began > LONG_ENOUGH:
                    failures = 0
                log.error("The gateway ended by itself (%s). It starts again", code)
            except (OSError, TimeoutError, ValueError) as error:
                log.error("The gateway did not start: %s", error)
            self._control = None
            await asyncio.sleep(WAITS[min(failures, len(WAITS) - 1)])
            failures += 1

    async def _start(self) -> None:
        folder = self._settings.folder
        folder.mkdir(parents=True, exist_ok=True)
        self._process = process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-I", "-m", "nx_gateway"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Its own group, so that the signal for this pod does not reach it before we say so.
            start_new_session=True,
        )
        assert process.stdin
        assert process.stdout
        assert process.stderr
        self._listening = asyncio.create_task(_pass_on_log(process.stderr))
        first = {"token": self._settings.key.token, "folder": str(folder)}
        if self._settings.certificate:
            first["certificate"] = str(self._settings.certificate)
        try:
            process.stdin.write(json.dumps(first).encode() + b"\n")
            process.stdin.close()
            async with asyncio.timeout(START_SECONDS):
                self._control = json.loads(await process.stdout.readline())["control_port"]
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            raise

    async def _end_gateway(self, seconds: float) -> None:
        """Let it end its open answers."""
        process = self._process
        if process is None or process.returncode is not None:
            return
        await self._ask("POST", "/control/stop", {"drain_seconds": seconds})
        try:
            async with asyncio.timeout(seconds + 10):
                await process.wait()
        except TimeoutError:
            log.error("The gateway did not end in time")
            process.kill()
            await process.wait()
        self._control = None

    async def _hand_over(self) -> None:
        """The entries of the last answers are in its log. Start it once more, until the engine has them."""
        try:
            await self._start()
        except (OSError, TimeoutError, ValueError):
            log.exception("The last entries of the log could not be handed over")
            return
        end = asyncio.get_running_loop().time() + self._settings.drain_seconds
        while (state := await self._ask("GET", "/control/status")) and state["waiting_entries"]:
            if asyncio.get_running_loop().time() > end:
                log.error("%d entries of the log are lost", state["waiting_entries"])
                break
            await asyncio.sleep(0.2)
        await self._end_gateway(1)

    async def _ask(self, method: str, path: str, body: Any = None) -> dict[str, Any] | None:
        port = self._control

        def ask() -> dict[str, Any] | None:
            if port is None:
                return None
            connection = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=5
            )  # egress: this pod
            headers = {"Authorization": f"Bearer {self._settings.key.token}"}
            try:
                connection.request(method, path, json.dumps(body) if body else None, headers)
                answer = connection.getresponse()
                found: dict[str, Any] = json.loads(answer.read())
                return found if answer.status == 200 else None
            except (OSError, http.client.HTTPException, ValueError):  # egress: this pod
                return None
            finally:
                connection.close()

        return await asyncio.to_thread(ask)

    # --- The doors ---

    async def _take(
        self, wants: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        what, _, rest = wants.partition(" ")
        if what == "control" and self._control:
            door = await asyncio.open_connection(  # egress: this pod
                "127.0.0.1", self._control, limit=pipes.BLOCK
            )
            await pipes.join((reader, writer), door)
        elif what in ("ports", "idle"):
            self._is_idle = what == "idle"
            await self._open_ports({int(port) for port in rest.split(",") if port})
            writer.write(b"ok\n")
            await writer.drain()

    async def _open_ports(self, wanted: set[int]) -> None:
        """Listen where the gateway looks for a model server on its own computer."""
        for port in self._ports.keys() - wanted:
            self._ports.pop(port).close()  # Open answers go on.
        for port in wanted - self._ports.keys():

            async def lead(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: int = port
            ) -> None:
                try:
                    engine = await pipes.connect(
                        self._settings.engine, MODEL_PORT, self._to_engine, f"model {port}"
                    )
                except (OSError, TimeoutError):
                    # The engine is being replaced. For the gateway this model does not answer.
                    await pipes.close(writer)
                    return
                await pipes.join((reader, writer), engine)

            self._ports[port] = await asyncio.start_server(
                lead, "127.0.0.1", port, limit=pipes.BLOCK
            )

    async def _say_health(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, TimeoutError, ValueError):
            async with asyncio.timeout(5):
                line = (await reader.readline()).split()
                good = line[1:2] == [b"/live"] or (
                    line[1:2] == [b"/ready"] and await self.is_ready()
                )
                state = b"200 OK" if good else b"503 Service Unavailable"
                writer.write(
                    b"HTTP/1.1 " + state + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
        await pipes.close(writer)

    async def is_ready(self) -> bool:
        """Whether agents may send requests here."""
        if self._stopping.is_set():
            return False
        if self._is_idle:
            return True
        state = await self._ask("GET", "/control/status") or {}
        return state.get("state") == "running" and bool(state["network_access"])


async def _pass_on_log(lines: asyncio.StreamReader) -> None:
    """What the gateway says becomes a part of the log of this pod, in the same form."""
    with contextlib.suppress(ValueError):  # a line that is far too long
        async for line in lines:
            if text := line.decode("utf-8", "replace").rstrip():
                gateway_log.warning("%s", text)


async def _main(settings: PodSettings) -> None:
    pod = GatewayPod(settings)
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, pod.stop)
    await pod.run()


def main() -> None:
    """Run the pod until Kubernetes stops it. Raises `AppError` when a setting is missing."""
    asyncio.run(_main(read(os.environ)))
