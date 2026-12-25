"""Passes the requests of the screens on to a team server, and its answers back."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Mapping

import httpx
from starlette.concurrency import run_in_threadpool

from nx_engine.contracts.desktop import (
    COPY_OF,
    ServerAnswer,
    ServerAwayError,
    ServerCertificateError,
    ServerRequest,
    ServerSignedOutError,
    ServerSignIn,
    TeamServer,
)
from nx_engine.contracts.security import Egress, EgressPurpose, Security
from nx_engine.core import registry
from nx_engine.modules.desktop.servers import calls
from nx_engine.modules.desktop.servers.address import host_of
from nx_engine.modules.desktop.servers.copies import MOST_IN_ONE, Copies

TIMEOUT = httpx.Timeout(120.0, connect=10.0)
"""The live events send something every 15 seconds. No other answer takes longer to begin."""
TO_SERVER = (
    "accept",
    "content-type",
    "content-length",
    "idempotency-key",
    "if-match",
    "if-none-match",
    "last-event-id",
    "range",
    "x-nx-background",
)
FROM_SERVER = (
    "accept-ranges",
    "cache-control",
    "content-disposition",
    "content-range",
    "content-type",
    "etag",
    "last-modified",
    "retry-after",
)
SIGNED_OUT = frozenset({"security.signed_out", "core.bad_token"})
NEVER_COPIED = ("/api/v1/security/", "/api/v1/core/events")
"""Settings of the login, keys and the log of who did what: nothing to read on a train."""
BUT_NEEDED = ("/api/v1/security/my-rights", "/api/v1/security/session")
"""The screens ask for these first, so that they show nothing that the user may not do."""

_log = logging.getLogger(__name__)


def may_copy(request: ServerRequest) -> bool:
    return (
        request.method == "GET"
        and "range" not in request.headers
        and (not request.path.startswith(NEVER_COPIED) or request.path in BUT_NEEDED)
    )


class Passing:
    def __init__(
        self,
        copies: Copies,
        token: Callable[[str], str | None],
        ended: Callable[[str, str], None],
    ) -> None:
        self._copies = copies
        self._token = token
        self._ended = ended
        self._client: tuple[Egress, httpx.AsyncClient] | None = None

    async def send(self, find: Callable[[], TeamServer], request: ServerRequest) -> ServerAnswer:
        def prepare() -> tuple[TeamServer, str | None, Egress]:
            server = find()
            return server, self._token(server.id), registry.get(Security).egress

        server, token, egress = await run_in_threadpool(prepare)
        if token is None or not server.is_signed_in:
            raise ServerSignedOutError(server.name)
        page = f"{request.path}?{request.query}"
        try:
            answer = await self._ask(egress, server, token, request)
        except ServerAwayError:
            if copy := await self._copy(server, request, page):
                return copy
            raise
        if answer.status_code == httpx.codes.UNAUTHORIZED:
            content = await _whole(answer)
            problem = calls.problem_in(httpx.Response(401, content=content))
            if problem and problem.code in SIGNED_OUT:
                await run_in_threadpool(self._ended, server.id, token)
                why = problem.detail if server.sign_in is ServerSignIn.PEOPLE else ""
                raise ServerSignedOutError(server.name, why)
            return _done(401, _headers(answer), content)
        headers = _headers(answer)
        body = _parts(answer)
        kind = headers.get("content-type", "")
        if (
            answer.status_code == httpx.codes.OK
            and may_copy(request)
            and kind.startswith("application/json")
            and "no-store" not in headers.get("cache-control", "")
        ):
            body = self._keeping(body, server.id, token, page, kind)
        return ServerAnswer(
            status=answer.status_code, headers=headers, body=body, close=answer.aclose
        )

    async def _ask(
        self, egress: Egress, server: TeamServer, token: str, request: ServerRequest
    ) -> httpx.Response:
        headers = {name: request.headers[name] for name in TO_SERVER if name in request.headers}
        headers["authorization"] = f"Bearer {token}"
        query = f"?{request.query}" if request.query else ""

        async def send() -> httpx.Response:
            client = self._client_of(egress)
            url = f"{server.address}{request.path}{query}"
            with calls.explained(server.address, request.method):
                return await client.send(
                    client.build_request(
                        request.method, url, headers=headers, content=request.body
                    ),
                    stream=True,
                )

        try:
            answer = await send()
        except ServerCertificateError:
            # A client keeps the authorities that it began with, and IT may have added one since. The check
            # comes before anything is sent, so the request can go out again.
            self._forget_client()
            answer = await send()
        if answer.status_code in calls.AWAY:
            content = await _whole(answer)
            kept = httpx.Response(answer.status_code, headers=_headers(answer), content=content)
            if calls.problem_in(kept) is None:
                raise ServerAwayError(host_of(server.address))
            kept.stream = httpx.ByteStream(content)
            return kept
        return answer

    def _client_of(self, egress: Egress) -> httpx.AsyncClient:
        """One for all requests, so that they share their connections. Another workspace has another check."""
        if self._client is not None and self._client[0] is not egress:
            self._forget_client()
        if self._client is None:
            self._client = egress, egress.async_client(EgressPurpose.TEAM_SERVER, timeout=TIMEOUT)
        return self._client[1]

    def _forget_client(self) -> None:
        old, self._client = self._client, None
        if old is not None:
            asyncio.get_running_loop().create_task(old[1].aclose())

    async def _copy(
        self, server: TeamServer, request: ServerRequest, page: str
    ) -> ServerAnswer | None:
        if not may_copy(request):
            return None
        copy = await run_in_threadpool(self._copies.get, server.id, page)
        if copy is None:
            return None
        headers = {"content-type": copy.content_type, COPY_OF: copy.made_at.isoformat()}
        return _done(200, headers, copy.content)

    async def _keeping(
        self, body: AsyncIterator[bytes], server_id: str, token: str, page: str, kind: str
    ) -> AsyncIterator[bytes]:
        """Pass the parts on at once, and keep them if they came to their end."""
        kept: list[bytes] | None = []
        size = 0
        async for part in body:
            size += len(part)
            if size > MOST_IN_ONE:
                kept = None
            if kept is not None:
                kept.append(part)
            yield part
        if kept is not None:
            await run_in_threadpool(self._put, server_id, token, page, kind, b"".join(kept))

    def _put(self, server_id: str, token: str, page: str, kind: str, content: bytes) -> None:
        self._copies.put(server_id, page, kind, content)
        # The user may have signed out while the answer was on its way.
        if self._token(server_id) != token:
            self._copies.drop(server_id, page)


def _headers(answer: httpx.Response) -> Mapping[str, str]:
    headers = {name: answer.headers[name] for name in FROM_SERVER if name in answer.headers}
    if "content-length" in answer.headers and "content-encoding" not in answer.headers:
        headers["content-length"] = answer.headers["content-length"]
    return headers


async def _whole(answer: httpx.Response) -> bytes:
    content = bytearray()
    async for part in _parts(answer):
        content += part
        if len(content) > calls.MAX_ANSWER:
            break
    return bytes(content)


async def _parts(answer: httpx.Response) -> AsyncIterator[bytes]:
    try:
        async for part in answer.aiter_bytes():
            yield part
    finally:
        with contextlib.suppress(httpx.HTTPError):
            await answer.aclose()


def _done(status: int, headers: Mapping[str, str], content: bytes) -> ServerAnswer:
    async def once() -> AsyncIterator[bytes]:
        yield content

    async def nothing() -> None: ...

    return ServerAnswer(status=status, headers=headers, body=once(), close=nothing)
