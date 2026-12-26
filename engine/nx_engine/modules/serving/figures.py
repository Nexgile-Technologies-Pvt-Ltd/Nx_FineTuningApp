"""Speed, errors and use of each version that answers real users (SRV-5).

The gateway measures every request and reports it when it has ended. This file keeps the raw
values, so that p50 and p95 of any period come from the values themselves. Nothing here is
a counter that a restart could reset: a request is one row, and stays one.

The texts of requests never come here.
"""

from __future__ import annotations

import logging
import math
import threading
from array import array
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nx_engine.contracts.serving import (
    AgentUse,
    Endpoint,
    Percentiles,
    RequestOutcome,
    RequestRecord,
    ServingStats,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.serving.conversion import Sessions
from nx_engine.modules.serving.models import GpuUseRow, OutsideRow, RequestRow, ServedRow
from nx_engine.modules.serving.old import delete_old

log = logging.getLogger(__name__)

KEPT = timedelta(days=90)
"""As long as the log of the router keeps single requests (proposed)."""
WRITE_EVERY = 1.0
"""Requests are written together. When the app crashes, at most these seconds are lost here."""
MOST_WAITING = 50_000
"""When the database takes nothing for a long time, the oldest are dropped after so many."""
LOOK_EVERY = 10.0
"""How often a GPU is asked how busy it is (proposed)."""
CLEAN_EVERY = timedelta(hours=6)

type Busy = Callable[[], Iterable[tuple[str, str | None]]]
"""The versions that answer real users now, each with the GPU that it runs on."""

HERE = "here"
"""Only what a model server of this app answered, without the copies at other places."""


@dataclass(frozen=True, slots=True)
class _Use:
    requests: int
    errors: int
    cancelled: int
    refused: int


class Figures:
    def __init__(
        self,
        session: Sessions,
        read_session: Sessions,
        *,
        busy: Busy,
        gpu_use: Callable[[str], float | None],
        clock: Callable[[], datetime],
        write_every: float = WRITE_EVERY,
        look_every: float = LOOK_EVERY,
        elsewhere: Callable[[], Iterable[str]] = tuple,
    ) -> None:
        """`elsewhere` are the versions that answer at another place."""
        self._session = session
        self._read_session = read_session
        self._busy = busy
        self._gpu_use = gpu_use
        self._clock = clock
        self._write_every = write_every
        self._look_every = look_every
        self._elsewhere = elsewhere
        self._waiting: list[RequestRecord] = []
        self._hand = threading.Lock()
        """Held for a moment, to put something into `_waiting` or to take all of it."""
        self._one_writer = threading.Lock()
        self._ending = threading.Event()
        self._threads: list[threading.Thread] = []
        self._cleaned: datetime | None = None

    def open(self) -> None:
        for name, work, every in (
            ("serving-figures", self._write_and_clean, self._write_every),
            ("serving-gpu-use", self.look_at_gpus, self._look_every),
        ):
            thread = threading.Thread(target=self._repeat, args=(work, every), name=name)
            thread.daemon = True
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        self._ending.set()
        for thread in self._threads:
            thread.join(10)
        self._write_and_clean()

    def _repeat(self, work: Callable[[], None], every: float) -> None:
        while not self._ending.wait(every):
            try:
                work()
            except Exception:
                log.exception("The figures of the live models could not be kept. Trying again.")

    # --- what comes in ---

    def served(self, endpoint: Endpoint) -> None:
        """A model server gets a new ID at each start. The gateway can report a request
        after the app was restarted, so we write down which version was behind each ID."""
        if endpoint.model.version_id is None:
            return
        with self._session() as session:
            session.merge(
                ServedRow(
                    endpoint_id=endpoint.id,
                    version_id=endpoint.model.version_id,
                    line_id=endpoint.line_id,
                    started_at=endpoint.created_at,
                )
            )

    def record(self, record: RequestRecord) -> None:
        with self._hand:
            self._waiting.append(record)
            del self._waiting[:-MOST_WAITING]

    def _write_and_clean(self) -> None:
        self.write()
        now = self._clock()
        if self._cleaned is None or now - self._cleaned > CLEAN_EVERY:
            self.forget_before(now - KEPT)
            self._cleaned = now

    def write(self) -> None:
        """Everything that was recorded until now is in the database after this."""
        with self._one_writer:
            with self._hand:
                found, self._waiting = self._waiting, []
            if not found:
                return
            try:
                self._write(found)
            except IntegrityError:
                self._write_one_by_one(found)
            except Exception:
                with self._hand:  # Nothing is lost: the next try takes them too.
                    self._waiting = [*found, *self._waiting][-MOST_WAITING:]
                raise

    def _write_one_by_one(self, found: Sequence[RequestRecord]) -> None:
        """One record that the database refuses must not stop the figures of all others."""
        refused = 0
        for record in found:
            try:
                self._write([record])
            except IntegrityError:
                refused += 1
        log.error("%d requests with a wrong record are not counted.", refused)

    def _write(self, found: Sequence[RequestRecord]) -> None:
        ids = {record.endpoint_id for record in found}
        with self._session() as session:
            rows = session.execute(
                sa.select(ServedRow.endpoint_id, ServedRow.version_id).where(
                    ServedRow.endpoint_id.in_(ids)
                )
            )
            version_of = {endpoint_id: version_id for endpoint_id, version_id in rows}
            copies = set(session.scalars(sa.select(OutsideRow.id).where(OutsideRow.id.in_(ids))))
            session.add_all(
                RequestRow(
                    id=new_id(),
                    version_id=version_of[record.endpoint_id],
                    agent=record.agent,
                    at=record.at,
                    first_token_ms=record.first_token_ms,
                    total_ms=record.total_ms,
                    input_tokens=record.input_tokens,
                    output_tokens=record.output_tokens,
                    outcome=record.outcome.value,
                    copy_id=record.endpoint_id if record.endpoint_id in copies else None,
                )
                for record in found
                if record.endpoint_id in version_of
            )
        if unknown := len(ids - version_of.keys()):
            log.warning("Requests of %d unknown model servers are not counted.", unknown)

    def look_at_gpus(self) -> None:
        """One look at each GPU counts for every version that runs on it."""
        found: dict[str, float | None] = {}
        minute = self._clock().replace(second=0, microsecond=0)
        for version_id, gpu_id in self._busy():
            if gpu_id is None:
                continue
            if gpu_id not in found:
                found[gpu_id] = self._gpu_use(gpu_id)
            if (percent := found[gpu_id]) is not None:
                self._add(version_id, minute, percent)

    def _add(self, version_id: str, minute: datetime, percent: float) -> None:
        with self._session() as session:
            row = session.get(GpuUseRow, (version_id, minute))
            if row is None:
                row = GpuUseRow(version_id=version_id, minute=minute, looks=0, percent_sum=0.0)
                session.add(row)
            row.looks += 1
            row.percent_sum += percent

    def forget_before(self, moment: datetime) -> None:
        with self._read_session() as session:
            versions = {
                version_id
                for table in (ServedRow, GpuUseRow)
                for version_id in session.scalars(sa.select(table.version_id).distinct())
            }
        # A server can run for longer than that, so its row stays while it has requests.
        has_requests = sa.exists().where(RequestRow.version_id == ServedRow.version_id)
        running = {version_id for version_id, _ in self._busy()} | set(self._elsewhere())
        for version_id in versions:
            old = [
                sa.delete(RequestRow).where(
                    RequestRow.version_id == version_id, RequestRow.at < moment
                ),
                sa.delete(GpuUseRow).where(
                    GpuUseRow.version_id == version_id, GpuUseRow.minute < moment
                ),
            ]
            if version_id not in running:
                old.append(
                    sa.delete(ServedRow).where(
                        ServedRow.version_id == version_id,
                        ServedRow.started_at < moment,
                        ~has_requests,
                    )
                )
            delete_old(self._session, old)

    # --- what comes out ---

    def versions(self, line_id: str, since: datetime, until: datetime) -> list[str]:
        """The versions of a line that answered requests here in this period."""
        self.write()
        query = (
            sa.select(ServedRow.version_id)
            .where(
                ServedRow.line_id == line_id,
                sa.exists().where(
                    RequestRow.version_id == ServedRow.version_id,
                    *_within(since, until),
                    *_by(HERE),
                ),
            )
            .group_by(ServedRow.version_id)
            .order_by(sa.func.max(ServedRow.started_at).desc())
        )
        with self._read_session() as session:
            return list(session.scalars(query))

    def copies(self, version_ids: Iterable[str], since: datetime, until: datetime) -> set[str]:
        """The copies of these versions that answered requests in this period."""
        self.write()
        query = (
            sa.select(RequestRow.copy_id)
            .where(RequestRow.version_id.in_(set(version_ids)), *_within(since, until))
            .distinct()
        )
        with self._read_session() as session:
            return {copy_id for copy_id in session.scalars(query) if copy_id is not None}

    def all_versions(self, line_id: str) -> list[str]:
        """Every version that has answered real users of this line, as far as it is known."""
        query = sa.select(ServedRow.version_id).where(ServedRow.line_id == line_id).distinct()
        with self._read_session() as session:
            return list(session.scalars(query))

    def stats(
        self, version_id: str, since: datetime, until: datetime, *, by: str | None = None
    ) -> ServingStats:
        """`by` is one copy, or `HERE`. Without it, everything that answered as this version."""
        self.write()
        seconds = max((until - since).total_seconds(), 1e-9)
        mine = (RequestRow.version_id == version_id, *_within(since, until), *_by(by))
        first, total = array("d"), array("d")
        with self._read_session() as session:
            # Sorting a million values here takes a second. SQLite needs much longer.
            for first_ms, total_ms in session.execute(
                sa.select(RequestRow.first_token_ms, RequestRow.total_ms).where(
                    *mine, RequestRow.outcome == RequestOutcome.OK.value
                )
            ):
                total.append(total_ms)
                if first_ms is not None:
                    first.append(first_ms)
            written, by_agent = _use(session, mine)
            gpu_use = _gpu_use(session, version_id, since, until) if by in (None, HERE) else None
        return ServingStats(
            version_id=version_id,
            since=since,
            until=until,
            requests=sum(use.requests for use in by_agent.values()),
            errors=sum(use.errors for use in by_agent.values()),
            cancelled=sum(use.cancelled for use in by_agent.values()),
            refused=sum(use.refused for use in by_agent.values()),
            first_token=percentiles(first),
            total=percentiles(total),
            output_tokens_per_second=None if written is None else written / seconds,
            requests_per_minute=sum(use.requests for use in by_agent.values()) * 60 / seconds,
            gpu_use_percent=gpu_use,
            agents=tuple(
                AgentUse(
                    agent=agent,
                    requests=use.requests,
                    errors=use.errors,
                    cancelled=use.cancelled,
                )
                for agent, use in sorted(
                    by_agent.items(), key=lambda item: (-item[1].requests, item[0] or "")
                )
            ),
        )


def _within(since: datetime, until: datetime) -> tuple[sa.ColumnElement[bool], ...]:
    return RequestRow.at >= since, RequestRow.at < until


def _by(who: str | None) -> tuple[sa.ColumnElement[bool], ...]:
    """A copy is far away, on another GPU. Its times say nothing about the server here."""
    if who is None:
        return ()
    return (RequestRow.copy_id.is_(None) if who == HERE else RequestRow.copy_id == who,)


def _use(
    session: Session, mine: Sequence[sa.ColumnElement[bool]]
) -> tuple[int | None, dict[str | None, _Use]]:
    """All tokens that were written, and the requests of each agent."""
    query = (
        sa.select(
            RequestRow.agent,
            RequestRow.outcome,
            sa.func.count(),
            sa.func.sum(RequestRow.output_tokens),
        )
        .where(*mine)
        .group_by(RequestRow.agent, RequestRow.outcome)
    )
    written: int | None = None
    counts: dict[str | None, Counter[str]] = {}
    for agent, outcome, count, tokens in session.execute(query):
        counts.setdefault(agent, Counter())[outcome] += count
        if tokens is not None:
            written = (written or 0) + int(tokens)
    return written, {
        agent: _Use(
            requests=found.total(),
            errors=found[RequestOutcome.ERROR.value],
            cancelled=found[RequestOutcome.CANCELLED.value],
            refused=found[RequestOutcome.REFUSED.value],
        )
        for agent, found in counts.items()
    }


def _gpu_use(session: Session, version_id: str, since: datetime, until: datetime) -> float | None:
    """From the sums of all looks, not from the averages of the minutes."""
    looks, percent = session.execute(
        sa.select(sa.func.sum(GpuUseRow.looks), sa.func.sum(GpuUseRow.percent_sum)).where(
            GpuUseRow.version_id == version_id,
            GpuUseRow.minute >= since.replace(second=0, microsecond=0),
            GpuUseRow.minute < until,
        )
    ).one()
    return float(percent) / float(looks) if looks else None


def percentiles(values: Iterable[float]) -> Percentiles | None:
    """By nearest rank: a value that was really measured, and never one in between."""
    ordered = sorted(values)
    if not ordered:
        return None

    def at(percent: int) -> float:
        return ordered[math.ceil(percent * len(ordered) / 100) - 1]

    return Percentiles(p50_ms=at(50), p95_ms=at(95), requests=len(ordered))
