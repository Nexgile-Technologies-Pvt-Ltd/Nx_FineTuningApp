"""Reads the worker's `events.jsonl` while it grows, and finds any part of it again."""

from __future__ import annotations

import json
import threading
from bisect import bisect_right
from collections.abc import Mapping
from pathlib import Path
from typing import Any

Line = Mapping[str, Any]


class EventFile:
    """Remembers where each event is, so that a long file is read only once."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._numbers: list[int] = []
        self._places: list[int] = []
        self._end = 0

    def read_new(self) -> list[Line]:
        """The events since the last call. A half-written last line waits for its end, and
        a line that a crash left broken is skipped."""
        with self._lock:
            try:
                with self.path.open("rb") as file:
                    file.seek(self._end)
                    data = file.read()
            except FileNotFoundError:
                return []
            found: list[Line] = []
            for line in data[: data.rfind(b"\n") + 1].splitlines(keepends=True):
                event = _parse(line)
                if event is not None:
                    self._numbers.append(event["seq"])
                    self._places.append(self._end)
                    found.append(event)
                self._end += len(line)
            return found

    @property
    def last_number(self) -> int:
        """The number of the last event that was read, or 0."""
        return self._numbers[-1] if self._numbers else 0

    def after(self, number: int, limit: int) -> list[Line]:
        """Up to `limit` events that come after `number`, oldest first."""
        self.read_new()
        with self._lock:
            first = bisect_right(self._numbers, number)
            places = self._places[first : first + limit]
            if not places:
                return []
            with self.path.open("rb") as file:
                found: list[Line] = []
                for place in places:
                    file.seek(place)
                    event = _parse(file.readline())
                    if event is not None:
                        found.append(event)
                return found


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        event = json.loads(line)
        return event if isinstance(event["seq"], int) and isinstance(event["type"], str) else None
    except (ValueError, KeyError, TypeError):
        return None
