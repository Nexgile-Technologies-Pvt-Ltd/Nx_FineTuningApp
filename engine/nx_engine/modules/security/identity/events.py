"""Leaves out of the live events what belongs to other projects.

The core sends every event to every screen (`core/event_stream.py`). On the team server, each person
gets only those of their projects:

- an event with a `project_id` belongs to that project, and with `null` to everybody
- an event about a line or a job belongs to the project of that line or job
- any other goes only to people with a role for every project, because nobody can say whose it is
"""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any, Final

import sqlalchemy as sa

from nx_engine.core import db
from nx_engine.modules.security.identity import who

PATH: Final = "/api/v1/core/events"
_FROM_THE_STREAM: Final = frozenset({"events.connected", "events.missed"})
_KNOWN: Final = 2_000
"""How many lines and jobs to remember for each screen, so that progress does not ask each time."""


class OnlyOurs:
    """For one open stream. Call it as the person who listens."""

    def __init__(self) -> None:
        self._known: OrderedDict[tuple[str, str], bool] = OrderedDict()

    def __call__(self, chunk: bytes) -> bytes:
        """The core sends whole events, one or more at a time."""
        parts = chunk.decode().split("\n\n")
        return "\n\n".join(it if self._may_have(it) else _only_number(it) for it in parts).encode()

    def _may_have(self, text: str) -> bool:
        fields = dict(line.partition(": ")[::2] for line in text.splitlines())
        topic = fields.get("event")
        if not topic or topic in _FROM_THE_STREAM:
            return True
        reach = who.reach()
        if reach.everywhere:
            return True
        try:
            data = json.loads(fields.get("data", ""))
        except ValueError:
            return False
        if "project_id" in data:
            return data["project_id"] is None or reach.covers(str(data["project_id"]))
        return self._is_about_ours(topic, data)

    def _is_about_ours(self, topic: str, data: dict[str, Any]) -> bool:
        if topic.startswith("jobs."):
            table, found = "core_jobs", data.get("id")
        else:
            table, found = "projects_lines", data.get("line_id")
        if not isinstance(found, str):
            return False
        key = table, found
        if key not in self._known:
            self._known[key] = _is_visible(table, found)
            if len(self._known) > _KNOWN:
                self._known.popitem(last=False)
        return self._known[key]


def _is_visible(table: str, row_id: str) -> bool:
    """The database leaves out what belongs to other projects (`separation.py`)."""
    rows = sa.table(table, sa.column("id"))
    with db.read_session() as session:
        return session.scalar(sa.select(rows.c.id).where(rows.c.id == row_id)) is not None


def _only_number(text: str) -> str:
    """A screen that comes back says the number of the last event, so it has to learn that one too.
    An event without data does nothing else:
    https://html.spec.whatwg.org/multipage/server-sent-events.html#dispatchMessage"""
    return next((line for line in text.splitlines() if line.startswith("id: ")), ": other")
