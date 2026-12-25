"""Reads a `multipart/form-data` body part by part, and writes nothing to a disk.

The usual way keeps a large file in the folder for temporary files, where nobody encrypts it.
"""

from __future__ import annotations

import io
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, BinaryIO, Final

from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header

from nx_engine.core.errors import AppError

BUFFER: Final = 256 * 1024


class FormBrokenError(AppError):
    code = "api.upload_incomplete"
    status = 400

    def __init__(self) -> None:
        super().__init__("The file did not arrive as a whole.", next_step="Send it again.")


@dataclass(frozen=True, slots=True)
class Part:
    name: str
    file_name: str | None
    content: BinaryIO
    """Read it before you ask for the next part."""


def parts(content_type: str, block: Callable[[], bytes | None]) -> Iterator[Part]:
    """`block` gives the next piece of the body, and None at its end."""
    kind, options = parse_options_header(content_type)
    if kind != b"multipart/form-data" or not options.get(b"boundary"):
        raise FormBrokenError
    events = _Events(options[b"boundary"], block)
    while (event := events.next()) != _END:
        if event != _BEGIN:
            continue
        name, file_name = _names(events)
        stream = _Content(events)
        yield Part(name, file_name, io.BufferedReader(stream, BUFFER))
        while stream.readinto(bytearray(BUFFER)):
            pass


_BEGIN, _HEADERS, _PART_END, _END = "begin", "headers", "part_end", "end"


class _Events:
    def __init__(self, boundary: bytes, block: Callable[[], bytes | None]) -> None:
        self._waiting: deque[Any] = deque()
        self._block = block
        add = self._waiting.append
        self._parser = MultipartParser(
            boundary,
            {
                "on_part_begin": lambda: add(_BEGIN),
                "on_header_field": lambda data, start, end: add(("field", data[start:end])),
                "on_header_value": lambda data, start, end: add(("value", data[start:end])),
                "on_header_end": lambda: add(("line", b"")),
                "on_headers_finished": lambda: add(_HEADERS),
                "on_part_data": lambda data, start, end: add(("data", data[start:end])),
                "on_part_end": lambda: add(_PART_END),
                "on_end": lambda: add(_END),
            },
        )

    def next(self) -> Any:
        """The next thing in the body. Raises `FormBrokenError` when it ends too early."""
        while not self._waiting:
            block = self._block()
            if block is None:
                raise FormBrokenError
            try:
                self._parser.write(block)
            except FormParserError:
                raise FormBrokenError from None
        return self._waiting.popleft()


def _names(events: _Events) -> tuple[str, str | None]:
    field, value = b"", b""
    found: tuple[str, str | None] = ("", None)
    while (event := events.next()) != _HEADERS:
        what, data = event
        if what == "field":
            field += data
        elif what == "value":
            value += data
        else:
            if field.lower() == b"content-disposition":
                _, options = parse_options_header(value)
                name = options.get(b"filename")
                found = (
                    options.get(b"name", b"").decode("utf-8", "replace"),
                    None if name is None else name.decode("utf-8", "replace"),
                )
            field, value = b"", b""
    return found


class _Content(io.RawIOBase):
    def __init__(self, events: _Events) -> None:
        self._events = events
        self._left = b""
        self._ended = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while not self._left and not self._ended:
            event = self._events.next()
            if event == _PART_END:
                self._ended = True
            else:
                self._left = event[1]
        size = min(len(self._left), len(buffer))
        buffer[:size], self._left = self._left[:size], self._left[size:]
        return size
