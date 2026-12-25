"""Two threads write at the same time, on the PostgreSQL database of a team server."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import make_url, select

from nx_engine.contracts.monitoring import AlertKind
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.models import AlertRow, Base
from nx_engine.modules.monitoring.one_writer import one_writer

AT_ONCE = 8


@pytest.fixture
def server(empty_postgres: str) -> Iterator[Database]:
    database = Database(make_url(empty_postgres))
    Base.metadata.create_all(database.engine)
    yield database
    database.close()


def test_the_same_problem_at_the_same_moment_is_one_alert(server: Database) -> None:
    alerts = Alerts(
        session=one_writer(server.session),
        read_session=server.read_session,
        audit=FakeAudit(),
        publish=lambda topic, data: None,
        clock=utc_now,
    )
    together = threading.Barrier(AT_ONCE)

    def raise_it(_: int) -> None:
        together.wait()
        alerts.raise_alert(
            Problem(
                kind=AlertKind.NOT_RUN,
                title="Sample: it did not run",
                detail="Sample",
                next_step="Sample",
                line_id="sample-line",
            )
        )

    with ThreadPoolExecutor(AT_ONCE) as pool:
        list(pool.map(raise_it, range(AT_ONCE)))
    with server.read_session() as session:
        [row] = session.scalars(select(AlertRow)).all()
    assert row.count == AT_ONCE


def test_a_block_inside_a_block_does_not_wait_for_itself(server: Database) -> None:
    session = one_writer(server.session)
    with session() as outer, session() as inner:
        assert inner is outer
