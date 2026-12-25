"""The list of outgoing connections, for the screen of the same name."""

from __future__ import annotations

import logging
import queue
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.security import (
    EgressConnection,
    EgressPurpose,
    EgressRefusal,
    EgressState,
)
from nx_engine.modules.security.ids import new_id
from nx_engine.modules.security.models import ConnectionRow, Sessions

KEEP_FOR = timedelta(days=90)
"""Proposed. After that a connection is removed from the list."""

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class Destination:
    """All connections to one address for one purpose, added up."""

    purpose: EgressPurpose
    host: str
    port: int
    connections: int
    refused: int
    bytes_sent: int
    bytes_received: int
    last_at: datetime


class Journal:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions
        self._later: queue.SimpleQueue[ConnectionRow] = queue.SimpleQueue()

    def start(self, purpose: EgressPurpose, host: str, port: int, *, via_proxy: bool) -> str:
        """Raises when it cannot be written. Then the connection must not happen."""
        row = _row(purpose, host, port, EgressState.OPEN, via_proxy=via_proxy)
        connection_id = row.id
        with self._sessions() as session:
            self._write_waiting(session)
            session.add(row)
        return connection_id

    def end(self, connection_id: str, state: EgressState, sent: int, received: int) -> None:
        """Never raises: the connection has happened, and its start is in the list."""
        try:
            with self._sessions() as session:
                session.execute(
                    update(ConnectionRow)
                    .where(ConnectionRow.id == connection_id)
                    .values(
                        state=state.value,
                        ended_at=datetime.now(UTC),
                        bytes_sent=sent,
                        bytes_received=received,
                    )
                )
        except Exception as error:
            _log.warning(
                "The end of an outgoing connection was not saved (%s).", type(error).__name__
            )

    def refused(self, purpose: EgressPurpose, host: str, port: int, refusal: EgressRefusal) -> None:
        """Never raises, because the connection is refused in any case."""
        row = _row(purpose, host, port, EgressState.REFUSED, refusal=refusal)
        try:
            with self._sessions() as session:
                self._write_waiting(session)
                session.add(row)
        except Exception as error:
            _log.warning("A refused connection was not saved (%s).", type(error).__name__)

    def refused_later(
        self, purpose: EgressPurpose, host: str, port: int, refusal: EgressRefusal
    ) -> None:
        """For the guard. It can be called in the middle of anything, also while the
        database writes, so it only makes a note. The next call saves it."""
        self._later.put(_row(purpose, host, port, EgressState.REFUSED, refusal=refusal))

    def after_a_stop(self) -> None:
        """Call this when the workspace opens. Connections that were open are not any more."""
        with self._sessions() as session:
            session.execute(
                update(ConnectionRow)
                .where(ConnectionRow.state == EgressState.OPEN.value)
                .values(state=EgressState.FAILED.value)
            )
            session.execute(
                delete(ConnectionRow).where(ConnectionRow.started_at < datetime.now(UTC) - KEEP_FOR)
            )

    def page(
        self,
        *,
        cursor: str | None = None,
        limit: int = 50,
        purpose: EgressPurpose | None = None,
        state: EgressState | None = None,
        host: str | None = None,
    ) -> tuple[Sequence[EgressConnection], str | None]:
        """The newest first."""
        limit = max(1, min(limit, 200))
        wanted = select(ConnectionRow).order_by(ConnectionRow.id.desc()).limit(limit + 1)
        if cursor:
            wanted = wanted.where(ConnectionRow.id < cursor)
        if purpose:
            wanted = wanted.where(ConnectionRow.purpose == purpose.value)
        if state:
            wanted = wanted.where(ConnectionRow.state == state.value)
        if host:
            wanted = wanted.where(ConnectionRow.host.contains(host.lower(), autoescape=True))
        with self._sessions() as session:
            self._write_waiting(session)
            session.flush()
            found = [_connection(row) for row in session.scalars(wanted)]
        return found[:limit], (found[limit - 1].id if len(found) > limit else None)

    def destinations(self) -> Sequence[Destination]:
        """Each address once, the last used first."""
        refused = func.sum(case((ConnectionRow.state == EgressState.REFUSED.value, 1), else_=0))
        last = func.max(ConnectionRow.started_at)
        wanted = (
            select(
                ConnectionRow.purpose,
                ConnectionRow.host,
                ConnectionRow.port,
                func.count(),
                refused,
                func.sum(ConnectionRow.bytes_sent),
                func.sum(ConnectionRow.bytes_received),
                last,
            )
            .group_by(ConnectionRow.purpose, ConnectionRow.host, ConnectionRow.port)
            .order_by(last.desc())
        )
        with self._sessions() as session:
            self._write_waiting(session)
            session.flush()
            return [
                Destination(
                    purpose=EgressPurpose(purpose),
                    host=host,
                    port=port,
                    connections=count,
                    refused=int(no or 0),
                    bytes_sent=int(sent or 0),
                    bytes_received=int(received or 0),
                    last_at=at,
                )
                for purpose, host, port, count, no, sent, received, at in session.execute(wanted)
            ]

    def _write_waiting(self, session: Session) -> None:
        while True:
            try:
                session.add(self._later.get_nowait())
            except queue.Empty:
                return


def _row(
    purpose: EgressPurpose,
    host: str,
    port: int,
    state: EgressState,
    *,
    refusal: EgressRefusal | None = None,
    via_proxy: bool = False,
) -> ConnectionRow:
    now = datetime.now(UTC)
    return ConnectionRow(
        id=new_id(),
        purpose=purpose.value,
        host=host[:255],
        port=port,
        state=state.value,
        refusal=refusal.value if refusal else None,
        via_proxy=via_proxy,
        bytes_sent=0,
        bytes_received=0,
        started_at=now,
        ended_at=now if state is EgressState.REFUSED else None,
    )


def _connection(row: ConnectionRow) -> EgressConnection:
    return EgressConnection(
        id=row.id,
        purpose=EgressPurpose(row.purpose),
        host=row.host,
        port=row.port,
        started_at=row.started_at,
        ended_at=row.ended_at,
        state=EgressState(row.state),
        bytes_sent=row.bytes_sent,
        bytes_received=row.bytes_received,
        refusal=EgressRefusal(row.refusal) if row.refusal else None,
    )
