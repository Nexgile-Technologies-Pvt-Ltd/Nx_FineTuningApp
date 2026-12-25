"""One entry for each request, kept until the engine has stored it.

An entry holds IDs, counts and times. It never holds text of a request or an answer.

The entries wait in memory, and half a second later also on the disk. So an answer never
waits for the disk, and a crash costs the entries of the last moment only. When the disk
takes nothing, requests go on and the entries stay in memory, up to a limit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from nx_gateway.ids import new_id
from nx_gateway.journal import CLOSED_LINE, Before, Journal, entry_line, open_line

logger = logging.getLogger(__name__)

#: Entries that wait while the engine does not fetch them (proposed). About 150 MB.
MAX_WAITING = 100_000
#: Entries are written in groups. The issue allows to lose one second at most.
GROUP_SECONDS = 0.5
RETRY_SECONDS = 5.0
#: How often a quiet gateway shows in its journal that it is still there.
LIFE_SECONDS = 60.0


_TRACEPARENT = re.compile(r"(?!ff)[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}(?:-.*)?")


class Result(StrEnum):
    ANSWERED = "answered"
    ANSWERED_BY_FALLBACK = "answered_by_fallback"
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
    details: dict[str, Any] = field(default_factory=dict)
    """What the decision looked at: values that the policy knows, and sizes."""
    user_digest: str | None = None
    conversation_digest: str | None = None
    rollout_id: str | None = None
    """The move that counted for this request, see ``settings.Move``."""
    rollout_step: int | None = None
    rollout_new: bool | None = None
    """The request belongs to the share of the new model, whichever model answered."""
    trace_id: str = ""
    """Of the caller, or the ID of this request. See https://www.w3.org/TR/trace-context/."""
    parent_span_id: str | None = None
    span_id: str = field(default_factory=lambda: secrets.token_hex(8))
    asked: list[dict[str, Any]] = field(default_factory=list)
    """Each question to a model with its times, for the traces of the customer."""
    failed_models: list[dict[str, Any]] = field(default_factory=list)
    """Each model that was asked before this one and gave no answer."""
    result: Result = Result.FAILED
    status: int | None = None
    error_code: str | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    usage_estimated: bool = False
    """The model did not say how many tokens it used, so the gateway estimated them."""
    first_token_ms: float | None = None
    total_ms: float | None = None
    added_ms: float | None = None
    streamed: bool = False
    is_test: bool = False

    def follow(self, traceparent: str | None) -> None:
        """Belong to the trace of the caller, or start one with the ID of the request."""
        found = _TRACEPARENT.fullmatch((traceparent or "").strip())
        if found and int(found[1], 16) and int(found[2], 16):
            self.trace_id, self.parent_span_id = found[1], found[2]
        else:
            self.trace_id = self.id.replace("-", "")

    def as_dict(self) -> dict[str, Any]:
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        values["at"] = self.at.isoformat()
        return values


@dataclass(frozen=True, slots=True)
class Batch:
    """Entries of one start of the gateway. ``instance`` names it, because the numbers
    begin again with each start."""

    instance: str
    entries: Sequence[tuple[int, bytes]]
    last: int
    waiting: int
    lost: int

    def encode(self) -> bytes:
        entries = b",".join(b'{"number":%d,%s' % (n, content[1:]) for n, content in self.entries)
        rest = {
            "instance": self.instance,
            "last": self.last,
            "waiting": self.waiting,
            "lost": self.lost,
        }
        return b'{"entries":[%s],%s' % (entries, json.dumps(rest).encode()[1:])


@dataclass(slots=True)
class _Start:
    """One start of the gateway, with the entries that still wait."""

    instance: str
    entries: deque[tuple[int, bytes]] = field(default_factory=deque)


