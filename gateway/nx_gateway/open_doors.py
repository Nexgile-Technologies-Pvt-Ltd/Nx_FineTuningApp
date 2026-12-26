"""Keeps the listening sockets of this process open on Windows.

When a caller goes away while Windows lets it in, that attempt ends with an error. asyncio then closes the listening
socket, and no agent can reach the gateway any more: https://github.com/python/cpython/issues/93821
The engine does the same in `nx_engine/core/open_doors.py`.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import sys
from collections.abc import Awaitable, Callable
from itertools import count
from typing import Any

logger = logging.getLogger(__name__)

Accept = Callable[[Any, Any], Awaitable[Any]]

AT_ONCE = 100  # tries. After them there is a pause, because an error that stays must not keep the processor busy.
PAUSE = 0.1  # seconds


def keep_doors_open() -> None:
    """For every server that this process starts from now on. macOS and Linux do not need it."""
    if sys.platform == "win32":
        accept = asyncio.IocpProactor.accept
        if not hasattr(accept, "__wrapped__"):
            asyncio.IocpProactor.accept = steady(accept)  # type: ignore[assignment, method-assign]


def steady(accept: Accept) -> Callable[[Any, Any], asyncio.Task[Any]]:
    """The same `accept`, which waits for the next caller when one goes away."""

    @functools.wraps(accept)
    def again(proactor: Any, listener: Any) -> asyncio.Task[Any]:
        return asyncio.get_running_loop().create_task(_next_caller(accept, proactor, listener))

    return again


async def _next_caller(accept: Accept, proactor: Any, listener: Any) -> Any:
    for tries in count(1):
        try:
            return await accept(proactor, listener)
        except OSError as error:
            if listener.fileno() == -1:  # The server has closed it.
                raise
            logger.info("A caller went away while it was let in (%s). The door stays open.", error)
        await asyncio.sleep(0 if tries < AT_ONCE else PAUSE)
