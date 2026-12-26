"""Encrypts a file in parts, so that a program can read any place in it without the rest.

    header:  mark (8) | bytes in a part (4) | random salt (32)
    parts:   each part encrypted with AES-256-GCM, followed by its 16 check bytes

Each file has a key of its own, made from the key of the workspace and the salt. The number
of a part is its nonce, and the last part is marked as the last. So a changed byte, a part
that was moved, and a file that was cut off are all found. The name of the file goes into
the last part, so a file in the place of another one is found when it is opened.

The way of counting is that of STREAM (Hoang, Reyhanitabar, Rogaway, Vizár: "Online
Authenticated-Encryption and its Nonce-Reuse Misuse-Resistance", 2015).
"""

from __future__ import annotations

import io
import os
import struct
from collections.abc import Buffer, Callable
from typing import BinaryIO, Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from nx_engine.contracts.security import FileDamagedError

MARK: Final = b"NXFILE1\n"
PART: Final = 256 * 1024
_LARGEST_PART: Final = 16 * 1024 * 1024
_CHECK: Final = 16
_HEADER: Final = struct.Struct(">8sI32s")


type Still = Callable[[], object]
"""Raises when the key may not be used any more. A file that is open then ends at its next part."""


class EncryptedWriter:
    """Give it the content in pieces of any size, then call `finish` once."""

    def __init__(
        self, target: BinaryIO, *, key: bytes, part: int = PART, still: Still | None = None
    ) -> None:
        salt = os.urandom(32)
        self._still = still
        self._target = target
        self._header = _HEADER.pack(MARK, part, salt)
        self._cipher = _cipher(key, salt)
        self._part = part
        self._waiting = bytearray()
        self._number = 0
        self._finished = False
        target.write(self._header)

    def write(self, data: Buffer) -> int:
        if self._finished:
            raise ValueError("this file is finished")
        piece = memoryview(data).cast("B")
        self._waiting += piece
        # One part always waits, because only `finish` knows which one is the last.
        while len(self._waiting) > self._part:
            self._save(bytes(self._waiting[: self._part]), self._header, last=False)
            del self._waiting[: self._part]
        return len(piece)

    def finish(self, name: str) -> None:
        """Write the last part. `name` is what `EncryptedReader` has to be given later."""
        if self._finished:
            raise ValueError("this file is finished")
        self._save(bytes(self._waiting), self._header + name.encode(), last=True)
        self._waiting.clear()
        self._finished = True

    def _save(self, content: bytes, bound_to: bytes, *, last: bool) -> None:
        if self._still:
            self._still()
        self._target.write(self._cipher.encrypt(_nonce(self._number, last=last), content, bound_to))
        self._number += 1


class EncryptedReader(io.RawIOBase):
    """Reads a file that `EncryptedWriter` wrote. Use `open_file`, which adds a buffer.

    One reader belongs to one thread, like any open file.
    """

    def __init__(
        self, source: BinaryIO, *, key: bytes, name: str, still: Still | None = None
    ) -> None:
        super().__init__()
        self._source = source
        self._still = still
        source.seek(0)
        header = source.read(_HEADER.size)
        if len(header) != _HEADER.size:
            raise _damaged()
        mark, part, salt = _HEADER.unpack(header)
        if mark != MARK or not 0 < part <= _LARGEST_PART:
            raise _damaged()
        self._part: int = part
        self._header = header
        self._name = name.encode()
        self._cipher = _cipher(key, salt)
        body = source.seek(0, os.SEEK_END) - _HEADER.size
        whole = self._part + _CHECK
        self._last = max(0, (body - 1) // whole)
        rest = body - self._last * whole
        # Only an empty file has an empty last part.
        if rest < _CHECK or (rest == _CHECK and self._last > 0):
            raise _damaged()
        self._size: int = self._last * self._part + rest - _CHECK
        self._at: int = 0
        self._loaded = -1
        self._content = b""
        self._load(self._last)  # finds a file that was cut off, or belongs elsewhere

    def readinto(self, buffer: Buffer) -> int:
        target = memoryview(buffer).cast("B")
        done = 0
        while done < len(target) and self._at < self._size:
            number, start = divmod(self._at, self._part)
            self._load(number)
            piece = self._content[start : start + len(target) - done]
            target[done : done + len(piece)] = piece
            done += len(piece)
            self._at += len(piece)
        return done

    def _load(self, number: int) -> None:
        if self._still:
            self._still()
        if number == self._loaded:
            return
        last = number == self._last
        self._source.seek(_HEADER.size + number * (self._part + _CHECK))
        sealed = self._source.read(self._part + _CHECK)
        bound_to = self._header + self._name if last else self._header
        try:
            self._content = self._cipher.decrypt(_nonce(number, last=last), sealed, bound_to)
        except (InvalidTag, ValueError):
            raise _damaged() from None
        self._loaded = number

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        start = {os.SEEK_SET: 0, os.SEEK_CUR: self._at, os.SEEK_END: self._size}[whence]
        if start + offset < 0:
            raise ValueError("a file has no place before its start")
        self._at = start + offset
        return self._at

    def close(self) -> None:
        if not self.closed:
            self._source.close()
            self._content = b""
        super().close()


def open_file(source: BinaryIO, *, key: bytes, name: str, still: Still | None = None) -> BinaryIO:
    """Closing it closes `source` too, and so does an error here: Windows neither replaces nor deletes a file that
    is still open."""
    try:
        return io.BufferedReader(EncryptedReader(source, key=key, name=name, still=still))
    except BaseException:
        source.close()
        raise


def is_encrypted(start: bytes) -> bool:
    return start.startswith(MARK)


def _cipher(key: bytes, salt: bytes) -> AESGCM:
    return AESGCM(HKDF(algorithm=SHA256(), length=32, salt=salt, info=b"nx file 1").derive(key))


def _nonce(number: int, *, last: bool) -> bytes:
    return struct.pack(">QI", number, last)


def _damaged() -> FileDamagedError:
    return FileDamagedError("A stored file was changed, cut off or mixed up with another one.")
