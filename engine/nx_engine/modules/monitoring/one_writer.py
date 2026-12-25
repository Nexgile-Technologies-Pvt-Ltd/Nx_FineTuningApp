"""One write at a time, also on the PostgreSQL database of a team server.

On SQLite only one thread writes at a time, in the whole app. The parts of this module read a row,
decide, and write it back, and count on that. On PostgreSQL two threads can do this at once, for
example the clock and a person, or two looks that raise the same alert. The lock here ends by
itself with the transaction, and PostgreSQL finds two that wait for each other.
https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.modules.monitoring.ports import OpenSession

#: Any number that no other part of the app takes. `core/server.py` has 0x6E78_0001 and _0002.
_LOCK = 0x6E78_E018


def one_writer(open_session: OpenSession) -> OpenSession:
    @contextmanager
    def session() -> Iterator[Session]:
        with open_session() as opened:
            if opened.get_bind().dialect.name == "postgresql":
                opened.execute(select(func.pg_advisory_xact_lock(_LOCK)))
            yield opened

    return session
