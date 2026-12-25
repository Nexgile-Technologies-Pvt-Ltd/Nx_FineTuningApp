"""One request to one model, and its answer on the way to the caller."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

import httpx2

from nx_gateway import sse
from nx_gateway.errors import GatewayError, model_error
from nx_gateway.log import Entry
from nx_gateway.settings import Settings, Target
from nx_gateway.timing import Stopwatch

type Message = MutableMapping[str, Any]
type Send = Callable[[Message], Awaitable[None]]

CHAT = "chat/completions"
EMBEDDINGS = "embeddings"
OPERATIONS = (CHAT, EMBEDDINGS)

#: Errors that the caller can correct. They go back as the model wrote them.
_CALLER_CAN_CORRECT = (400, 409, 413, 415, 422)
_MAX_ERROR_BYTES = 256 * 1024


class Reply:
    """The answer to the caller. It knows whether anything was sent yet."""

    def __init__(self, send: Send, request_id: str, watch: Stopwatch) -> None:
        self._send = send
        self._request_id = request_id
        self._watch = watch
        self.status: int | None = None
        self.on_start: Callable[[], None] | None = None

    @property
    def started(self) -> bool:
        """From now on, no other model can answer this request."""
        return self.status is not None

    async def start(self, status: int, headers: dict[str, str]) -> None:
        self.status = status
        if self.on_start is not None:
            self.on_start()
        headers = headers | {"x-nx-request-id": self._request_id}
        encoded = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()]
        await self._pass_on({"type": "http.response.start", "status": status, "headers": encoded})

    async def write(self, data: bytes, *, more: bool) -> None:
        await self._pass_on({"type": "http.response.body", "body": data, "more_body": more})

    async def whole(self, status: int, data: bytes, headers: dict[str, str]) -> None:
        await self.start(status, headers | {"content-length": str(len(data))})
        await self.write(data, more=False)

    async def error(self, error: GatewayError) -> None:
        await self.whole(
            error.status, error.encode(), {"content-type": "application/json"} | error.headers
        )

    async def _pass_on(self, message: Message) -> None:
        with self._watch.waiting():
            await self._send(message)


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    """When ``run`` returns, the caller has the whole answer. When it raises an error and
    ``reply.started`` is still false, the caller has got nothing yet."""

    settings: Settings
    target: Target
    key: str | None
    """The key of the service behind the model."""
    client: httpx2.AsyncClient
    payload: dict[str, Any]
    entry: Entry
    reply: Reply
    watch: Stopwatch

    async def run(self) -> None:
        request, hide_usage = self._request()
        latest = asyncio.get_running_loop().time() + self.settings.timeouts.first_byte_seconds
        response = await self._send(request, latest)
        try:
            if response.status_code != 200:
                raise await self._refusal(response)
            if response.headers.get("content-type", "").startswith("text/event-stream"):
                await self._stream(response, latest, hide_usage=hide_usage)
            else:
                await self._whole(response)
        finally:
            await response.aclose()

    # The request

    def _request(self) -> tuple[httpx2.Request, bool]:
        """Every field goes on as it came, known or not. Only ``model`` changes, and a
        stream is asked for its token count."""
        target = self.target
        payload = self.payload | {"model": target.upstream_model}
        hide_usage = False
        if self.entry.streamed and self.entry.operation == CHAT and target.stream_usage:
            options = payload.get("stream_options")
            options = options if isinstance(options, dict) else {}
            hide_usage = options.get("include_usage") is not True
            payload["stream_options"] = options | {"include_usage": True}
        headers = {
            "content-type": "application/json",
            "accept": "text/event-stream" if self.entry.streamed else "application/json",
            "accept-encoding": "identity",
            "user-agent": "nx-gateway",
            "x-request-id": self.entry.id,
        }
        if self.key is not None:
            headers["authorization"] = f"Bearer {self.key}"
        # Built by hand, not by the client, so that no cookie of an earlier answer goes out.
        request = httpx2.Request(
            "POST",
            f"{(target.base_url or '').rstrip('/')}/{self.entry.operation}",
            headers=headers,
            content=json.dumps(payload, separators=(",", ":")).encode("ascii"),
            extensions={
                "timeout": httpx2.Timeout(
                    None, connect=self.settings.timeouts.connect_seconds, write=30
                ).as_dict(),
                "trace": self.watch.trace,
            },
        )
        return request, hide_usage

    async def _send(self, request: httpx2.Request, latest: float) -> httpx2.Response:
        try:
            async with asyncio.timeout_at(latest):
                return await self.client.send(request, stream=True)
        except (TimeoutError, httpx2.WriteTimeout):
            raise self._too_slow() from None
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            raise model_error(
                "router.model_unreachable",
                f"The gateway cannot reach the model “{self.target.name}”.",
                "Check that the model is running and that its address is right.",
            ) from None
        except httpx2.HTTPError:
            raise self._broke_off() from None

    # The answer

    async def _pieces(
        self, response: httpx2.Response, latest: float | None = None
    ) -> AsyncGenerator[bytes]:
        """The bytes of the answer. Waiting for them is the time of the model. ``latest`` is
        when the first event of a stream must be there: some servers send their headers at
        once, and only then read a long prompt."""
        idle = self.settings.timeouts.idle_seconds
        pieces = response.aiter_raw()
        loop = asyncio.get_running_loop()
        while True:
            not_started = latest is not None and not self.reply.started
            until = latest if latest is not None and not_started else loop.time() + idle
            try:
                with self.watch.waiting():
                    async with asyncio.timeout_at(until):
                        piece = await anext(pieces, None)
            except TimeoutError:
                if not_started:
                    raise self._too_slow() from None
                raise model_error(
                    "router.model_stopped",
                    f"The model “{self.target.name}” sent nothing for {idle:g} seconds.",
                    "Send the request again. If it happens again, look at the model server.",
                    status=504,
                ) from None
            except httpx2.HTTPError:
                raise self._broke_off() from None
            if piece is None:
                return
            yield piece

    async def _read(self, response: httpx2.Response, limit: int) -> bytes:
        data = bytearray()
        async with aclosing(self._pieces(response)) as pieces:
            async for piece in pieces:
                data += piece
                if len(data) > limit:
                    raise model_error(
                        "router.answer_too_large",
                        f"The answer of “{self.target.name}” is larger than {limit:,} bytes.",
                        "Ask for a shorter answer, or raise the limit on the router screen.",
                    )
        return bytes(data)

    async def _whole(self, response: httpx2.Response) -> None:
        data = await self._read(response, self.settings.limits.max_answer_bytes)
        answer = _object(data)
        if answer is None or (answer.get("error") and not answer.get("choices")):
            raise model_error(
                "router.answer_not_readable",
                f"The model “{self.target.name}” sent something that is not an answer.",
                "Check that its address belongs to an OpenAI-compatible service.",
            )
        self._note_usage(answer)
        model_ms = self.watch.not_ours * 1000
        added_ms = self.watch.added_ms()
        await self.reply.whole(
            200,
            data,
            {
                "content-type": "application/json",
                "server-timing": f"model;dur={model_ms:.1f}, gateway;dur={added_ms:.1f}",
            },
        )

    async def _stream(self, response: httpx2.Response, latest: float, *, hide_usage: bool) -> None:
        splitter = sse.EventSplitter(self.settings.limits.max_answer_bytes)
        finished = done = False
        async with aclosing(self._pieces(response, latest)) as pieces:
            async for piece in pieces:
                out = bytearray()
                try:
                    for event in splitter.feed(piece):
                        data = sse.event_data(event)
                        if data is None and not self.reply.started and not out:
                            # A comment only keeps the line open. Before the answer it stays
                            # here, so that another model can still answer.
                            continue
                        if data is not None and data.strip() == b"[DONE]":
                            done = True
                        elif data is not None:
                            chunk = _object(data)
                            if chunk is not None:
                                if chunk.get("error"):
                                    raise self._broke_off()
                                finished |= self._note_chunk(chunk)
                                if hide_usage and chunk.get("usage") and not chunk.get("choices"):
                                    continue
                        out += event
                except sse.TooLongError:
                    raise self._broke_off() from None
                finally:
                    if out:
                        await self._pass_on(bytes(out))
                if done:
                    break
        if not done:
            if not finished or splitter.rest().strip():
                raise self._broke_off()
            # Some servers end without the mark, although the answer is complete.
            await self._pass_on(sse.DONE)
        await self.reply.write(b"", more=False)

    async def _pass_on(self, events: bytes) -> None:
        """The answer starts with its first event, not with the headers of the model."""
        if not self.reply.started:
            await self.reply.start(
                200,
                {
                    "content-type": "text/event-stream; charset=utf-8",
                    "cache-control": "no-cache",
                    "x-accel-buffering": "no",
                },
            )
        await self.reply.write(events, more=True)

    # What the log gets to know

    def _note_chunk(self, chunk: dict[str, Any]) -> bool:
        """Read the counts and times. True when this piece says why the answer ended."""
        self._note_usage(chunk)
        finished = False
        choices = chunk.get("choices")
        for choice in choices if isinstance(choices, list) else ():
            if not isinstance(choice, dict):
                continue
            finished |= choice.get("finish_reason") is not None
            delta = choice.get("delta")
            has_content = isinstance(delta, dict) and any(
                value for name, value in delta.items() if name != "role"
            )
            if has_content and self.entry.first_token_ms is None:
                self.entry.first_token_ms = self.watch.elapsed_ms()
        return finished

    def _note_usage(self, answer: dict[str, Any]) -> None:
        usage = answer.get("usage")
        if not isinstance(usage, dict):
            return
        self.entry.input_tokens = count(usage.get("prompt_tokens"))
        self.entry.output_tokens = count(usage.get("completion_tokens"))
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            self.entry.cached_input_tokens = count(details.get("cached_tokens"))

    # Errors

    def _too_slow(self) -> GatewayError:
        seconds = self.settings.timeouts.first_byte_seconds
        return model_error(
            "router.model_too_slow",
            f"The model “{self.target.name}” did not start to answer within {seconds:g} seconds.",
            "Send a shorter prompt, or raise the time limit on the router screen.",
            status=504,
        )

    def _broke_off(self) -> GatewayError:
        return model_error(
            "router.model_broke_off",
            f"The model “{self.target.name}” stopped before its answer was complete.",
            "Send the request again. If it happens again, look at the model server.",
        )

    async def _refusal(self, response: httpx2.Response) -> GatewayError:
        """Turn an error of the model into one that is true for the caller."""
        status, name = response.status_code, self.target.name
        retry = response.headers.get("retry-after")
        headers = {"retry-after": retry} if retry else {}
        if status in _CALLER_CAN_CORRECT:
            return ModelRefusedError(
                status, name, _object(await self._read(response, _MAX_ERROR_BYTES))
            )
        if status == 429:
            return GatewayError(
                429,
                "router.model_busy",
                f"The model “{name}” takes no more requests now.",
                "Wait a moment, then try again.",
                kind="rate_limit_error",
                headers=headers,
            )
        if status in (401, 403):
            # Not the caller's key. Passing the status on would send them the wrong way.
            return model_error(
                "router.model_key_refused",
                f"The service behind “{name}” did not accept our key.",
                "Enter the key of this service again on the router screen.",
            )
        if status == 404:
            return model_error(
                "router.model_not_found",
                f"The service behind “{name}” does not know this model.",
                "Check the model name and the address on the router screen.",
            )
        error = model_error(
            "router.model_failed",
            f"The model “{name}” answered with the error {status}.",
            "Try again. If it happens again, look at the model server.",
            status=status if status in (503, 504) else 502,
        )
        error.headers = headers
        return error


class ModelRefusedError(GatewayError):
    """The model did not accept the request. Its own words help the caller most."""

    def __init__(self, status: int, name: str, answer: dict[str, Any] | None) -> None:
        if status == 413 or _is_too_long(answer):
            code = "router.request_too_long"
            message = f"This request is longer than the model “{name}” can read."
            next_step = "Send less text, or ask for a shorter answer."
        else:
            code = "router.model_refused_request"
            message = f"The model “{name}” did not accept this request."
            next_step = "Check the fields of the request."
        super().__init__(status, code, message, next_step)
        self._answer = answer if answer is not None and answer.get("error") else None

    def body(self) -> dict[str, Any]:
        return self._answer if self._answer is not None else super().body()


def _is_too_long(answer: dict[str, Any] | None) -> bool:
    """Each server says it in its own way, see docs/decisions/E19.5.md. A server that says
    it in yet another way gets a clear error, but no other model."""
    error = answer.get("error") if answer is not None else None
    if not isinstance(error, dict):
        return False
    return (
        error.get("code") == "context_length_exceeded"
        or error.get("type") == "exceed_context_size_error"
        or "maximum context length" in str(error.get("message"))
    )


def _object(data: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
