from __future__ import annotations

import hashlib
import hmac
import os
import time


def new_id() -> str:
    """A time-ordered UUID (version 7, RFC 9562) as text."""
    value = (time.time_ns() // 1_000_000 << 80) | int.from_bytes(os.urandom(10))
    value = value & ~(0xF << 76) | (0x7 << 76)
    value = value & ~(0x3 << 62) | (0x2 << 62)
    text = f"{value:032x}"
    return "-".join((text[:8], text[8:12], text[12:16], text[16:20], text[20:]))


class Digests:
    """Turns an ID of a person or a conversation into a digest for the log.

    An e-mail address is easy to guess, so a plain hash would not hide it. This one needs
    the control token, which is only in the store for secrets of this computer.
    """

    def __init__(self, token: str) -> None:
        self._key = hmac.digest(token.encode(), b"nx digests of the log", hashlib.sha256)

    def user(self, value: str) -> str:
        return self._of("user", value)

    def conversation(self, value: str) -> str:
        return self._of("conversation", value)

    def passage(self, value: str) -> str:
        return self._of("passage", value)

    def _of(self, kind: str, value: str) -> str:
        return hmac.new(self._key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:32]
