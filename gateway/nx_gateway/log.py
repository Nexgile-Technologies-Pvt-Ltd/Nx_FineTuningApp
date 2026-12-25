"""One entry for each request, kept until the engine has stored it.

An entry holds IDs, counts and times. It never holds text of a request or an answer.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, fields
from datetime import datetime
from enum import StrEnum
from typing import Any

from nx_gateway.ids import new_id

#: Entries that wait in memory while the engine does not fetch them (proposed).
MAX_WAITING = 100_000


class Result(StrEnum):
    ANSWERED = "answered"
    REFUSED = "refused"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


@dataclass(slots=True, kw_only=True)
class Entry:
    id: str
    at: datetime
    operation: str
    project_id: str | None = None
    agent_id: str | None = None
    key_id: str | None = None
    target_id: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    endpoint_id: str | None = None
    kind: str | None = None
    settings_revision: int = 0
    policy_version_id: str | None = None
    policy_number: int | None = None
    task: str | None = None
    decision: dict[str, Any] | None = None
    """Why this model got the request. It holds no text of the request."""
    result: Result = Result.FAILED
    status: int | None = None
    error_code: str | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    first_token_ms: float | None = None
    total_ms: float | None = None
    added_ms: float | None = None
    streamed: bool = False
    is_test: bool = False

    def as_dict(self) -> dict[str, Any]:
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        values["at"] = self.at.isoformat()
        return values


class EntryLog:
    def __init__(self, max_waiting: int = MAX_WAITING) -> None:
        self.instance = new_id()
        """Numbers start again with each start of the gateway, so they belong to this."""
        self.lost = 0
        self._entries: deque[tuple[int, dict[str, Any]]] = deque()
        self._last = 0
        self._max_waiting = max_waiting
        self._new = asyncio.Event()
        self._closed = False

    @property
    def waiting(self) -> int:
        return len(self._entries)

    def add(self, entry: Entry) -> None:
        self._last += 1
        if len(self._entries) >= self._max_waiting:
            self._entries.popleft()
            self.lost += 1
        self._entries.append((self._last, entry.as_dict()))
        self._new.set()

    def close(self) -> None:
        """The gateway stops. A reader that waits gets its answer now."""
        self._closed = True
        self._new.set()

    async def read(self, *, after: int, limit: int, wait_seconds: float) -> dict[str, Any]:
        """Forget what the reader has stored, up to ``after``, and return what follows."""
        while self._entries and self._entries[0][0] <= after:
            self._entries.popleft()
        if not self._entries and wait_seconds > 0 and not self._closed:
            self._new.clear()
            try:
                async with asyncio.timeout(wait_seconds):
                    await self._new.wait()
            except TimeoutError:
                pass
        chosen = [self._entries[i] for i in range(min(limit, len(self._entries)))]
        return {
            "instance": self.instance,
            "entries": [{"number": number, **entry} for number, entry in chosen],
            "last": chosen[-1][0] if chosen else after,
            "waiting": self.waiting - len(chosen),
            "lost": self.lost,
        }
