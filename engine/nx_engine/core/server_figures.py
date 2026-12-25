"""The figures of a team server that Prometheus reads (E02.5). Each one is looked up when it asks."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING

import sqlalchemy as sa

from . import availability, backup_watch, db, gateways, licence
from .models import JobRow
from .slow_queries import SLOW_SECONDS
from .telemetry import Gauge
from .types import utc_now

if TYPE_CHECKING:
    from .host import Host

type Figures = Iterable[tuple[Mapping[str, str], float]]


def of(host: Host) -> list[Gauge]:
    """The figures of this server."""

    def ready() -> Figures:
        yield {}, host.not_ready() is None

    def while_open(look: Callable[[], Figures]) -> Callable[[], Figures]:
        """There is nothing to look up before the database is open."""
        return lambda: look() if host.workspace else ()

    return [
        Gauge("nx_ready", "1 when the server can answer requests to its API.", ready),
        Gauge("nx_gateways", "Gateways that answer the engine.", _gateways),
        Gauge("nx_gateway_entries", "Entries of the log at the gateways.", _entries, ("state",)),
        Gauge("nx_open_requests", "Requests that a model answers now.", _open, ("model",)),
        Gauge("nx_jobs", "Jobs that have not ended.", while_open(_jobs), ("state",)),
        Gauge(
            "nx_slow_queries",
            f"Questions to the database that took over {SLOW_SECONDS} s, since the engine started.",
            while_open(_slow_queries),
        ),
        Gauge("nx_backup_age_seconds", "The age of the newest backup.", while_open(_backup)),
        Gauge(
            "nx_backup_problems", "What is wrong with the backups.", while_open(_backup_problems)
        ),
        Gauge(
            "nx_licence_days_left", "Days until no new training may start.", while_open(_licence)
        ),
        Gauge(
            "nx_availability_ratio",
            f"This month: {availability.FORMULA}. An empty model stands for all together.",
            while_open(availability.this_month),
            ("model",),
        ),
    ]


def _gateways() -> Figures:
    if (count := gateways.count()) is not None:
        yield {}, count


def _entries() -> Figures:
    if status := gateways.status():
        yield {"state": "waiting"}, status["waiting_entries"]
        yield {"state": "lost"}, status["lost_entries"]


def _open() -> Figures:
    if status := gateways.status():
        for model, count in status["in_flight"].items():
            yield {"model": model}, count


def _jobs() -> Figures:
    ended = ("succeeded", "failed", "cancelled")
    with db.read_session() as session:
        rows = session.execute(
            sa.select(JobRow.state, sa.func.count())
            .where(JobRow.state.not_in(ended))
            .group_by(JobRow.state)
        ).all()
    for state, count in rows:
        yield {"state": state}, count


def _slow_queries() -> Figures:
    yield {}, sum(it.times for it in db.current().slow.list())


def _backup() -> Figures:
    found = backup_watch.status()
    if found.last_backup:
        snapshot = backup_watch.snapshot_of(found.last_backup)
        if snapshot:
            yield {}, (utc_now() - snapshot).total_seconds()


def _backup_problems() -> Figures:
    yield {}, len(backup_watch.status().problems)


def _licence() -> Figures:
    if (left := licence.standing().days_left) is not None:
        yield {}, left
