"""Every use of a tool goes into the activity log before the tool does anything, and an agent that goes round in
circles is stopped here. So the limit also holds after the agent has started its tools again."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Final

from nx_engine.contracts.security import AuditCategory, AuditResult, Security
from nx_engine.core import registry
from nx_engine.core.errors import ConflictError

from .errands import the_agent

WITHIN: Final = 600.0
"""(proposed) Seconds that the limits look back."""
SAME: Final = 20
"""(proposed) So often in that time the same tool with the same values. Waiting for a run takes 14."""
ALL: Final = 300
"""(proposed) So many uses of any tool in that time."""


class TooManyCallsError(ConflictError):
    """Not the status 429: a program waits by itself then, and the agent would never hear of it."""

    code = "api.agent_repeats_itself"
    title = "Too many calls"

    def __init__(self, reason: str, wait_seconds: float) -> None:
        minutes = max(1, round(wait_seconds / 60))
        super().__init__(
            reason,
            next_step="Stop here, and tell the person how far you are. "
            f"In {minutes} minutes you can use this again.",
        )


class ToolCalls:
    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._seen: dict[str, deque[tuple[float, str]]] = {}
        self._told: dict[str, float] = {}
        self._lock = threading.Lock()

    def note(self, tool: str, values: str) -> None:
        """Log this use of a tool. Raises `TooManyCallsError` when it is one too many. `values` is a digest."""
        agent = the_agent()
        audit = registry.get(Security).audit
        try:
            self._count(agent.id, tool + values)
        except TooManyCallsError:
            if self._is_news(agent.id):
                audit.record(
                    "api.agent_stopped",
                    "agent",
                    agent.id,
                    {"tool": tool},
                    category=AuditCategory.SECURITY,
                    result=AuditResult.REFUSED,
                )
            raise
        audit.record("api.agent_called", "agent", agent.id, {"tool": tool})

    def _count(self, agent_id: str, call: str) -> None:
        with self._lock:
            now = self._now()
            seen = self._seen.setdefault(agent_id, deque())
            while seen and now - seen[0][0] >= WITHIN:
                seen.popleft()
            same = [at for at, earlier in seen if earlier == call]
            if len(same) >= SAME:
                raise TooManyCallsError(
                    f"This tool was used {SAME} times with the same values in {WITHIN / 60:.0f} minutes. "
                    "Asking again does not change the answer.",
                    _wait(same[0], now),
                )
            if len(seen) >= ALL:
                raise TooManyCallsError(
                    f"This agent used its tools {ALL} times in {WITHIN / 60:.0f} minutes.",
                    _wait(seen[0][0], now),
                )
            seen.append((now, call))

    def _is_news(self, agent_id: str) -> bool:
        with self._lock:
            now = self._now()
            if now - self._told.get(agent_id, -WITHIN) < WITHIN:
                return False
            self._told[agent_id] = now
            return True


def _wait(oldest: float, now: float) -> float:
    return WITHIN - (now - oldest)
