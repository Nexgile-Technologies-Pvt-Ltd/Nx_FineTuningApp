"""What the ``registry`` module needs from the rest of the app.

The service takes these in its constructor, so that a test can put in a stand-in and the
start of the app puts in the real parts.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from enum import StrEnum
from typing import BinaryIO, Protocol
from uuid import UUID

from sqlalchemy.orm import Session

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""Opens a transaction. It is saved at the end, and rolled back after an error."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]


class FileState(StrEnum):
    OK = "ok"
    MISSING = "missing"
    CHANGED = "changed"


class FileStore(Protocol):
    """The part of ``core.artifacts`` that the registry uses."""

    def exists(self, digest: str) -> bool:
        """A quick look. It does not read the content."""
        ...

    def check(self, digest: str) -> FileState:
        """Reads the whole file and compares its digest."""
        ...

    def open(self, digest: str) -> BinaryIO: ...

    def put(self, stream: BinaryIO, kind: str) -> str:
        """Stores a file and returns its digest."""
        ...


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    """A UUID of version 7 (RFC 9562): its order is the order in time."""
    value = int.from_bytes(os.urandom(10), "big")
    value |= (time.time_ns() // 1_000_000 & (1 << 48) - 1) << 80
    value = value & ~(0xF << 76) | 7 << 76
    value = value & ~(0b11 << 62) | 0b10 << 62
    return str(UUID(int=value))
