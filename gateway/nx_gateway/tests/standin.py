"""A stand-in model server. It speaks the OpenAI format, and every answer is made up.

Set ``plan`` to choose what it does. It notes what it received, and whether the
gateway closed the connection before the end.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

ANSWER = ["Sample ", "answer ", "from ", "a ", "stand-in."]
USAGE = {
    "prompt_tokens": 12,
    "completion_tokens": 5,
    "total_tokens": 17,
    "prompt_tokens_details": {"cached_tokens": 4},
}

_NO_LOGPROBS = b'{"error": {"message": "Sample: logprobs are not supported", "code": "sample"}}'


@dataclass
class Plan:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    error_body: bytes = b'{"error": {"message": "Sample: context too long", "code": "too_long"}}'
    wait_seconds: float = 0
    """Before the first byte."""
    hold: asyncio.Event | None = None
    """No first byte before this is set."""
    piece_seconds: float = 0
    """Before each piece of a stream."""
    break_after: int | None = None
    """Close the connection after this many pieces of a stream."""
    hang_after: int | None = None
    """Send nothing more after this many pieces, but keep the connection open."""
    end_mark: bool = True
    tool_call: bool = False
    text: str | None = None
    """Answer this instead of ``ANSWER``, in one piece."""
    finish_reason: str = "stop"
    arguments: str = '{"number": "sample-1"}'
    """Of the tool call."""
    logprob: float | None = -0.1
    """For each token, when the request asks for it. None: the answer never has them."""
    refuses_logprobs: int | None = None
    """Answer with this status when the request asks for them."""
    raw: bytes | None = None
    """Send exactly this as the answer."""
    comment: bool = False
    """Begin a stream with a comment that only keeps the line open."""
    first_event_seconds: float = 0
    """Between the headers of a stream and its first event."""
    error_event: bool = False
    """Send an error as the first event of a stream."""


class StandIn:
    def __init__(self, name: str = "sample-model") -> None:
        self.name = name
        self.plan = Plan()
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.fail_first: int | None = None
        """Only this many requests get ``plan.status``."""
        self.open = 0
        self.hung_up = 0
        """Requests that the gateway left before the answer was complete."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        self.headers.append({k.decode(): v.decode() for k, v in scope["headers"]})
        payload = json.loads(body)
        self.requests.append(payload)
        self.open += 1
        work = asyncio.ensure_future(self._answer(scope["path"], payload, send))
        gone = asyncio.ensure_future(receive())
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                await work
            else:
                self.hung_up += 1
        finally:
            self.open -= 1
            work.cancel()
            gone.cancel()
            await asyncio.gather(work, gone, return_exceptions=True)

    async def _answer(self, path: str, payload: dict[str, Any], send: Any) -> None:
        plan = self.plan
        await asyncio.sleep(plan.wait_seconds)
        if plan.hold is not None:
            await plan.hold.wait()
        failing = self.fail_first is None or len(self.requests) <= self.fail_first
        if plan.refuses_logprobs is not None and payload.get("logprobs"):
            await _whole(send, plan.refuses_logprobs, _NO_LOGPROBS, plan.headers)
        elif plan.status != 200 and failing:
            await _whole(send, plan.status, plan.error_body, plan.headers)
        elif plan.raw is not None:
            await _whole(send, 200, plan.raw, plan.headers)
        elif path.endswith("/embeddings"):
            texts = payload["input"] if isinstance(payload["input"], list) else [payload["input"]]
            rows = [
                {"object": "embedding", "index": i, "embedding": [0.5, float(len(text))]}
                for i, text in enumerate(texts)
            ]
            usage = {"prompt_tokens": 3 * len(rows), "total_tokens": 3 * len(rows)}
            body = {"object": "list", "data": rows, "model": self.name, "usage": usage}
            await _whole(send, 200, json.dumps(body).encode(), plan.headers)
        elif payload.get("stream"):
            await self._stream(payload, send)
        else:
            pieces = self._pieces()
            message: dict[str, Any] = {"role": "assistant", "content": "".join(pieces)}
            reason = plan.finish_reason
            if plan.tool_call:
                calls = [_tool_call(plan.arguments)]
                message = {"role": "assistant", "content": None, "tool_calls": calls}
                reason = "tool_calls"
            choice = {"index": 0, "message": message, "finish_reason": reason}
            choice |= self._logprobs(payload, pieces)
            body = self._frame("chat.completion", [choice]) | {"usage": USAGE}
            await _whole(send, 200, json.dumps(body).encode(), plan.headers)

    async def _stream(self, payload: dict[str, Any], send: Any) -> None:
        headers = [(b"content-type", b"text/event-stream"), (b"set-cookie", b"sample=1")]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        count = 0
        if self.plan.comment:
            event = {"type": "http.response.body", "body": b": sample\n\n", "more_body": True}
            await send(event)
        await asyncio.sleep(self.plan.first_event_seconds)
        async for data in self._events(payload):
            if self.plan.break_after == count:
                raise ConnectionAbortedError("Planned break of the stand-in.")
            if self.plan.hang_after == count:
                await asyncio.sleep(3600)
            await asyncio.sleep(self.plan.piece_seconds)
            await send(
                {
                    "type": "http.response.body",
                    "body": b"data: " + data + b"\n\n",
                    "more_body": True,
                }
            )
            count += 1
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def _events(self, payload: dict[str, Any]) -> AsyncIterator[bytes]:
        with_usage = (payload.get("stream_options") or {}).get("include_usage")
        extra: dict[str, Any] = {"usage": None} if with_usage else {}

        def chunk(delta: dict[str, Any], reason: str | None = None) -> bytes:
            choice = {"index": 0, "delta": delta, "finish_reason": reason}
            if delta.get("content"):
                choice |= self._logprobs(payload, [delta["content"]])
            return json.dumps(self._frame("chat.completion.chunk", [choice]) | extra).encode()

        if self.plan.error_event:
            yield b'{"error": {"message": "Sample: overloaded"}}'
            return
        yield chunk({"role": "assistant", "content": ""})
        if self.plan.tool_call:
            yield chunk({"tool_calls": [{"index": 0} | _tool_call(self.plan.arguments)]})
        else:
            for piece in self._pieces():
                yield chunk({"content": piece})
        yield chunk({}, "tool_calls" if self.plan.tool_call else self.plan.finish_reason)
        if with_usage:
            yield json.dumps(self._frame("chat.completion.chunk", []) | {"usage": USAGE}).encode()
        if self.plan.end_mark:
            yield b"[DONE]"

    def _pieces(self) -> list[str]:
        return ANSWER if self.plan.text is None else [self.plan.text]

    def _logprobs(self, payload: dict[str, Any], pieces: list[str]) -> dict[str, Any]:
        if not payload.get("logprobs") or self.plan.logprob is None:
            return {}
        content: list[dict[str, Any]] = [
            {"token": piece, "logprob": self.plan.logprob, "bytes": None, "top_logprobs": []}
            for piece in pieces
        ]
        return {"logprobs": {"content": content}}

    def _frame(self, kind: str, choices: list[Any]) -> dict[str, Any]:
        return {
            "id": "chatcmpl-sample",
            "object": kind,
            "created": 1_700_000_000,
            "model": self.name,
            "choices": choices,
        }


def _tool_call(arguments: str) -> dict[str, Any]:
    function = {"name": "find_claim", "arguments": arguments}
    return {"id": "call_sample", "type": "function", "function": function}


async def _whole(send: Any, status: int, body: bytes, extra: dict[str, str]) -> None:
    headers = {
        "content-type": "application/json",
        "content-length": str(len(body)),
        "set-cookie": "sample=1",
    } | extra
    encoded = [(k.encode(), v.encode()) for k, v in headers.items()]
    await send({"type": "http.response.start", "status": status, "headers": encoded})
    await send({"type": "http.response.body", "body": body, "more_body": False})
