"""One request on its way from an agent to a model and back."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, MutableMapping
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any

import httpx2

from nx_gateway import errors, sse
from nx_gateway.decide import Book, Decision, Request, TaskNotAllowedError, decide
from nx_gateway.errors import GatewayError, model_error
from nx_gateway.ids import new_id
from nx_gateway.log import Entry, Result
from nx_gateway.runtime import Runtime
from nx_gateway.settings import Agent, Key, Limits, Target
from nx_gateway.timing import Stopwatch

logger = logging.getLogger(__name__)

type Message = MutableMapping[str, Any]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[Message], Awaitable[None]]

CHAT = "chat/completions"
EMBEDDINGS = "embeddings"
OPERATIONS = (CHAT, EMBEDDINGS)

#: The name to send as ``model``. The router then chooses.
AUTO = "auto"

#: For the price before the model has counted: an estimate, and it is only used to compare.
BYTES_PER_TOKEN = 4

#: Errors that the caller can correct. They go back as the model wrote them.
_CALLER_CAN_CORRECT = (400, 409, 413, 415, 422)
_MAX_ERROR_BYTES = 256 * 1024


class CallerGoneError(Exception):
    """The caller hung up. Nobody is left to answer."""


class Reply:
    """The answer to the caller. It knows whether anything was sent yet."""

    def __init__(self, send: Send, request_id: str, watch: Stopwatch) -> None:
        self._send = send
        self._request_id = request_id
        self._watch = watch
        self.status: int | None = None

    async def start(self, status: int, headers: dict[str, str]) -> None:
        self.status = status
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


class Exchange:
    def __init__(
        self, runtime: Runtime, operation: str, scope: Message, receive: Receive, send: Send
    ) -> None:
        self.runtime = runtime
        self.watch = Stopwatch()
        self.entry = Entry(id=new_id(), at=datetime.now(UTC), operation=operation)
        self.reply = Reply(send, self.entry.id, self.watch)
        self._scope = scope
        self._receive = receive

    async def run(self, slug: str) -> None:
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in self._scope["headers"]}
        try:
            agent, key = self.runtime.authenticate(slug, headers.get("authorization"))
        except GatewayError as error:
            await self.reply.error(error)
            return
        entry = self.entry
        entry.agent_id, entry.project_id = agent.id, agent.project_id
        entry.key_id, entry.is_test = key.id, key.is_test
        if conversation := headers.get("x-nx-conversation"):
            entry.conversation_digest = self.runtime.digests.conversation(conversation)
        settings = self.runtime.settings
        entry.settings_revision = settings.revision
        if settings.policy is not None:
            entry.policy_version_id = settings.policy.version_id
            entry.policy_number = settings.policy.number
        try:
            await self._handle(agent, key, headers)
        except CallerGoneError:
            entry.result = Result.CANCELLED
        except GatewayError as error:
            await self._fail(error)
        except Exception:
            # The type and the place are enough to find it. A message could hold text.
            logger.exception("Unexpected error in request %s", entry.id)
            await self._fail(
                errors.model_error(
                    "router.internal_error",
                    "The gateway could not handle this request.",
                    "Try again. If it happens again, look at the router screen.",
                    status=500,
                )
            )
        finally:
            entry.status = self.reply.status
            entry.total_ms = self.watch.elapsed_ms()
            entry.added_ms = self.watch.added_ms()
            if entry.result is Result.ANSWERED:
                self.runtime.added_times.add(entry.added_ms)
            self.runtime.log.add(entry)

    async def _handle(self, agent: Agent, key: Key, headers: dict[str, str]) -> None:
        # One request uses one set of settings, also when new ones arrive meanwhile.
        book = self.runtime.book
        body = await self._read_body(headers, book.settings.limits)
        payload = _parse(body)
        self.entry.streamed = payload.get("stream") is True
        if (user := _user(headers, payload)) is not None:
            self.entry.user_digest = self.runtime.digests.user(user)
        decision = self._decide(book, agent, key, headers, payload, len(body))
        target = book.targets[decision.plan[0]]
        self._note_target(target)
        self.runtime.log.begin(self.entry)
        with self.runtime.answering(target):
            await self._until_caller_leaves(self._ask(target, payload))

    def _decide(
        self,
        book: Book,
        agent: Agent,
        key: Key,
        headers: dict[str, str],
        payload: dict[str, Any],
        size: int,
    ) -> Decision:
        name = headers.get("x-nx-task") or payload["model"]
        longest = payload.get("max_completion_tokens", payload.get("max_tokens"))
        request = Request(
            agent_id=agent.id,
            at=self.entry.at,
            named_task=None if name == AUTO else name,
            data_class=headers.get("x-nx-data-class") or None,
            region=headers.get("x-nx-region") or None,
            user_group=headers.get("x-nx-user-group") or None,
            has_tools=bool(payload.get("tools") or payload.get("functions")),
            input_tokens=size // BYTES_PER_TOKEN,
            max_output_tokens=_count(longest),
        )
        try:
            decision = decide(book, request, key)
        except TaskNotAllowedError:
            raise GatewayError(
                403,
                "router.task_not_allowed",
                "The key of this agent is not for this task.",
                "Name a task that the key is for, or allow this task on the router screen.",
                kind="permission_error",
            ) from None
        self.entry.task, self.entry.decision = decision.task, decision.as_dict(book)
        self.entry.details = {
            **decision.details,
            "has_tools": request.has_tools,
            "request_tokens": request.input_tokens,
            "max_output_tokens": request.max_output_tokens,
        }
        if not decision.candidates:
            raise GatewayError(
                503,
                "router.no_model",
                decision.reason,
                "Choose a model for this agent on the router screen.",
                kind="api_error",
            )
        if not decision.plan:
            reasons = " ".join(
                f"“{book.targets[c.target_id].name}”: {c.reason}" for c in decision.candidates
            )
            raise GatewayError(
                403,
                "router.no_model_allowed",
                f"{decision.reason} {reasons}".strip(),
                "Look at the rules and the tests on the router screen.",
                kind="permission_error",
            )
        return decision

    def _note_target(self, target: Target) -> None:
        self.entry.target_id = target.id
        self.entry.line_id, self.entry.version_id = target.line_id, target.version_id
        self.entry.endpoint_id = target.endpoint_id
        self.entry.kind = target.kind.value

    async def _fail(self, error: GatewayError) -> None:
        self.entry.error_code = error.code
        busy = error.code == "router.model_busy"
        self.entry.result = Result.FAILED if busy or error.status >= 500 else Result.REFUSED
        if self.reply.status is None:
            await self.reply.error(error)
        else:
            # Part of a stream is out, so the status cannot change any more. This event
            # makes the client raise an error, and then the stream ends.
            self.entry.result = Result.INTERRUPTED
            await self.reply.write(sse.error_event(error.body()), more=False)

    # The request

    async def _read_body(self, headers: dict[str, str], limits: Limits) -> bytes:
        too_large = GatewayError(
            413,
            "router.request_too_large",
            f"This request is larger than the limit of {limits.max_request_bytes:,} bytes.",
            "Send less text or smaller pictures, or raise the limit on the router screen.",
        )
        stated = headers.get("content-length", "")
        if stated.isdigit() and int(stated) > limits.max_request_bytes:
            raise too_large
        body = bytearray()
        try:
            with self.watch.waiting():
                async with asyncio.timeout(limits.receive_seconds):
                    more = True
                    while more:
                        message = await self._receive()
                        if message["type"] == "http.disconnect":
                            raise CallerGoneError
                        body += message.get("body", b"")
                        more = message.get("more_body", False)
                        if len(body) > limits.max_request_bytes:
                            raise too_large
        except TimeoutError:
            raise GatewayError(
                408,
                "router.request_too_slow",
                f"The request did not arrive within {limits.receive_seconds:g} seconds.",
                "Check the network, then send it again.",
            ) from None
        return bytes(body)

    async def _until_caller_leaves(self, work: Awaitable[None]) -> None:
        """Run ``work``, and stop it as soon as the caller hangs up."""

        async def caller_left() -> None:
            while (await self._receive())["type"] != "http.disconnect":
                pass

        answer = asyncio.ensure_future(work)
        left = asyncio.ensure_future(caller_left())
        try:
            await asyncio.wait({answer, left}, return_when=asyncio.FIRST_COMPLETED)
            if not answer.done():
                raise CallerGoneError
            await answer
        finally:
            for task in (answer, left):
                task.cancel()
            # Wait until the connection to the model is really closed.
            await asyncio.gather(answer, left, return_exceptions=True)

    # The model

    async def _ask(self, target: Target, payload: dict[str, Any]) -> None:
        total = target.timeouts.total_seconds
        try:
            async with asyncio.timeout(total):
                await self._ask_in_time(target, payload)
        except TimeoutError:
            raise model_error(
                "router.model_too_slow",
                f"The model “{target.name}” did not finish within {total:g} seconds.",
                "Ask for a shorter answer, or raise the time limit of this model.",
                status=504,
            ) from None

    async def _ask_in_time(self, target: Target, payload: dict[str, Any]) -> None:
        request, hide_usage = self._request(target, payload)
        response = await self._send(target, request)
        try:
            if response.status_code != 200:
                raise await self._refusal(target, response)
            if response.headers.get("content-type", "").startswith("text/event-stream"):
                await self._stream(target, response, hide_usage=hide_usage)
            else:
                await self._whole(target, response)
        finally:
            await response.aclose()

    def _request(self, target: Target, payload: dict[str, Any]) -> tuple[httpx2.Request, bool]:
        """Every field goes on as it came, known or not. Only ``model`` changes, and a
        stream is asked for its token count."""
        payload = payload | {"model": target.upstream_model}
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
        key = self.runtime.service_key(target)
        if key is not None:
            headers["authorization"] = f"Bearer {key}"
        # Built by hand, not by the client, so that no cookie of an earlier answer goes out.
        request = httpx2.Request(
            "POST",
            f"{(target.base_url or '').rstrip('/')}/{self.entry.operation}",
            headers=headers,
            content=json.dumps(payload, separators=(",", ":")).encode("ascii"),
            extensions={
                "timeout": httpx2.Timeout(
                    None, connect=target.timeouts.connect_seconds, write=30
                ).as_dict(),
                "trace": self.watch.trace,
            },
        )
        return request, hide_usage

    async def _send(self, target: Target, request: httpx2.Request) -> httpx2.Response:
        limits = target.timeouts
        try:
            async with asyncio.timeout(limits.connect_seconds + limits.first_byte_seconds):
                return await self.runtime.client_for(target).send(request, stream=True)
        except (TimeoutError, httpx2.WriteTimeout):
            raise model_error(
                "router.model_too_slow",
                f"The model “{target.name}” did not start to answer within "
                f"{limits.first_byte_seconds:g} seconds.",
                "Send a shorter prompt, or raise the time limit of this model.",
                status=504,
            ) from None
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            raise model_error(
                "router.model_unreachable",
                f"The gateway cannot reach the model “{target.name}”.",
                "Check that the model is running and that its address is right.",
            ) from None
        except httpx2.HTTPError:
            raise _broke_off(target) from None

    async def _pieces(self, target: Target, response: httpx2.Response) -> AsyncGenerator[bytes]:
        """The bytes of the answer. Waiting for them is the time of the model."""
        idle = target.timeouts.idle_seconds
        pieces = response.aiter_raw()
        while True:
            try:
                with self.watch.waiting():
                    async with asyncio.timeout(idle):
                        piece = await anext(pieces, None)
            except TimeoutError:
                raise model_error(
                    "router.model_stopped",
                    f"The model “{target.name}” sent nothing for {idle:g} seconds.",
                    "Send the request again. If it happens again, look at the model server.",
                    status=504,
                ) from None
            except httpx2.HTTPError:
                raise _broke_off(target) from None
            if piece is None:
                return
            yield piece

    async def _read(self, target: Target, response: httpx2.Response, limit: int) -> bytes:
        data = bytearray()
        async with aclosing(self._pieces(target, response)) as pieces:
            async for piece in pieces:
                data += piece
                if len(data) > limit:
                    raise model_error(
                        "router.answer_too_large",
                        f"The answer of “{target.name}” is larger than {limit:,} bytes.",
                        "Ask for a shorter answer, or raise the limit on the router screen.",
                    )
        return bytes(data)

    async def _whole(self, target: Target, response: httpx2.Response) -> None:
        data = await self._read(target, response, self.runtime.settings.limits.max_answer_bytes)
        answer = _object(data)
        if answer is None:
            raise model_error(
                "router.answer_not_readable",
                f"The model “{target.name}” sent something that is not an answer.",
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
        self.entry.result = Result.ANSWERED

    async def _stream(self, target: Target, response: httpx2.Response, *, hide_usage: bool) -> None:
        splitter = sse.EventSplitter(self.runtime.settings.limits.max_answer_bytes)
        finished = done = False
        await self.reply.start(
            200,
            {
                "content-type": "text/event-stream; charset=utf-8",
                "cache-control": "no-cache",
                "x-accel-buffering": "no",
            },
        )
        async with aclosing(self._pieces(target, response)) as pieces:
            async for piece in pieces:
                out = bytearray()
                try:
                    for event in splitter.feed(piece):
                        data = sse.event_data(event)
                        if data is not None and data.strip() == b"[DONE]":
                            done = True
                        elif data is not None:
                            chunk = _object(data)
                            if chunk is not None:
                                if chunk.get("error"):
                                    raise _broke_off(target)
                                finished |= self._note_chunk(chunk)
                                if hide_usage and chunk.get("usage") and not chunk.get("choices"):
                                    continue
                        out += event
                except sse.TooLongError:
                    raise _broke_off(target) from None
                finally:
                    if out:
                        await self.reply.write(bytes(out), more=True)
                if done:
                    break
        if not done:
            if not finished or splitter.rest().strip():
                raise _broke_off(target)
            # Some servers end without the mark, although the answer is complete.
            await self.reply.write(sse.DONE, more=True)
        self.entry.result = Result.ANSWERED
        await self.reply.write(b"", more=False)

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
        self.entry.input_tokens = _count(usage.get("prompt_tokens"))
        self.entry.output_tokens = _count(usage.get("completion_tokens"))
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            self.entry.cached_input_tokens = _count(details.get("cached_tokens"))

    async def _refusal(self, target: Target, response: httpx2.Response) -> GatewayError:
        """Turn an error of the model into one that is true for the caller."""
        status = response.status_code
        retry = response.headers.get("retry-after")
        headers = {"retry-after": retry} if retry else {}
        if status in _CALLER_CAN_CORRECT:
            answer = _object(await self._read(target, response, _MAX_ERROR_BYTES))
            return ModelRefusedError(status, target, answer)
        if status == 429:
            return GatewayError(
                429,
                "router.model_busy",
                f"The model “{target.name}” takes no more requests now.",
                "Wait a moment, then try again.",
                kind="rate_limit_error",
                headers=headers,
            )
        if status in (401, 403):
            # Not the caller's key. Passing the status on would send them the wrong way.
            return model_error(
                "router.model_key_refused",
                f"The service behind “{target.name}” did not accept our key.",
                "Enter the key of this service again on the router screen.",
            )
        if status == 404:
            return model_error(
                "router.model_not_found",
                f"The service behind “{target.name}” does not know this model.",
                "Check the model name and the address on the router screen.",
            )
        error = model_error(
            "router.model_failed",
            f"The model “{target.name}” answered with the error {status}.",
            "Try again. If it happens again, look at the model server.",
            status=status if status in (503, 504) else 502,
        )
        error.headers = headers
        return error


class ModelRefusedError(GatewayError):
    """The model did not accept the request. Its own words help the caller most."""

    def __init__(self, status: int, target: Target, answer: dict[str, Any] | None) -> None:
        super().__init__(
            status,
            "router.model_refused_request",
            f"The model “{target.name}” did not accept this request.",
            "Check the fields of the request.",
        )
        self._answer = answer if answer is not None and answer.get("error") else None

    def body(self) -> dict[str, Any]:
        return self._answer if self._answer is not None else super().body()


def _broke_off(target: Target) -> GatewayError:
    return model_error(
        "router.model_broke_off",
        f"The model “{target.name}” stopped before its answer was complete.",
        "Send the request again. If it happens again, look at the model server.",
    )


def _parse(body: bytes) -> dict[str, Any]:
    def refuse(name: str) -> None:
        raise ValueError(name)

    try:
        payload = json.loads(body, parse_constant=refuse)
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        raise GatewayError(
            400,
            "router.request_not_readable",
            "The request is not a JSON object.",
            "Send the fields as one JSON object, as the OpenAI API describes.",
        )
    if not isinstance(payload.get("model"), str) or not payload["model"]:
        raise GatewayError(
            400,
            "router.model_missing",
            "The request does not name a model.",
            "Use the model name “auto”.",
            param="model",
        )
    return payload


def _object(data: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _user(headers: dict[str, str], payload: dict[str, Any]) -> str | None:
    """Who uses the agent, if it says so. The log only gets a digest of it."""
    for value in (
        headers.get("x-nx-user"),
        payload.get("safety_identifier"),
        payload.get("user"),
    ):
        if isinstance(value, str) and value:
            return value
    return None
