"""Asks the app itself, with the key of the call that is being answered.

What a person reads before they say yes has to come from the app, and never from the agent. The routes know
the names, the cost and what is in use, and through them the rights of the caller hold here too.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import anyio
import anyio.from_thread
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Scope

from nx_engine.core.errors import AppError


class AnswerError(AppError):
    """The app refuses the call already now, so nobody has to be asked."""

    def __init__(self, status: int, problem: Mapping[str, Any]) -> None:
        super().__init__(
            str(problem.get("detail", "The app does not take this call.")),
            next_step=str(problem.get("next_step", "Look at the call again.")),
            code=str(problem.get("code", "api.call_not_valid")),
        )
        self.status = status


class Inside:
    """For a route that runs in a thread of the pool, as every `def` route does. With `own_loop` it is for a thread
    that the module started itself."""

    def __init__(self, app: ASGIApp, headers: Headers, *, own_loop: bool = False) -> None:
        """`headers` are those of the call that is being answered."""
        self._app = app
        self._own_loop = own_loop
        self._headers = [
            (name.encode(), headers[name].encode())
            for name in ("host", "authorization")
            if name in headers
        ]
        self._headers.append((b"content-type", b"application/json"))

    def ask(self, method: str, path: str, body: object = None) -> Any:
        """The answer of the app. Raises `AnswerError` when it is not a good one."""
        run = anyio.run if self._own_loop else anyio.from_thread.run
        status, content = run(self._call, method, path, body)
        answer = json.loads(content) if content else {}
        if status >= 400:
            raise AnswerError(status, answer)
        return answer

    async def _call(self, method: str, path: str, body: object) -> tuple[int, bytes]:
        parts = urlsplit(path)
        sent = b"" if body is None else json.dumps(body).encode()
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parts.path,
            "raw_path": parts.path.encode(),
            "query_string": parts.query.encode(),
            "root_path": "",
            "headers": [*self._headers, (b"content-length", str(len(sent)).encode())],
            "client": None,
            "server": None,
        }
        status = 500
        content = bytearray()
        waiting: list[Message] = [{"type": "http.request", "body": sent, "more_body": False}]

        async def receive() -> Message:
            return waiting.pop() if waiting else {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                content.extend(message.get("body", b""))

        await self._app(scope, receive, send)
        return status, bytes(content)
