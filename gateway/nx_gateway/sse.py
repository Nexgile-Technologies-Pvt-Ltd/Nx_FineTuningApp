"""Reading a streamed answer without changing it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

DONE = b"data: [DONE]\n\n"


class TooLongError(ValueError):
    """One event is larger than the limit."""


class EventSplitter:
    """Cuts a stream of bytes into whole events. An event keeps its exact bytes."""

    def __init__(self, max_bytes: int) -> None:
        self._buffer = bytearray()
        self._max_bytes = max_bytes

    def feed(self, data: bytes) -> Iterator[bytes]:
        start = max(0, len(self._buffer) - 3)
        self._buffer += data
        while True:
            end = self._end(start)
            if end is None:
                break
            yield bytes(self._buffer[:end])
            del self._buffer[:end]
            start = 0
        if len(self._buffer) > self._max_bytes:
            raise TooLongError

    def rest(self) -> bytes:
        """What is left when the stream ends. More than white space means it was cut."""
        return bytes(self._buffer)

    def _end(self, start: int) -> int | None:
        found = [
            at + len(mark)
            for mark in (b"\n\n", b"\r\n\r\n", b"\r\r")
            if (at := self._buffer.find(mark, start)) >= 0
        ]
        return min(found, default=None)


def event_data(event: bytes) -> bytes | None:
    """The data of one event, or None for a comment that only keeps the line open."""
    lines = [
        line[5:].removeprefix(b" ") for line in event.splitlines() if line.startswith(b"data:")
    ]
    return b"\n".join(lines) if lines else None


def error_event(body: dict[str, Any]) -> bytes:
    """The OpenAI client raises an error when it meets this event."""
    return b"data: " + json.dumps(body, ensure_ascii=False).encode() + b"\n\n"
