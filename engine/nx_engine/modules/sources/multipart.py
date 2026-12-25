"""Reads the files of a `multipart/form-data` body one after the other (RFC 7578).

The body can be larger than the memory, so nothing is collected: each file is a
stream that ends where the next part starts. The desktop app sends uploads this
way. Browsers do too.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import unquote

from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connectors.base import ReadStream

_BLOCK = 256 * 1024
_MAX_HEAD = 16 * 1024


class BadUploadError(SourcesError):
    code = "sources.upload_not_readable"
    status = 400

    def __init__(self, detail: str = "The upload arrived incomplete.") -> None:
        super().__init__(detail, "Send the files again.")


@dataclass(frozen=True, slots=True)
class FilePart:
    name: str
    """The name of the file, as the sender wrote it."""
    stream: ReadStream


def read_files(content_type: str, body: ReadStream) -> Iterator[FilePart]:
    """Read each file before you ask for the next one. Fields that are not files are passed over."""
    marker = _boundary(content_type)
    buffer = _Buffer(body)
    # The first marker has no line break before it, so one is put there.
    buffer.data = b"\r\n"
    _Part(buffer, marker).skip()
    while True:
        line_end = buffer.take(2)
        if line_end == b"--":
            return
        if line_end != b"\r\n":
            raise BadUploadError
        name = _file_name(_head(buffer))
        part = _Part(buffer, marker)
        if name is not None:
            yield FilePart(name, part)
        part.skip()


class _Buffer:
    def __init__(self, body: ReadStream) -> None:
        self._body = body
        self.data = b""

    def fill(self) -> bool:
        more = self._body.read(_BLOCK)
        self.data += more
        return bool(more)

    def take(self, size: int) -> bytes:
        while len(self.data) < size:
            if not self.fill():
                raise BadUploadError
        found, self.data = self.data[:size], self.data[size:]
        return found


class _Part:
    """The bytes up to the next marker. The marker itself is taken from the buffer."""

    def __init__(self, buffer: _Buffer, marker: bytes) -> None:
        self._buffer = buffer
        self._marker = marker
        self._ended = False

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            return b"".join(iter(lambda: self.read(_BLOCK), b""))
        while not self._ended and size > 0:
            at = self._buffer.data.find(self._marker)
            if at == 0:
                self._buffer.take(len(self._marker))
                self._ended = True
                break
            # The end of the buffer can be the first half of a marker, so it stays.
            safe = at if at > 0 else len(self._buffer.data) - len(self._marker) + 1
            if safe > 0:
                return self._buffer.take(min(size, safe))
            if not self._buffer.fill():
                raise BadUploadError
        return b""

    def skip(self) -> None:
        while self.read(_BLOCK):
            pass


def _boundary(content_type: str) -> bytes:
    found = re.fullmatch(
        r"multipart/form-data\s*;.*?boundary=(?:\"([^\"]{1,70})\"|([^\s;\"]{1,70})).*",
        content_type.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if found is None:
        raise BadUploadError("The upload is not in the form that the app expects.")
    return b"\r\n--" + (found[1] or found[2]).encode("latin-1", "replace")


def _head(buffer: _Buffer) -> str:
    # A part without headers starts with the empty line at once.
    while True:
        if buffer.data.startswith(b"\r\n"):
            buffer.take(2)
            return ""
        at = buffer.data.find(b"\r\n\r\n")
        if at >= 0:
            return buffer.take(at + 4)[:-4].decode("utf-8", "replace")
        if len(buffer.data) > _MAX_HEAD or not buffer.fill():
            raise BadUploadError


def _file_name(head: str) -> str | None:
    for line in head.split("\r\n"):
        field, _, value = line.partition(":")
        if field.strip().lower() != "content-disposition":
            continue
        encoded = re.search(r";\s*filename\*=utf-8''([^\s;]+)", value, re.IGNORECASE)
        if encoded:
            return unquote(encoded[1])
        plain = re.search(r';\s*filename="([^"]*)"', value, re.IGNORECASE)
        if plain:
            # Browsers write a quote and a line break in a name as %22, %0D and %0A.
            return re.sub("%(22|0D|0A)", lambda found: chr(int(found[1], 16)), plain[1])
    return None
