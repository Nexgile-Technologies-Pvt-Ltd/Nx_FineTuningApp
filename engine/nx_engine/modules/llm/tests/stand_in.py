"""A stand-in for a model service: a real HTTP server on this computer with made-up answers.

EVERY ANSWER FROM THIS FILE IS MADE UP. Give it `Reply` objects. It hands them out in order, and
repeats the last one. `requests` holds what arrived.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from typing import Any

import httpx

from nx_engine.contracts.security import EgressPurpose
from nx_engine.fakes.security import FakeEgress
from nx_engine.modules.llm.sender import Patience

QUICK = Patience(first_seconds=0.001, longest_seconds=0.002, busy_tries=4, other_tries=3)


@dataclass(frozen=True, kw_only=True)
class Request:
    method: str
    path: str
    headers: Mapping[str, str]
    body: Any


@dataclass(frozen=True, kw_only=True)
class Reply:
    status: int = 200
    pieces: Sequence[Any] = ()
    """Sent one by one as server-sent events. A string goes out as it is."""

    body: Any = None
    """Sent as one piece of JSON when there are no `pieces`."""

    headers: Mapping[str, str] = field(default_factory=dict)
    hold: bool = False
    """After the pieces, stay silent until the client closes the connection."""

    hold_first: bool = False
    """Stay silent before the first byte."""

    cut: bool = False
    """Break the connection off without the proper end."""


type Answering = Callable[[Request], Reply]


class QuickServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        """Without the name of this computer, which a Mac can look for half a minute."""
        TCPServer.server_bind(self)


class StandIn:
    def __init__(self, *replies: Reply, answer: Answering | None = None) -> None:
        self.replies = list(replies)
        self.answer = answer
        self.requests: list[Request] = []
        self.open = 0
        self.most_open = 0
        self.closed_by_client = threading.Event()
        self.reached = threading.Event()
        """Set when a reply has begun its silence."""

        self._lock = threading.Lock()
        self._going = threading.Event()
        self._server = QuickServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self) -> StandIn:
        return self

    def __exit__(self, *_: object) -> None:
        self._going.set()
        self._server.shutdown()
        self._server.server_close()

    def _next(self, request: Request) -> Reply:
        with self._lock:
            self.requests.append(request)
            if self.answer is None:
                return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return self.answer(request)

    def _count(self, change: int) -> None:
        with self._lock:
            self.open += change
            self.most_open = max(self.most_open, self.open)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._reply()

            def do_POST(self) -> None:
                self._reply()

            def _reply(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                request = Request(
                    method=self.command, path=self.path, headers=dict(self.headers), body=body
                )
                stand_in._count(+1)
                try:
                    self._send(stand_in._next(request))
                except OSError:
                    stand_in.closed_by_client.set()
                    self.close_connection = True
                finally:
                    stand_in._count(-1)

            def _send(self, reply: Reply) -> None:
                if reply.hold_first:
                    self._wait_for_close()
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                if reply.pieces or reply.hold or reply.cut:
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("transfer-encoding", "chunked")
                    self.end_headers()
                    for piece in reply.pieces:
                        self._chunk(piece if isinstance(piece, str) else _event(piece))
                    if reply.hold:
                        self._wait_for_close()
                    if reply.cut:
                        self.close_connection = True
                    else:
                        self.wfile.write(b"0\r\n\r\n")
                    return
                data = json.dumps(reply.body).encode()
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _chunk(self, text: str) -> None:
                data = text.encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")

            def _wait_for_close(self) -> None:
                stand_in.reached.set()
                self.connection.settimeout(0.02)
                while not stand_in._going.is_set():
                    try:
                        if not self.connection.recv(1):
                            raise ConnectionResetError
                    except TimeoutError:
                        continue
                raise ConnectionResetError

        return Handler


def _event(piece: Any) -> str:
    name = f"event: {piece['type']}\n" if isinstance(piece, dict) and "type" in piece else ""
    return f"{name}data: {json.dumps(piece, ensure_ascii=False)}\n\n"


class StreamingEgress(FakeEgress):
    """`FakeEgress` reads a whole answer before it hands it over. This one lets it through piece
    by piece, with the same check in front."""

    def async_client(self, purpose: EgressPurpose, **options: Any) -> httpx.AsyncClient:
        async def check(request: httpx.Request) -> None:
            self.check(str(request.url), purpose)

        return httpx.AsyncClient(trust_env=False, event_hooks={"request": [check]}, **options)


def split(text: str, size: int = 5) -> Iterator[str]:
    return (text[start : start + size] for start in range(0, len(text), size))


# --- the words of each service ------------------------------------------------


def openai_says(
    text: str,
    *,
    finish: str = "stop",
    reasoning: str = "",
    usage: Mapping[str, Any] | None = None,
    model: str = "sample-model-0001",
    with_usage: bool = True,
) -> Reply:
    def piece(delta: Mapping[str, Any], finish: str | None = None) -> dict[str, Any]:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        return {"id": "sample", "model": model, "choices": [choice]}

    pieces: list[Any] = [piece({"role": "assistant", "content": ""})]
    pieces += [piece({"reasoning_content": part}) for part in split(reasoning)]
    pieces += [piece({"content": part}) for part in split(text)]
    pieces.append(piece({}, finish))
    if with_usage:
        used = usage or {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        pieces.append({"id": "sample", "model": model, "choices": [], "usage": used})
    return Reply(pieces=[*pieces, "data: [DONE]\n\n"])


def anthropic_says(
    text: str, *, stop: str = "end_turn", thinking: str = "", output_tokens: int = 7
) -> Reply:
    usage = {
        "input_tokens": 5,
        "cache_read_input_tokens": 4,
        "cache_creation_input_tokens": 2,
        "output_tokens": 1,
    }
    message = {"id": "msg_sample", "model": "claude-sample-0001", "content": [], "usage": usage}
    pieces: list[Any] = [{"type": "message_start", "message": message}, {"type": "ping"}]
    blocks: Iterable[tuple[str, str, str]] = (
        ("thinking", "thinking_delta", thinking),
        ("text", "text_delta", text),
    )
    for index, (kind, delta, content) in enumerate(blocks):
        block = {"type": kind, kind: ""}
        pieces.append({"type": "content_block_start", "index": index, "content_block": block})
        pieces += [
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": delta, kind: part},
            }
            for part in split(content)
        ]
        pieces.append({"type": "content_block_stop", "index": index})
    end = {"stop_reason": stop, "stop_sequence": None}
    pieces.append(
        {"type": "message_delta", "delta": end, "usage": {"output_tokens": output_tokens}}
    )
    return Reply(pieces=[*pieces, {"type": "message_stop"}])


def google_says(text: str, *, finish: str = "STOP", thought: str = "") -> Reply:
    def piece(parts: list[Any], **more: Any) -> dict[str, Any]:
        candidate = {"content": {"role": "model", "parts": parts}, "index": 0, **more}
        usage = {"promptTokenCount": 11, "candidatesTokenCount": 3, "totalTokenCount": 14}
        return {
            "candidates": [candidate],
            "modelVersion": "gemini-sample-0001",
            "usageMetadata": usage,
        }

    pieces = [piece([{"text": part, "thought": True}]) for part in split(thought)]
    pieces += [piece([{"text": part}]) for part in split(text)]
    last = piece([], finishReason=finish)
    last["usageMetadata"] = {
        "promptTokenCount": 11,
        "cachedContentTokenCount": 4,
        "candidatesTokenCount": 5,
        "thoughtsTokenCount": 2,
        "totalTokenCount": 18,
    }
    return Reply(pieces=[*pieces, last])


def refuses(
    status: int, code: str = "sample_error", param: str | None = None, **headers: str
) -> Reply:
    """An error in the form of OpenAI, with a message that repeats the prompt."""
    error = {"message": "You said: TOP SECRET PROMPT", "type": code, "code": code, "param": param}
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return Reply(status=status, body={"error": error}, headers=named)
