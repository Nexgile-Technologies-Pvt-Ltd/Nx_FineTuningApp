"""Live events, from any part of the engine to the screens and to other parts.

    from nx_engine.core import events

    events.publish("sources.document_added", {"document_id": document.id})

Inside a `db.session()` block an event waits until the block is saved, and is dropped when the block fails. So
nobody hears about something that did not happen.

Events go out in groups, ten times a second at most. Each has an ID that only goes up, so a screen that lost its
connection gets exactly what it missed.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa

from . import db
from .bridge import in_engine
from .errors import AppError
from .models import EventRow
from .types import utc_now

log = logging.getLogger(__name__)

GROUP_FOR = 0.1
"""Seconds that events wait for others, to go out together."""
KEEP_EVENTS = 50_000
KEEP_FOR = timedelta(days=1)
"""How far back a screen can catch up (proposed). After that it has to load everything again."""
LARGEST = 16 * 1024
MISSED = "events.missed"
"""Sent to a screen that was away for too long: load everything again."""
_TOPIC = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+")


@dataclass(frozen=True, slots=True)
class Event:
    """Something that happened."""

    id: int
    topic: str
    data: dict[str, Any]
    at: datetime


type Listener = Callable[[Sequence[Event]], None]


@dataclass(frozen=True, slots=True)
class _Waiting:
    topic: str
    data: dict[str, Any]
    at: datetime
    keep: bool
    """Whether it is saved. Progress is not: only the newest matters, and a restart makes all of it old."""


@dataclass(frozen=True, slots=True)
class _Listening:
    topics: Sequence[str]
    listener: Listener
    on_close: Callable[[], None] | None


def matches(topic: str, wanted: Sequence[str]) -> bool:
    """Say whether a topic is wanted. `jobs` also stands for `jobs.progress`. Nothing means everything."""
    return not wanted or any(topic == name or topic.startswith(f"{name}.") for name in wanted)


class Hub:
    """The events of one open workspace."""

    def __init__(self) -> None:
        with db.read_session() as session:
            newest = session.scalar(sa.select(sa.func.max(EventRow.id))) or 0
        # The IDs go on after the last saved one. The time is part of it because the last events before a crash
        # with a full disk were sent but not saved, and their IDs must not come again.
        self._newest = max(newest, int(utc_now().timestamp() * 100))
        self._lost = 0
        """The newest event that could not be saved, for example because the disk was full."""
        self._lock = threading.Condition()
        self._waiting: list[_Waiting] = []
        self._latest: dict[tuple[str, str], _Waiting] = {}
        self._listeners: dict[object, _Listening] = {}
        self._recent: deque[Event] = deque(maxlen=5000)
        self._since_trim = 0
        self._open = True
        self._has_ended = False
        self._thread = threading.Thread(target=self._run, name="events", daemon=True)
        self._thread.start()

    def add(self, topic: str, data: dict[str, Any], latest: str | None) -> None:
        with self._lock:
            waiting = _Waiting(topic, data, utc_now(), keep=latest is None)
            if latest is None:
                self._waiting.append(waiting)
            else:
                self._latest[(topic, latest)] = waiting
            self._lock.notify_all()

    def listen(
        self, topics: Sequence[str], listener: Listener, on_close: Callable[[], None] | None = None
    ) -> Callable[[], None]:
        """Call `listener` with each group of events, and `on_close` once when no more will come."""
        key = object()
        with self._lock:
            self._listeners[key] = _Listening(tuple(topics), listener, on_close)
            too_late = self._has_ended
        if too_late and on_close:
            on_close()

        def stop() -> None:
            with self._lock:
                self._listeners.pop(key, None)

        return stop

    def end_listening(self) -> None:
        """Tell every listener that no more will come."""
        with self._lock:
            self._has_ended = True
            listeners = list(self._listeners.values())
            self._listeners.clear()
        for one in listeners:
            if one.on_close:
                one.on_close()

    @property
    def newest(self) -> int:
        """The ID of the last event that went out."""
        return self._newest

    def since(self, last: int, topics: Sequence[str]) -> list[Event] | None:
        """Return the events after this ID, or None when some of them are gone."""
        with self._lock:
            recent = list(self._recent)
            if last == self._newest:
                return []
            if last > self._newest:  # an ID from another workspace
                return None
            saved = last >= self._lost
        if recent and recent[0].id <= last + 1:
            found = recent
        elif not saved:
            return None
        else:
            with db.read_session() as session:
                oldest = session.scalar(sa.select(sa.func.min(EventRow.id)))
                if oldest is None or (oldest > last + 1 and session.get(EventRow, last) is None):
                    return None
                query = sa.select(EventRow).where(EventRow.id > last).order_by(EventRow.id)
                found = [Event(it.id, it.topic, it.data, it.at) for it in session.scalars(query)]
        return [event for event in found if event.id > last and matches(event.topic, topics)]

    def close(self) -> None:
        """Send what is waiting, then stop."""
        with self._lock:
            self._open = False
            self._lock.notify_all()
        self._thread.join()
        self.end_listening()

    def _run(self) -> None:
        while True:
            with self._lock:
                while self._open and not self._waiting and not self._latest:
                    self._lock.wait()
                if self._open:
                    self._lock.wait(GROUP_FOR)  # more may come
                waiting = sorted([*self._waiting, *self._latest.values()], key=lambda it: it.at)
                self._waiting = []
                self._latest = {}
                still_open = self._open
            if waiting:
                self._send(waiting)
            elif not still_open:
                return

    def _send(self, waiting: Sequence[_Waiting]) -> None:
        group = [
            Event(self._newest + number, item.topic, item.data, item.at)
            for number, item in enumerate(waiting, 1)
        ]
        # Saved first, so that a screen can always catch up from the last event it saw.
        try:
            if keep := [event for event, item in zip(group, waiting, strict=True) if item.keep]:
                self._save(keep)
        except Exception as error:
            self._lost = group[-1].id
            why = error.detail if isinstance(error, AppError) else type(error).__name__
            log.warning("%d events were sent but not saved: %s", len(group), why)
        with self._lock:
            self._newest = group[-1].id
            self._recent.extend(group)
            listeners = list(self._listeners.values())
        for one in listeners:
            if chosen := [event for event in group if matches(event.topic, one.topics)]:
                try:
                    one.listener(chosen)
                except Exception:
                    log.exception("A listener failed on %s", chosen[0].topic)

    def _save(self, group: Sequence[Event]) -> None:
        with db.session() as session:
            session.execute(
                sa.insert(EventRow),
                [
                    {"id": event.id, "topic": event.topic, "data": event.data, "at": event.at}
                    for event in group
                ],
            )
            self._since_trim += len(group)
            if self._since_trim >= KEEP_EVENTS // 10:
                self._since_trim = 0
                session.execute(
                    sa.delete(EventRow).where(EventRow.id <= group[-1].id - KEEP_EVENTS)
                )


_hub: Hub | None = None


def open_hub() -> None:
    """Start sending. The host calls this when a workspace opens."""
    global _hub
    _hub = Hub()


def close_hub() -> None:
    """Send what is waiting, and stop. The host calls this before a workspace closes."""
    global _hub
    if _hub is not None:
        _hub.close()
        _hub = None


def stop_listening() -> None:
    """End all streams to the screens, because the engine is about to stop."""
    if _hub is not None:
        _hub.end_listening()


def hub() -> Hub:
    """Return the events of the open workspace."""
    if _hub is None:
        db.current()  # says why no workspace is open
        raise AssertionError("a workspace is open without events")
    return _hub


@in_engine
def publish(topic: str, data: Mapping[str, object], *, latest: str | None = None) -> None:
    """Tell everybody who listens to `topic`, such as `datasets.version_frozen`.

    `data` holds IDs and numbers, never text of documents or prompts, because events are also saved. With `latest`,
    only the newest event for that name goes out when several come close together, and it is not saved. That is
    for progress.
    """
    if not _TOPIC.fullmatch(topic):
        raise ValueError(f"`{topic}` is not a topic. Use `<module>.<what happened>`")
    copy = json.loads(json.dumps(dict(data)))
    if len(json.dumps(copy)) > LARGEST:
        raise ValueError(
            f"the data of `{topic}` is larger than {LARGEST} bytes. Send an ID instead"
        )
    here = hub()
    db.after_commit(lambda: here.add(topic, copy, latest))


def subscribe(topics: str | Sequence[str], listener: Listener) -> Callable[[], None]:
    """Call `listener` with each group of events on these topics. Returns a function that ends it.

    `jobs` also stands for `jobs.changed` and `jobs.progress`. The call comes from another thread, so be quick.
    """
    return hub().listen([topics] if isinstance(topics, str) else topics, listener)


def forget_old() -> None:
    """Remove events that nobody will ask for any more."""
    with db.session() as session:
        session.execute(sa.delete(EventRow).where(EventRow.at < utc_now() - KEEP_FOR))
