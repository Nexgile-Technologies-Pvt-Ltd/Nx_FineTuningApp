"""Copies of the requests of agents that are captured, for the module ``traces`` (TRC-1).

A copy lives in memory only: never on the disk, never in the log and never in an error,
because personal data is still in it. The engine fetches it, removes that data and stores the
rest. When the engine stays away, the oldest copies go, and only their number is kept. So a
request never waits for its copy, and an answer never fails because of it.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from nx_gateway.ids import new_id
from nx_gateway.log import Entry, Result
from nx_gateway.settings import Agent
from nx_gateway.signals import Answer

#: What a person who uses the agent said about storing this request: yes, no or withdrawn.
CONSENT_HEADER = "x-nx-consent"
#: Delete it after so many days. The shorter time counts.
KEEP_HEADER = "x-nx-keep-days"

MAX_WAITING_BYTES = 64_000_000
MAX_COPY_BYTES = 4_000_000

_SIGNS = ("yes", "no", "withdrawn")
_WHOLE = (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)


@dataclass(slots=True)
class Copy:
    """What is kept of a request while it is open."""

    payload: Mapping[str, Any]
    size: int
    consent: str | None
    keep_days: int | None
    answer: Answer = field(default_factory=Answer)


class Copies:
    def __init__(
        self, max_waiting: int = MAX_WAITING_BYTES, max_copy: int = MAX_COPY_BYTES
    ) -> None:
        self.instance = new_id()
        self._max_waiting, self._max_copy = max_waiting, max_copy
        self._waiting: deque[tuple[int, str, str, bytes]] = deque()
        self._size = self._last = 0
        self._not_given: Counter[tuple[str, str, str, str]] = Counter()
        self._told: Counter[tuple[str, str, str, str]] = Counter()
        self._new = asyncio.Event()

    # From the requests

    def begin(
        self, agent: Agent, headers: Mapping[str, str], payload: Mapping[str, Any], size: int
    ) -> Copy | None:
        """None when this agent is not captured. A person can take a yes back all the same."""
        sign = headers.get(CONSENT_HEADER, "").strip().lower()
        if agent.capture is None and sign != "withdrawn":
            return None
        days = headers.get(KEEP_HEADER, "").strip()
        return Copy(
            payload,
            size,
            # A word that nobody knows is no yes.
            consent=sign if sign in _SIGNS else "no" if sign else None,
            keep_days=int(days) if days.isdecimal() and len(days) < 6 else None,
        )

    def add(self, copy: Copy, agent: Agent, entry: Entry, model: str | None = None) -> None:
        """``model`` is the name of the model that answered."""
        agent_id, project_id = agent.id, entry.project_id or agent.project_id
        if entry.is_test:
            return
        if copy.consent == "withdrawn":
            values = {
                "withdrawn": True,
                "agent_id": agent_id,
                "project_id": project_id,
                "user_digest": entry.user_digest,
                "conversation_digest": entry.conversation_digest,
            }
            self._put(agent_id, project_id, _encode(values))
        if agent.capture is None:
            return
        if copy.consent not in ("yes", None) or (
            copy.consent is None and agent.capture == "with_yes"
        ):
            self._leave_out(agent_id, project_id, "no_consent")
            return
        if copy.size > self._max_copy:
            self._leave_out(agent_id, project_id, "too_large")
            return
        values = {
            "id": entry.id,
            "agent_id": agent_id,
            "project_id": project_id,
            "at": entry.at.isoformat(),
            "request": copy.payload,
            "answer": copy.answer.message(),
            "is_whole": entry.result in _WHOLE,
            "finish_reason": copy.answer.finish_reason,
            "error_code": entry.error_code,
            "model": model,
            "task": entry.task,
            "line_id": entry.line_id,
            "version_id": entry.version_id,
            "policy_version_id": entry.policy_version_id,
            "conversation_digest": entry.conversation_digest,
            "user_digest": entry.user_digest,
            "consent": copy.consent,
            "keep_days": copy.keep_days,
            "input_tokens": entry.input_tokens,
            "output_tokens": entry.output_tokens,
            "total_ms": entry.total_ms,
        }
        self._put(agent_id, project_id, _encode(values))

    def _put(self, agent_id: str, project_id: str, content: bytes) -> None:
        self._last += 1
        self._waiting.append((self._last, agent_id, project_id, content))
        self._size += len(content)
        while self._size > self._max_waiting and len(self._waiting) > 1:
            _, agent, project, oldest = self._waiting.popleft()
            self._size -= len(oldest)
            self._leave_out(agent, project, "no_room")
        self._new.set()

    def _leave_out(self, agent_id: str, project_id: str, reason: str) -> None:
        day = datetime.now(UTC).date().isoformat()
        self._not_given[agent_id, project_id, reason, day] += 1
        self._new.set()

    # To the engine

    async def read(
        self, *, instance: str | None, after: int, limit: int, wait_seconds: float
    ) -> bytes:
        """Forget what the reader has stored, and give what follows."""
        if instance == self.instance:
            while self._waiting and self._waiting[0][0] <= after:
                self._size -= len(self._waiting.popleft()[3])
            self._not_given -= self._told
        self._told = Counter()
        if not self._waiting and not self._not_given and wait_seconds > 0:
            self._new.clear()
            try:
                async with asyncio.timeout(wait_seconds):
                    await self._new.wait()
            except TimeoutError:
                pass
        chosen = [self._waiting[at] for at in range(min(limit, len(self._waiting)))]
        self._told = Counter(self._not_given)
        rest = {
            "instance": self.instance,
            "last": chosen[-1][0] if chosen else after if instance == self.instance else 0,
            "waiting": len(self._waiting) - len(chosen),
            "not_given": [
                {"agent_id": agent, "project_id": project, "reason": reason, "day": day, "count": n}
                for (agent, project, reason, day), n in self._told.items()
            ],
        }
        copies = b",".join(content for *_, content in chosen)
        return b'{"copies":[%s],%s' % (copies, _encode(rest)[1:])


def _encode(values: Mapping[str, Any]) -> bytes:
    return json.dumps(values, separators=(",", ":")).encode("ascii")