class EntryLog:
    def __init__(self, max_waiting: int = MAX_WAITING) -> None:
        self.instance = new_id()
        self.lost = 0
        self.problem: str | None = None
        """Why the entries are only in memory now."""
        self._now = _Start(self.instance)
        self._starts = deque([self._now])
        self._last = 0
        self._max_waiting = max_waiting
        self._new = asyncio.Event()
        self._stop = asyncio.Event()
        # For the disk
        self._journal: Journal | None = None
        self._writer: asyncio.Task[None] | None = None
        self._unwritten: deque[tuple[int, str, bytes]] = deque()
        self._open: dict[str, Entry] = {}
        self._written_open: set[str] = set()
        self._read_up_to: tuple[str, int] | None = None
        self._work = asyncio.Event()

    @property
    def _closed(self) -> bool:
        return self._stop.is_set()

    @property
    def waiting(self) -> int:
        return sum(len(start.entries) for start in self._starts)

    # From the requests

    def begin(self, entry: Entry) -> None:
        """A model works on this request now. If the gateway crashes, the log still shows
        that the request was there."""
        self._open[entry.id] = entry
        self._work.set()

    def add(self, entry: Entry) -> int:
        """Returns the number of the entry in this start of the gateway."""
        self._open.pop(entry.id, None)
        self._written_open.discard(entry.id)
        self._add(entry.id, _encode(entry.as_dict()))
        return self._last

    def notice(self, values: dict[str, Any]) -> None:
        """Something that the engine has to know and that is no request. It takes the same
        way, so it is not lost when the engine is away."""
        notice_id = new_id()
        self._add(notice_id, _encode({"id": notice_id, "notice": values}))

    def add_shadow(self, shadow_id: str, at: datetime, values: dict[str, Any]) -> int:
        """An answer that nobody got. It is no request, but it can cost money."""
        self._add(shadow_id, _encode({"id": shadow_id, "at": at.isoformat(), "shadow": values}))
        return self._last

    def left_behind(self) -> list[tuple[str, dict[int, bytes]]]:
        """What earlier starts have left, the oldest start first."""
        return [(start.instance, dict(start.entries)) for start in self._starts]

    def _add(self, entry_id: str, content: bytes) -> None:
        self._last += 1
        while self.waiting >= self._max_waiting:
            oldest = next(start for start in self._starts if start.entries)
            oldest.entries.popleft()
            self.lost += 1
        self._now.entries.append((self._last, content))
        if self._journal is not None:
            self._unwritten.append((self._last, entry_id, content))
            while len(self._unwritten) > self._max_waiting:
                self._unwritten.popleft()
        self._new.set()
        self._work.set()

    # To the engine

    async def read(
        self, *, instance: str | None = None, after: int, limit: int, wait_seconds: float
    ) -> Batch:
        """Forget what the reader has stored, and return what follows. ``after`` is a number
        of ``instance``. Numbers of a start that nobody knows here say nothing."""
        if any(start.instance == instance for start in self._starts):
            while self._starts[0].instance != instance:
                self._starts.popleft()
            entries = self._starts[0].entries
            while entries and entries[0][0] <= after:
                entries.popleft()
            self._read_up_to = (self._starts[0].instance, after)
            self._work.set()
        else:
            after = 0
        if not self.waiting and wait_seconds > 0 and not self._closed:
            self._new.clear()
            try:
                async with asyncio.timeout(wait_seconds):
                    await self._new.wait()
            except TimeoutError:
                pass
        start = next((s for s in self._starts if s.entries), self._now)
        chosen = [start.entries[i] for i in range(min(limit, len(start.entries)))]
        if not chosen and start.instance != instance:
            after = 0
        return Batch(
            instance=start.instance,
            entries=chosen,
            last=chosen[-1][0] if chosen else after,
            waiting=self.waiting - len(chosen),
            lost=self.lost,
        )

    # To the disk

    async def open(self, journal: Journal) -> None:
        """Take over what earlier starts have left, and keep a journal from now on."""
        self._journal = journal
        try:
            found = await asyncio.to_thread(journal.read)
        except OSError as error:
            self._cannot_write(error)
            found = []
        for before in found:
            if before.entries:
                kept = deque(sorted(before.entries.items()), self._max_waiting)
                self._starts.insert(len(self._starts) - 1, _Start(before.instance, kept))
        for before in found:
            if not before.closed:
                self._mark_gap(before)
        self._writer = asyncio.create_task(self._keep_writing())

    def _mark_gap(self, before: Before) -> None:
        """An earlier gateway ended without a warning."""
        for entry_id, content in before.open.items():
            entry = json.loads(content)
            self._add(
                entry_id,
                _encode(
                    entry | {"result": Result.INTERRUPTED, "error_code": "router.gateway_stopped"}
                ),
            )
        gap = {
            "from": before.last_sign.isoformat() if before.last_sign else None,
            "to": datetime.now(UTC).isoformat(),
            "reason": "router.gateway_stopped",
        }
        # The same gap can be found by two starts. With one ID it counts once.
        self._add(before.instance, _encode({"id": before.instance, "gap": gap}))

    async def _keep_writing(self) -> None:
        while not self._closed:
            try:
                async with asyncio.timeout(LIFE_SECONDS):
                    await self._work.wait()
            except TimeoutError:
                await self._write(show_life=True)
                continue
            await self._pause(GROUP_SECONDS)
            self._work.clear()
            if not await self._write():
                self._work.set()
                await self._pause(RETRY_SECONDS)

    async def _pause(self, seconds: float) -> None:
        try:
            async with asyncio.timeout(seconds):
                await self._stop.wait()
        except TimeoutError:
            pass

    async def _write(self, *, show_life: bool = False, last_line: bool = False) -> bool:
        journal = self._journal
        assert journal is not None
        if journal.is_full:
            journal.next_file()
            self._written_open.clear()
        read_up_to = self._read_up_to
        stored = read_up_to[1] if read_up_to and read_up_to[0] == self.instance else 0
        done = list(self._unwritten)
        lines = [entry_line(*item) for item in done if item[0] > stored]
        still_open = [i for i in self._open if i not in self._written_open]
        lines += [open_line(i, _encode(self._open[i].as_dict())) for i in still_open]
        if last_line:
            lines.append(CLOSED_LINE)

        def work() -> None:
            if lines:
                journal.write(lines, done[-1][0] if done else 0)
            elif show_life:
                journal.show_life()
            if read_up_to is not None:
                journal.forget(*read_up_to)

        try:
            await asyncio.to_thread(work)
        except OSError as error:
            self._written_open.clear()
            self._cannot_write(error)
            return False
        if done:
            while self._unwritten and self._unwritten[0][0] <= done[-1][0]:
                self._unwritten.popleft()
        self._written_open.update(i for i in still_open if i in self._open)
        self.problem = None
        return True

    def _cannot_write(self, error: OSError) -> None:
        if self.problem is None:
            logger.error("The log cannot be written to the disk: %s", error)
        self.problem = error.strerror or type(error).__name__

    async def close(self) -> None:
        """The gateway stops, and all requests have ended. A reader that waits gets its
        answer now."""
        self._stop.set()
        self._new.set()
        self._work.set()
        if self._writer is not None and self._journal is not None:
            await self._writer
            await self._write(last_line=True)
            await asyncio.to_thread(self._journal.close)


def _encode(values: dict[str, Any]) -> bytes:
    return json.dumps(values, separators=(",", ":")).encode("ascii")
