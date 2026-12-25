"""What the ``monitoring`` module needs from the rest of the app."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, cast

from sqlalchemy.orm import Session

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""``core.db.session`` to change something, or ``core.db.read_session`` to look at it."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]

_MAX_IN_LOG = 300


def one_line(text: str) -> str:
    """The activity log takes one short line. The whole text stays in the table."""
    line = " ".join(text.split())
    return line if len(line) <= _MAX_IN_LOG else line[: _MAX_IN_LOG - 1] + "…"


class _Later:
    def __init__(self, find: Callable[[], object]) -> None:
        self._find = find

    def __getattr__(self, name: str) -> Any:
        return getattr(self._find(), name)


def later[C](find: Callable[[], C]) -> C:
    """Looks another module up at each call. A module that is missing gives its error only
    when it is needed."""
    return cast(C, _Later(find))
