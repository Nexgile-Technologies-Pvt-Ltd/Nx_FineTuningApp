"""One request to one model, and its answer on the way to the caller."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import httpx2

from nx_gateway import sse
from nx_gateway.errors import GatewayError, model_error
from nx_gateway.log import Entry
from nx_gateway.masking import Masker
from nx_gateway.settings import Settings, Target
from nx_gateway.signals import Answer
from nx_gateway.timing import Stopwatch

type Message = MutableMapping[str, Any]
type Send = Callable[[Message], Awaitable[None]]

CHAT = "chat/completions"
EMBEDDINGS = "embeddings"
OPERATIONS = (CHAT, EMBEDDINGS)

#: Errors that the caller can correct. They go back as the model wrote them.
_CALLER_CAN_CORRECT = (400, 409, 413, 415, 422)
_MAX_ERROR_BYTES = 256 * 1024

#: A service that refuses to say how sure it is of each token answers in one of these ways.
REFUSES_CONFIDENCE = ("router.model_refused_request", "router.model_key_refused")


def asked_way(target: Target, *, streamed: bool, has_tools: bool) -> tuple[object, ...]:
    """Whether a service gives the confidence can depend on all of this."""
    return target.id, target.base_url, target.upstream_model, streamed, has_tools


#: Windows asks a closed port on this computer again and again, and says only after two seconds
#: that nobody is there (docs/decisions/E19.5.md). A program that is there answers in a moment.
LOCAL_CONNECT_SECONDS: float | None = 1.0 if sys.platform == "win32" else None

#: For English text. Only used when the model does not count itself.
CHARACTERS_PER_TOKEN = 4
_NOT_TEXT = ("role", "id", "type", "index", "finish_reason", "logprobs")


class Reply:
    """The answer to the caller. It knows whether anything was sent yet."""

    def __init__(self, send: Send, request_id: str, watch: Stopwatch, masker: Masker) -> None:
        self.marks: dict[str, str] = {}
        """More headers, about the way that led to this answer."""
        self._send = send
        self._masker = masker
        self._request_id = request_id
        self._watch = watch
        self.status: int | None = None
        self.is_complete = False
        """The end of the answer is on its way. Many callers hang up then, and the server also
        calls that a caller who left."""
        self.on_start: Callable[[], None] | None = None

    def send_by(self, send: Send) -> None:
        self._send = send

    @property
    def started(self) -> bool:
        """From now on, no other model can answer this request."""
        return self.status is not None

    async def start(self, status: int, headers: dict[str, str]) -> None:
        self.status = status
        if self.on_start is not None:
            self.on_start()
        headers = headers | self.marks | {"x-nx-request-id": self._request_id}
        encoded = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()]
        await self._pass_on({"type": "http.response.start", "status": status, "headers": encoded})

    async def write(self, data: bytes, *, more: bool) -> None:
        self.is_complete |= not more
        await self._pass_on({"type": "http.response.body", "body": data, "more_body": more})

    async def whole(self, status: int, data: bytes, headers: dict[str, str]) -> None:
        await self.start(status, headers | {"content-length": str(len(data))})
        await self.write(data, more=False)

    async def answer(self, data: bytes) -> None:
        """A whole answer of a model."""
        model_ms, added_ms = self._watch.not_ours * 1000, self._watch.added_ms()
        timing = f"model;dur={model_ms:.1f}, gateway;dur={added_ms:.1f}"
        await self.whole(200, data, {"content-type": "application/json", "server-timing": timing})

    async def error(self, error: GatewayError) -> None:
        headers = {"content-type": "application/json"} | error.headers
        if self.started:
            # A part of a stream is out, so the status cannot change any more. This event
            # makes the client raise an error, and then the stream ends.
            await self.write(self._masker.data(sse.error_event(error.body())), more=False)
        else:
            await self.whole(error.status, self._masker.data(error.encode()), headers)

    async def _pass_on(self, message: Message) -> None:
        with self._watch.waiting():
            await self._send(message)


@dataclass(slots=True)
class Heard:
    """How much of an answer came, to estimate its tokens. It keeps no text."""

    pieces: int = 0
    characters: int = 0

    def listen(self, part: object) -> None:
        if (length := _text_length(part)) > 0:
            self.pieces += 1
            self.characters += length

    @property
    def tokens(self) -> int:
        """Most model servers send one token for each piece. Others put several into one."""
        return max(self.pieces, -(-self.characters // CHARACTERS_PER_TOKEN))


def _text_length(part: object) -> int:
    if isinstance(part, str):
        return len(part)
    if isinstance(part, dict):
        return sum(_text_length(v) for name, v in part.items() if name not in _NOT_TEXT)
    if isinstance(part, list):
        return sum(map(_text_length, part))
    return 0


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    """When ``run`` returns, the caller has the whole answer, unless ``holds`` is set. When it
    raises an error and ``reply.started`` is still false, the caller has got nothing yet."""

    settings: Settings
    target: Target
    key: str | None
    """The key of the service behind the model."""
    client: httpx2.AsyncClient
    payload: dict[str, Any]
    entry: Entry
    reply: Reply
    watch: Stopwatch
    hear: Callable[[dict[str, Any]], None] = lambda part: None
    """Gets the first answer in whole or in pieces, to know the conversation again."""
    looks: bool = False
    """Somebody wants to know if this answer is good enough."""
    asks_confidence: bool = False
    """The model has to say how sure it is of each token. The caller does not see that."""
    holds: bool = False
    """A whole answer comes back from ``run`` instead of going to the caller."""
    last_words: Callable[[Answer], str | None] = lambda answer: None
    """Called at the end of a stream. The caller gets the text as a comment, which every
    reader of such a stream skips."""
    answer: Answer = field(default_factory=Answer)
    heard: Heard = field(default_factory=Heard)

    async def run(self) -> bytes | None:
        request, hide_usage = self._request()
        latest = asyncio.get_running_loop().time() + self.settings.timeouts.first_byte_seconds
        response = await self._send(request, latest)
        try:
            if response.status_code != 200:
                raise await self._refusal(response)
            if response.headers.get("content-type", "").startswith("text/event-stream"):
                await self._stream(response, latest, hide_usage=hide_usage)
                return None
            data = await self._whole(response)
            if self.holds:
                return data
            await self.reply.answer(data)
            return None
        finally:
            self._estimate_usage()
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
        if self.asks_confidence:
            payload |= {"logprobs": True, "top_logprobs": 1}
        headers = {
            "content-type": "application/json",
            "accept": "text/event-stream" if self.entry.streamed else "application/json",
            "accept-encoding": "identity",
            "user-agent": "nx-gateway",
            "x-request-id": self.entry.id,
        }
        if self.entry.asked:  # A question in shadow belongs to no trace.
            headers["traceparent"] = (
                f"00-{self.entry.trace_id}-{self.entry.asked[-1]['span_id']}-01"
            )
        if self.key is not None:
            headers["authorization"] = f"Bearer {self.key}"
        connect = self.settings.timeouts.connect_seconds
        if LOCAL_CONNECT_SECONDS is not None and target.is_local:
            connect = min(connect, LOCAL_CONNECT_SECONDS)
        # Built by hand, not by the client, so that no cookie of an earlier answer goes out.
        request = httpx2.Request(
            "POST",
            f"{(target.base_url or '').rstrip('/')}/{self.entry.operation}",
            headers=headers,
            content=json.dumps(payload, separators=(",", ":")).encode("ascii"),
            extensions={
                "timeout": httpx2.Timeout(None, connect=connect, write=30).as_dict(),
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

    async def _whole(self, response: httpx2.Response) -> bytes:
        data = await self._read(response, self.settings.limits.max_answer_bytes)
        answer = _object(data)
        if answer is None or (answer.get("error") and not answer.get("choices")):
            raise model_error(
                "router.answer_not_readable",
                f"The model “{self.target.name}” sent something that is not an answer.",
                "Check that its address belongs to an OpenAI-compatible service.",
            )
        self._note_usage(answer)
        self.heard.listen(answer.get("choices"))
        for choice in _choices(answer):
            if self.looks:
                self.answer.listen(choice)
            if choice.get("index", 0) == 0 and isinstance(choice.get("message"), dict):
                self.hear(choice["message"])
        return self._without_logprobs(answer) or data

    def _without_logprobs(self, answer: dict[str, Any]) -> bytes | None:
        """None when there is nothing to hide."""
        choices = [choice for choice in _choices(answer) if choice.get("logprobs") is not None]
        if not self.asks_confidence or not choices:
            return None
        for choice in choices:
            choice["logprobs"] = None
        return json.dumps(answer, separators=(",", ":")).encode("ascii")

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
                            done = self.reply.is_complete = True
                            out += self._comment()
                        elif data is not None:
                            chunk = _object(data)
                            if chunk is not None:
                                if chunk.get("error"):
                                    raise self._broke_off()
                                finished |= self._note_chunk(chunk)
                                if hide_usage and chunk.get("usage") and not chunk.get("choices"):
                                    continue
                                if (changed := self._without_logprobs(chunk)) is not None:
                                    event = b"data: " + changed + b"\n\n"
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
            self.reply.is_complete = True
            await self._pass_on(self._comment() + sse.DONE)
        await self.reply.write(b"", more=False)

    def _comment(self) -> bytes:
        text = self.last_words(self.answer)
        return f": {text}\n\n".encode() if text is not None else b""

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
        for choice in _choices(chunk):
            finished |= choice.get("finish_reason") is not None
            if self.looks:
                self.answer.listen(choice)
            delta = choice.get("delta")
            if isinstance(delta, dict) and choice.get("index", 0) == 0:
                self.hear(delta)
            has_content = isinstance(delta, dict) and any(
                value for name, value in delta.items() if name != "role"
            )
            if has_content:
                self.heard.listen(delta)
                if self.entry.first_token_ms is None:
                    self.entry.first_token_ms = self.watch.elapsed_ms()
        return finished

    def _note_usage(self, answer: dict[str, Any]) -> None:
        usage = answer.get("usage")
        if not isinstance(usage, dict):
            return
        self.entry.input_tokens = count(usage.get("prompt_tokens"))
        self.entry.output_tokens = count(usage.get("completion_tokens"))
        if self.entry.operation != CHAT and self.entry.output_tokens is None:
            self.entry.output_tokens = 0
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            self.entry.cached_input_tokens = count(details.get("cached_tokens"))

    def _estimate_usage(self) -> None:
        """An answer costs money too when the caller hung up, the model broke off, or its
        service does not count. Without any piece of an answer, nobody knows."""
        entry, heard = self.entry, self.heard
        if not heard.pieces or None not in (entry.input_tokens, entry.output_tokens):
            return
        if entry.input_tokens is None:
            entry.input_tokens = count(entry.details.get("request_tokens")) or 0
        if entry.output_tokens is None:
            entry.output_tokens = heard.tokens
        entry.usage_estimated = True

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


def _choices(answer: dict[str, Any]) -> list[dict[str, Any]]:
    choices = answer.get("choices")
    return [c for c in choices if isinstance(c, dict)] if isinstance(choices, list) else []


def _object(data: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
