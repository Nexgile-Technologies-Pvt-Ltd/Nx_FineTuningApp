"""Somebody who tries many keys gets slower and slower answers, and the log shows it.

A key holds 256 bits of chance, so nobody finds one by trying. But a list of old keys may
have been stolen, or an agent may ask again and again with a key that has ended. Both have
to be seen.

A right key passes at once, always. All agents on this computer share one address, so one of
them must not be able to lock out the others.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from nx_gateway.errors import GatewayError

#: All four are proposed, see docs/decisions/E19.8.md.
FREE_TRIES = 10
WINDOW_SECONDS = 60.0
LONGEST_WAIT_SECONDS = 10.0
MOST_WAITING = 100
"""Each answer that waits keeps a connection open. More of them get another error at once."""

#: From here on the wait gets no longer.
_MOST_TRIES = FREE_TRIES + int(LONGEST_WAIT_SECONDS)
#: How many addresses are kept in mind. On this computer there is one.
_MOST_ADDRESSES = 10_000

type Notify = Callable[[dict[str, Any]], None]


@dataclass(slots=True)
class _Address:
    tries: deque[float] = field(default_factory=lambda: deque(maxlen=_MOST_TRIES))
    unseen: int = 0
    """Tries that no notice has told yet."""
    since: datetime | None = None
    agents: set[str | None] = field(default_factory=set)
    timer: asyncio.TimerHandle | None = None


class Guard:
    def __init__(
        self, notify: Notify, *, now: Callable[[], float] = monotonic, second: float = 1.0
    ) -> None:
        """``notify`` gets a notice when somebody has made too many tries, and then at most
        one in a minute while it goes on. ``second`` is shorter in tests."""
        self._notify = notify
        self._now = now
        self._second = second
        self._addresses: OrderedDict[str, _Address] = OrderedDict()
        self._waiting = 0

    async def wrong_key(self, address: str, agent_id: str | None) -> None:
        """Returns when the answer may go out. The longer it goes on, the later."""
        wait = self._count(address, agent_id)
        if not wait:
            return
        if self._waiting >= MOST_WAITING:
            raise GatewayError(
                429,
                "router.too_many_wrong_keys",
                "Too many requests came with a wrong key.",
                "Check the key on the router screen, then try again.",
                kind="rate_limit_error",
                headers={"retry-after": f"{LONGEST_WAIT_SECONDS:.0f}"},
            )
        self._waiting += 1
        try:
            await asyncio.sleep(wait * self._second)
        finally:
            self._waiting -= 1

    def close(self) -> None:
        """Tell what no notice has told yet."""
        for name, address in self._addresses.items():
            if address.timer is not None:
                address.timer.cancel()
                self._tell(name, address)

    def _count(self, name: str, agent_id: str | None) -> float:
        now = self._now()
        address = self._addresses.setdefault(name, _Address())
        self._addresses.move_to_end(name)
        if len(self._addresses) > _MOST_ADDRESSES:
            _, oldest = self._addresses.popitem(last=False)
            if oldest.timer is not None:
                oldest.timer.cancel()
        tries = address.tries
        while tries and tries[0] <= now - WINDOW_SECONDS:
            tries.popleft()
        tries.append(now)
        if address.since is None:
            address.since = datetime.now(UTC)
        address.unseen += 1
        address.agents.add(agent_id)
        over = len(tries) - FREE_TRIES
        if over <= 0:
            if address.timer is None and len(tries) == 1:
                # Single mistakes over many hours are not one long attack.
                address.unseen, address.since = 1, datetime.now(UTC)
                address.agents = {agent_id}
            return 0.0
        if address.timer is None:
            self._tell(name, address)
            self._wait_for_more(name, address)
        return float(over)

    def _wait_for_more(self, name: str, address: _Address) -> None:
        loop = asyncio.get_running_loop()
        address.timer = loop.call_later(
            WINDOW_SECONDS * self._second, self._minute_is_over, name, address
        )

    def _minute_is_over(self, name: str, address: _Address) -> None:
        address.timer = None
        if address.unseen:
            self._tell(name, address)
            self._wait_for_more(name, address)

    def _tell(self, name: str, address: _Address) -> None:
        if not address.unseen or address.since is None:
            return
        self._notify(
            {
                "code": "router.many_wrong_keys",
                "from": address.since.isoformat(),
                "to": datetime.now(UTC).isoformat(),
                "address": name,
                "tries": address.unseen,
                "agent_id": next(iter(address.agents)) if len(address.agents) == 1 else None,
            }
        )
        address.unseen, address.since, address.agents = 0, None, set()
