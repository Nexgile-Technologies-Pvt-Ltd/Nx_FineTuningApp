"""The gateways of a team server, seen from the engine (E02.5).

On a team server the gateway runs in a pod of its own (`gateway_pod.py`), so that agents get answers while the engine
is replaced. During an upgrade two of them run for a while: the new one takes new requests, and the old one ends its
streams. The module `router` does not see that. It talks to one door on this computer, which answers like the control
door of one gateway:

| Path | What happens |
| --- | --- |
| `PUT /control/settings` | goes to every gateway. One that starts later, or starts again, gets them too |
| `GET /control/entries` | the entries of one gateway at a time. What the engine has stored is forgotten there |
| `GET /control/status` | one answer for all of them |
| `POST /control/stop` | nothing. Kubernetes decides when a gateway stops |

A model server of the engine listens only inside the pod of the engine. So each gateway listens at the same port in
its own pod, and passes everything on to the second door here, which knows the ports of the settings and no others.
"""

from __future__ import annotations

import asyncio
import hmac
import http.client  # egress: only to the pods of this installation, see `pipes.py`
import json
import logging
import socket  # egress: only to look up the pods of this installation
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from . import outside, pipes
from .settings import GatewaySettings

log = logging.getLogger(__name__)

CONTROL_PORT = 17861
"""Where a gateway takes its settings."""
MODEL_PORT = 17863
"""Where the engine takes requests for its model servers."""
LOOK_SECONDS = 1.0
CALL_SECONDS = 5.0
MODEL_SECONDS = 7500.0
"""The gateway has the time limit of the policy. This one only counts when it hangs."""
LOOPBACK = ("127.0.0.1", "localhost")
MAX_BODY = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Door:
    """Where `router` controls the gateways of a team server."""

    address: str
    token: str
    for_agents: str
    """The address that agents call. The screens show it."""


@dataclass(slots=True)
class _Pod:
    address: str
    holds: tuple[str, int] | None = None
    """The start of the gateway, and the settings that it has from us."""
    refused: str = ""
    """Why it did not take them. An old version may not know a new setting, and goes on with those from before."""
    status: dict[str, Any] | None = None
    """What it said last. None: it does not answer now."""


class NoGatewayError(Exception):
    """No gateway has taken it."""


class RefusedError(Exception):
    """A gateway does not take the settings, because they are wrong."""


