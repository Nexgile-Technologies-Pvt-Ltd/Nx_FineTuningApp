"""Tells a team server how the requests of its agents ended, from the log of the router (E02.5).

The core may not depend on a module, so `core/availability.py` asks for this, and `__main__.py` puts both together.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from nx_engine.contracts.router import DecisionFilter, Result, Router, UsageGroup

from .core import registry
from .core.availability import Count, Ended

ENDED = {
    Result.ANSWERED: Ended.ANSWERED,
    Result.ANSWERED_BY_FALLBACK: Ended.ANSWERED,
    Result.FAILED: Ended.FAILED,
    Result.INTERRUPTED: Ended.FAILED,
}
"""Every other result is left out."""


def counted(since: datetime, until: datetime) -> Iterable[Count]:
    """Count the requests of this time, without the tests."""
    router = registry.get(Router)  # type: ignore[type-abstract]
    for result in Result:
        where = DecisionFilter(since=since, until=until, results=frozenset({result}))
        for row in router.usage(where, by=[UsageGroup.TARGET]):
            ended = ENDED.get(result, Ended.LEFT_OUT)
            yield Count(row.keys[UsageGroup.TARGET], ended, row.requests)
