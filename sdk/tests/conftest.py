"""A small server that plays the app: it answers what a test has written down, and remembers each call."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from ..nx_finetuning import Client, _http, client, groups

KEY = "nxapi-SAMPLE-key-that-nobody-has"


@dataclass
class Call:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Answer:
    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    breaks_off: bool = False
    """The connection ends in the middle of the answer."""


def refusal(status: int, code: str, detail: str = "No.", next_step: str = "Ask.") -> Answer:
    problem = {"status": status, "code": code, "detail": detail, "next_step": next_step}
    return Answer(status, problem | {"title": "No", "type": "about:blank"})


Reply = Answer | dict[str, Any] | list[Any] | bytes | Callable[[Call], Any] | None


class App:
    """`app.answers["GET /projects"] = {…}`. A list of `Answer` is used one after the other, and
    its last one stays."""

    def __init__(self) -> None:
        self.answers: dict[str, Reply] = {"GET /core/health": {"status": "ok", "version": "0.1.9"}}
        self.calls: list[Call] = []
        self._server: ThreadingHTTPServer | None = None
        self.port = 0
        self.start()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                parts = urlsplit(self.path)
                path = parts.path.removeprefix("/api/v1")
                headers = {name.lower(): value for name, value in self.headers.items()}
                call = Call(
                    self.command, path, parse_qs(parts.query), headers, self.rfile.read(size)
                )
                app.calls.append(call)
                app.reply(call).send(self)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

            def log_message(self, *_: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def reply(self, call: Call) -> _Sender:
        found = self.answers.get(f"{call.method} {call.path}", refusal(404, "core.route_not_found"))
        if callable(found):
            found = found(call)
        if isinstance(found, list) and found and isinstance(found[0], Answer):
            found = found.pop(0) if len(found) > 1 else found[0]
        return _Sender(found if isinstance(found, Answer) else Answer(200, found))

    def called(self, route: str) -> list[Call]:
        return [call for call in self.calls if f"{call.method} {call.path}" == route]


class _Sender:
    def __init__(self, answer: Answer) -> None:
        self._answer = answer

    def send(self, handler: BaseHTTPRequestHandler) -> None:
        answer = self._answer
        is_file = isinstance(answer.body, bytes)
        body = answer.body if is_file else json.dumps(answer.body).encode()
        if answer.status == 204:
            body = b""  # the app calls it JSON all the same
        handler.send_response(answer.status)
        kind = "application/octet-stream" if is_file else "application/json"
        for name, value in {"Content-Type": kind, **answer.headers}.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body[: len(body) // 2] if answer.breaks_off else body)


class Clock:
    """Time in the tests: a pause takes none, and is written down."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.pauses: list[float] = []
        self.after_pause: Callable[[], object] = lambda: None

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds
        self.after_pause()


@pytest.fixture
def app() -> Iterator[App]:
    played = App()
    yield played
    played.stop()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    for module in (client, _http, groups):
        monkeypatch.setattr(module, "time", clock)
    return clock


@pytest.fixture
def said() -> list[str]:
    return []


@pytest.fixture
def nx(app: App, clock: Clock, said: list[str]) -> Client:
    return Client(app.address, key=KEY, say=said.append)


@pytest.fixture(autouse=True)
def nothing_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NX_API_KEY", "NX_API_URL"):
        monkeypatch.delenv(name, raising=False)
