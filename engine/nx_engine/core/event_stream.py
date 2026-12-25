"""Sends live events to one screen, without missing or repeating one."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable, Sequence

from starlette.concurrency import run_in_threadpool

from .events import MISSED, Event, Hub

KEEP_ALIVE = 15.0
"""Seconds of silence after which a comment shows that the connection still works."""
MOST_WAITING = 20_000
"""More events than this mean that the screen does not read. It then has to load everything again."""
CONNECTED = "events.connected"
"""The first message. Its ID is where to go on when the connection breaks before anything else came."""


async def stream(hub: Hub, topics: Sequence[str], last: int | None) -> AsyncIterator[str]:
    """Yield what happened after the event `last`, and then everything as it happens."""
    loop = asyncio.get_running_loop()
    arrived = asyncio.Event()
    waiting: list[Event] = []
    too_slow = False

    def add(group: Sequence[Event]) -> None:  # runs in the event loop
        nonlocal too_slow
        if len(waiting) + len(group) > MOST_WAITING:
            waiting.clear()
            too_slow = True
        waiting.extend(group)
        arrived.set()

    is_open = True

    def end() -> None:  # runs in the event loop
        nonlocal is_open
        is_open = False
        arrived.set()

    def in_loop(
        action: Callable[..., None], *args: object
    ) -> None:  # runs in the thread of the hub
        with contextlib.suppress(RuntimeError):  # the loop is closed, so nobody listens any more
            loop.call_soon_threadsafe(action, *args)

    # Listen first, then look up the past. What is in both is sent once, because the IDs only go up.
    stop = hub.listen(topics, lambda group: in_loop(add, group), lambda: in_loop(end))
    try:
        start = hub.newest
        if last is None:
            last = start
            yield _text(last, CONNECTED, {})
        else:
            past = await run_in_threadpool(hub.since, last, topics)
            if past is None:
                last = start
                yield _text(last, MISSED, {})
            for event in past or ():
                last = event.id
                yield _text(event.id, event.topic, event.data)
        while is_open or waiting:
            group = waiting.copy()
            waiting.clear()
            arrived.clear()
            if too_slow:
                too_slow = False
                last = group[0].id - 1
                yield _text(last, MISSED, {})
            if text := "".join(
                _text(event.id, event.topic, event.data) for event in group if event.id > last
            ):
                last = group[-1].id
                yield text
            try:
                await asyncio.wait_for(arrived.wait(), KEEP_ALIVE)
            except TimeoutError:
                yield ": still here\n\n"
    finally:
        stop()


def _text(event_id: int, topic: str, data: dict[str, object]) -> str:
    # JSON has no line breaks outside of texts, and inside them it writes them as \n.
    return f"id: {event_id}\nevent: {topic}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
