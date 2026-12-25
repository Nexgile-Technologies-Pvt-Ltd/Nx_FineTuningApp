"""The words that the services and the client share, whatever a service calls them itself."""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, AsyncIterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import httpx

from nx_engine.contracts.llm import Message


class Finish(StrEnum):
    """Why an answer ended."""

    DONE = "done"
    LENGTH = "length"
    REFUSED = "refused"
    NOT_IN_SCHEMA = "not_in_schema"
    """The service itself says that the answer never fitted the schema."""
    BROKEN = "broken"
    """The service stopped for a reason of its own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Ask:
    """One question to one service, after every check."""

    model_name: str
    """What this service calls the model."""

    messages: tuple[Message, ...]
    max_output_tokens: int
    max_reasoning_tokens: int = 0
    temperature: float = 0.0
    top_p: float | None = None
    seed: int | None = None
    stop: tuple[str, ...] = ()
    schema: Mapping[str, Any] | None = None

    @property
    def system(self) -> str:
        return "\n\n".join(m.content for m in self.messages if m.role == "system")

    @property
    def turns(self) -> tuple[Message, ...]:
        return tuple(m for m in self.messages if m.role != "system")

    @property
    def most_tokens(self) -> int:
        return self.max_output_tokens + self.max_reasoning_tokens


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpCall:
    path: str
    body: Mapping[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)
    not_used: tuple[str, ...] = ()
    """Settings of the request that this service does not take."""


@dataclass(slots=True, kw_only=True)
class Answer:
    """What has arrived so far. It grows while the answer comes in."""

    text: str = ""
    reasoning: str = ""
    finish: Finish | None = None
    finish_name: str = ""
    """The service's own word for it."""

    model_version: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    """With the reasoning steps. None while the service has not said it."""

    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    accepted: bool = False
    """The service took the request, or may have taken it, so it may charge for it."""


_OPENS, _CLOSES = "<think>", "</think>"


def take_out_reasoning(answer: Answer) -> None:
    """Move reasoning steps that stand in the text to their own place.

    A server without a parser for its model sends them as text, between two marks. Some templates
    write the first mark into the question, so that only the second one arrives. A text that only
    mentions the marks further down stays as it is.
    """
    text = answer.text.lstrip()
    if text.startswith(_OPENS):
        steps, _, rest = text.removeprefix(_OPENS).partition(_CLOSES)
    else:
        steps, mark, rest = text.partition(_CLOSES)
        if not mark or _OPENS in steps:
            return
    answer.reasoning = "\n\n".join(part for part in (answer.reasoning, steps.strip()) if part)
    answer.text = rest.lstrip()


class Trouble(Exception):
    """A service did not do its work. The message never holds text from the service."""

    def __init__(
        self,
        code: str,
        *,
        http_status: int | None = None,
        service_code: str = "",
        setting: str = "",
        may_retry: bool = False,
        is_busy: bool = False,
        wait_seconds: float | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.http_status = http_status
        self.service_code = service_code
        """The service's own short code, such as "rate_limit_error"."""

        self.setting = setting
        """The setting that the service complains about, if it names one."""

        self.may_retry = may_retry
        self.is_busy = is_busy
        self.wait_seconds = wait_seconds


class Service(Protocol):
    """How to talk to one kind of service. An implementation holds no state."""

    def headers(self, key: str) -> Mapping[str, str]:
        """The headers that every request needs, with the key."""
        ...

    def ask(self, ask: Ask, without: frozenset[str]) -> HttpCall:
        """The request for an answer in pieces, without the settings that it turned down before."""
        ...

    def enforces(self, schema: Mapping[str, Any], without: frozenset[str]) -> bool:
        """Whether the service gets the schema. When not, the question has to hold it."""
        ...

    def read(self, piece: Mapping[str, Any], answer: Answer) -> str:
        """Add one piece to the answer, and return the new text. Raises `Trouble`."""
        ...

    def trouble(self, status: int, headers: httpx.Headers, body: Any) -> Trouble:
        """What an answer with an HTTP error means."""
        ...

    def count(self, ask: Ask) -> HttpCall | None:
        """The request that counts the tokens exactly, if this service has one."""
        ...

    def read_count(self, body: Any) -> int: ...

    @property
    def models_path(self) -> str:
        """Where the service lists its models. Reading it costs nothing."""
        ...

    def read_models(self, body: Any) -> list[str]: ...


async def read_pieces(chunks: AsyncIterable[bytes]) -> AsyncIterator[Mapping[str, Any]]:
    """Read server-sent events, and return the JSON object of each one.

    Lines end only at a line feed here. JSON may hold other characters that Python counts as
    the end of a line, such as U+2028, and they must not break an answer apart.
    """
    waiting = b""
    data: list[bytes] = []
    async for chunk in chunks:
        waiting += chunk
        *lines, waiting = waiting.split(b"\n")
        for line in lines:
            line = line.removesuffix(b"\r")
            if line.startswith(b"data:"):
                data.append(line[5:].removeprefix(b" "))
            elif not line and data:
                if piece := _piece(data):
                    yield piece
                data = []
    if waiting.startswith(b"data:"):
        data.append(waiting[5:].strip())
    if data and (piece := _piece(data)):
        yield piece


def _piece(data: list[bytes]) -> Mapping[str, Any] | None:
    text = b"\n".join(data)
    if text.strip() in (b"", b"[DONE]"):
        return None
    try:
        piece = json.loads(text)
    except ValueError:
        raise Trouble("answer_not_readable", may_retry=True) from None
    if not isinstance(piece, dict):
        raise Trouble("answer_not_readable", may_retry=True)
    return piece