class Gateways:
    """Every gateway of this installation, behind one door."""

    def __init__(
        self,
        key: pipes.Key,
        host: str,
        *,
        public_port: int,
        public_address: str = "",
        address: str = pipes.EVERYWHERE,
        tell: Callable[[str, Sequence[Mapping[str, Any]]], None] = lambda _instance, _entries: None,
        is_used: bool = True,
    ) -> None:
        """`host` is the name that leads to all of them. `address` is where the engine listens.

        `tell` hears of every log entry before `router` stores it, and may hear of one twice. `is_used` is false when
        this version has no `router`. The pods are ready then without any settings, and answer nobody.
        """
        self._tell, self._is_used = tell, is_used
        self._public_address = public_address or f"http://{host}:{public_port}"
        self._key, self._host, self._public_port = key, host, public_port
        self._context = key.context(listens=False)
        self._lock = threading.RLock()
        """Held while settings are sent, so that no gateway gets older ones after newer ones."""
        self._pods: dict[str, _Pod] = {}
        self._wanted: dict[str, Any] | None = None
        self._number = 0
        self._ports: frozenset[int] = frozenset()
        self._last: str | None = None
        """The gateway whose entries were read last."""
        self._stored: dict[str, int] = {}
        """The number of the last entry that the engine has, for each start of a gateway."""
        self._stop = threading.Event()
        self._calls = ThreadPoolExecutor(8, "gateways")
        self._door = _Server(self)
        self._models = _ModelDoor(self, address)
        self._threads = [
            threading.Thread(target=self._door.serve_forever, name="gateways_door", daemon=True),
            threading.Thread(target=self._keep_looking, name="gateways_look", daemon=True),
            threading.Thread(target=self._models.run, name="gateways_models", daemon=True),
        ]

    @property
    def door(self) -> Door:
        """What `router` needs."""
        here = f"http://127.0.0.1:{self._door.server_port}"
        return Door(here, self._key.token, self._public_address)

    @property
    def ports(self) -> frozenset[int]:
        """The model servers that the gateways may use."""
        return self._ports

    def start(self) -> None:
        """Returns at once."""
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        """The gateways go on with what they have."""
        self._stop.set()
        self._door.shutdown()
        self._door.server_close()
        self._models.stop()
        self._calls.shutdown(wait=False, cancel_futures=True)

    # --- What the door answers ---

    def use(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Give new settings to every gateway. When this returns, all of them use the new ones."""
        settings = dict(body["settings"])
        settings["listen"] = {"port": self._public_port, "network_access": True}
        ports = {
            parts.port
            for target in settings.get("targets", ())
            if (parts := urlsplit(target.get("base_url") or "")).hostname in LOOPBACK and parts.port
        }
        with self._lock:
            self._wanted = {"settings": settings, "secrets": body.get("secrets", {})}
            self._number += 1
            self._ports = frozenset(ports)
            pods = self._look()
            answers = list(self._calls.map(self._give, pods))
        refused = [pod.refused for pod in pods if pod.refused]
        if refused and len(refused) == sum(answers):
            raise RefusedError(refused[0])
        # One that has never answered is still starting. It gets them as soon as it can take them.
        if not any(answers) or any(
            not done and pod.holds for pod, done in zip(pods, answers, strict=True)
        ):
            raise NoGatewayError
        return {"settings_revision": settings.get("revision", 0), "saved": True}

    def entries(self, query: Mapping[str, str]) -> dict[str, Any]:
        """The next entries of one gateway. All of them hear what the engine has stored."""
        end = time.monotonic() + float(query.get("wait", "0"))
        instance, _, offset = query.get("instance", "").partition("@")
        after = int(offset or 0) + int(query.get("after") or 0)
        if instance:
            self._stored[instance] = after
        asked = {key: value for key, value in query.items() if key != "wait"}
        asked |= {"instance": instance, "after": str(after)}
        while True:
            pods = [pod for pod in self._look() if pod.status]
            found = [
                answer
                for answer in self._calls.map(lambda pod: self._entries_of(pod, asked), pods)
                if answer
            ]
            full = [it for it in found if it["entries"]]
            if full:
                # Not the same one twice in a row, so that nobody waits behind a busy one.
                chosen = next((it for it in full if it["instance"] != self._last), full[0])
                self._last = str(chosen["instance"])
                self._tell(self._last, chosen["entries"])
                chosen["waiting"] += sum(
                    len(it["entries"]) + it["waiting"] for it in full if it is not chosen
                )
                return self._from_one(chosen)
            left = end - time.monotonic()
            if left <= 0 or self._stop.wait(min(LOOK_SECONDS, left)):
                break
        if not found:
            raise NoGatewayError
        return found[0]

    def _from_one(self, batch: dict[str, Any]) -> dict[str, Any]:
        """Number the entries from 1, and put the number before them into the name of the gateway.

        `router` knows one gateway. When the name changes, it expects the number 1, and takes every other number for
        entries that are lost. Here two gateways take turns during an upgrade. A real gap keeps its size.
        """
        instance, first = str(batch["instance"]), int(batch["entries"][0]["number"])
        # When nobody remembers, the gateway says how many it has lost.
        before = self._stored.get(instance, max(0, first - 1 - int(batch["lost"])))
        entries = [{**it, "number": it["number"] - before} for it in batch["entries"]]
        name = f"{instance}@{before}"
        return {**batch, "instance": name, "entries": entries, "last": batch["last"] - before}

    def _entries_of(self, pod: _Pod, asked: Mapping[str, str]) -> dict[str, Any] | None:
        try:
            _, answer = self._ask(pod, "GET", f"/control/entries?{urlencode(asked)}")
            stored = self._stored.get(str(answer["instance"]), 0)
            if answer["entries"] and int(answer["entries"][0]["number"]) <= stored:
                # It was asked about another gateway, so it does not know yet what the engine has of its own.
                asked = {**asked, "instance": answer["instance"], "after": str(stored)}
                _, answer = self._ask(pod, "GET", f"/control/entries?{urlencode(asked)}")
        except NoGatewayError:
            return None
        return answer

    def status(self) -> dict[str, Any]:
        """What they say, as one. The figures of the newest one count, because it has the requests."""
        states = [pod.status for pod in self._look() if pod.status]
        if not states:
            raise NoGatewayError
        # An old one that ends its streams does not stand for the others.
        first = next((it for it in states if it.get("state") == "running"), states[0])
        paused = {it["target_id"]: it for state in states for it in state["paused_models"]}
        in_flight: dict[str, int] = {}
        for state in states:
            for target, count in state["in_flight"].items():
                in_flight[target] = in_flight.get(target, 0) + count
        return {
            **first,
            "pid": 0,
            "in_flight": in_flight,
            "paused_models": list(paused.values()),
            "waiting_entries": sum(state["waiting_entries"] for state in states),
            "lost_entries": sum(state["lost_entries"] for state in states),
            "log_problem": next((it["log_problem"] for it in states if it["log_problem"]), None),
        }

    # --- The pods ---

    def pods(self) -> list[_Pod]:
        """The gateways of the last look, a second ago at most."""
        return list(self._pods.values())

    def _keep_looking(self) -> None:
        problem = ""
        while not self._stop.is_set():
            try:
                with self._lock:
                    pods = [pod for pod in self._look() if self._wanted or not self._is_used]
                    list(self._calls.map(self._give, pods))
                problem = ""
            except RuntimeError:
                return  # The engine ends
            except Exception as error:
                if problem != repr(error):  # Not again each second.
                    log.exception("The gateways could not be looked at")
                problem = repr(error)
            self._stop.wait(LOOK_SECONDS)

    def _look(self) -> list[_Pod]:
        """Find the gateways of now, and ask each one how it is."""
        try:
            with outside.connecting(self._host):
                addresses = addresses_of(self._host)
        except OSError:
            addresses = []
        with self._lock:
            self._pods = {it: self._pods.get(it) or _Pod(it) for it in addresses}
            pods = list(self._pods.values())
        list(self._calls.map(self._ask_status, pods))
        return pods

    def _ask_status(self, pod: _Pod) -> None:
        try:
            _, pod.status = self._ask(pod, "GET", "/control/status")
        except NoGatewayError:
            pod.status = None

    def _give(self, pod: _Pod) -> bool:
        """Send the settings, unless this gateway has them. A gateway that starts again has lost the keys."""
        if not pod.status:
            return False
        holds = (str(pod.status["instance"]), self._number)
        if pod.holds == holds:
            return True
        try:
            if not self._is_used:
                self._tell_pod(pod, "idle")
                pod.holds = holds
                return True
            # The gateway needs a way to the model servers before it sends the first request.
            self._tell_pod(pod, "ports " + ",".join(map(str, sorted(self._ports))))
            code, answer = self._ask(pod, "PUT", "/control/settings", self._wanted)
        except NoGatewayError:
            return False
        pod.refused = str(answer.get("detail") or "refused") if code == 422 else ""
        pod.holds = holds
        return True

    def _tell_pod(self, pod: _Pod, wants: str) -> None:
        """Say something to the program that looks after the gateway in its pod."""
        connection = pipes.Connection(
            pod.address, CONTROL_PORT, self._context, wants, within=CALL_SECONDS
        )
        try:
            connection.connect()  # egress: a pod of this installation
            assert connection.sock
            if connection.sock.recv(16) != b"ok\n":
                raise NoGatewayError
        except OSError as error:
            raise NoGatewayError from error
        finally:
            connection.close()

    def _ask(
        self, pod: _Pod, method: str, path: str, body: Any = None
    ) -> tuple[int, dict[str, Any]]:
        content = json.dumps(body).encode() if body else None
        status, answer = self._send(pod, method, path, content, within=CALL_SECONDS)
        if status not in (200, 422):
            raise NoGatewayError
        return status, answer

    def pass_on(self, method: str, path: str, body: bytes) -> tuple[int, dict[str, Any]]:
        """Any other question goes to the one that has the requests. It can take as long as a model."""
        running = (it for it in self._look() if it.status and it.status.get("state") == "running")
        if (pod := next(running, None)) is None:
            raise NoGatewayError
        return self._send(pod, method, path, body, within=MODEL_SECONDS)

    def _send(
        self, pod: _Pod, method: str, path: str, body: bytes | None, *, within: float
    ) -> tuple[int, dict[str, Any]]:
        connection = pipes.Connection(
            pod.address, CONTROL_PORT, self._context, "control", within=within
        )
        headers = {"Authorization": f"Bearer {self._key.token}"}
        try:
            connection.request(method, path, body, headers)
            answer = connection.getresponse()
            content = json.loads(answer.read() or b"{}")
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise NoGatewayError from error
        finally:
            connection.close()
        return answer.status, content


def addresses_of(host: str) -> list[str]:
    """The pods behind a name."""
    found = socket.getaddrinfo(host, CONTROL_PORT, socket.AF_INET, socket.SOCK_STREAM)
    return sorted({str(it[4][0]) for it in found})


class _Server(ThreadingHTTPServer):
    """The door for `router`. It listens only on this computer."""

    daemon_threads = True

    def __init__(self, gateways: Gateways) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.gateways = gateways


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self._answer()

    def do_PUT(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def _answer(self) -> None:
        gateways = self.server.gateways
        size = min(int(self.headers.get("Content-Length") or 0), MAX_BODY)
        body = self.rfile.read(size)
        given = self.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {gateways.door.token}".encode()):
            return self._say(401, {"code": "gateway.token_refused"})
        parts = urlsplit(self.path)
        try:
            match self.command, parts.path:
                case "GET", "/control/status":
                    self._say(200, gateways.status())
                case "PUT", "/control/settings":
                    self._say(200, gateways.use(json.loads(body)))
                case "GET", "/control/entries":
                    query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
                    self._say(200, gateways.entries(query))
                case "POST", "/control/stop" | "/control/leave":
                    self._say(200, {"stopping": False})
                case _:
                    self._say(*gateways.pass_on(self.command, self.path, body))
        except RefusedError as error:
            self._say(422, {"code": "gateway.settings_refused", "detail": str(error)})
        except (NoGatewayError, RuntimeError):
            self._say(503, {"code": "gateway.not_there"})

    def _say(self, status: int, answer: Mapping[str, Any]) -> None:
        content = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class _ModelDoor:
    """Passes requests of the gateways on to the model servers in this pod."""

    def __init__(self, gateways: Gateways, address: str) -> None:
        self._gateways, self._address = gateways, address
        self._loop = asyncio.new_event_loop()
        self._end = asyncio.Event()

    def run(self) -> None:
        try:
            self._loop.run_until_complete(self._listen())
        except OSError as error:
            log.error("The gateways cannot reach the model servers in this pod: %s", error)
        finally:
            self._loop.close()

    def stop(self) -> None:
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._end.set)

    async def _listen(self) -> None:
        context = self._gateways._key.context(listens=True)
        server = await pipes.listen(self._address, MODEL_PORT, context, self._answer)
        async with server:
            await self._end.wait()

    async def _answer(
        self, wants: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        what, _, port = wants.partition(" ")
        if what == "model" and port.isdigit() and int(port) in self._gateways.ports:
            model = await asyncio.open_connection(  # egress: a model server in this pod
                "127.0.0.1", int(port), limit=pipes.BLOCK
            )
            await pipes.join((reader, writer), model)


_now: Gateways | None = None


def open_door(
    settings: GatewaySettings | None,
    tell: Callable[[str, Sequence[Mapping[str, Any]]], None] = lambda _instance, _entries: None,
    *,
    is_used: bool = True,
) -> None:
    """Called when a team server opens, before `router` starts. For `tell` and `is_used`, see `Gateways`."""
    global _now
    if settings:
        _now = Gateways(
            pipes.Key(settings.key),
            settings.host,
            public_port=settings.port,
            public_address=settings.address,
            tell=tell,
            is_used=is_used,
        )
        _now.start()


def close_door() -> None:
    """Called when it closes. The gateways go on without the engine."""
    global _now
    if _now:
        _now.stop()
    _now = None


def count() -> int | None:
    """How many gateways answer now. None: this server has none in pods of their own."""
    return sum(1 for pod in _now.pods() if pod.status) if _now else None


def status() -> dict[str, Any] | None:
    """What the gateways say, as one. None: nobody answers."""
    try:
        return _now.status() if _now else None
    except NoGatewayError:
        return None


def door() -> Door | None:
    """Where the gateways of a team server take their settings. None: `router` runs a gateway of its own."""
    return _now.door if _now else None
