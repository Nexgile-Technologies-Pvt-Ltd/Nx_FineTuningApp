"""Shared set-up for the tests. All texts and names are made up."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import URL, create_engine, event, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from nx_engine.core.db import Database
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.evaluation.cases import CaseText, NewCase, Passage
from nx_engine.modules.evaluation.models import Base
from nx_engine.modules.evaluation.sealing import AesSealer
from nx_engine.modules.evaluation.testsets import SessionFactory, TestSets
from nx_engine.testing import new_postgres

LINE = "01900000-0000-7000-8000-000000000011"
KEY = b"k" * 32
MARKER = "XYZZY"
"""Stands in every text of a blind case, so that a test can search for it."""


on_a_server = ExitStack()
"""The databases that a test opened on a server. `conftest.py` deletes them after the test."""


def memory_db() -> SessionFactory:
    """With `NX_TEST_DATABASE=postgres`, it is a new PostgreSQL database, as on a team server."""
    if os.environ.get("NX_TEST_DATABASE") == "postgres":
        address = on_a_server.enter_context(new_postgres())
        return on_a_server.enter_context(file_db(make_url(address)))
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    event.listen(engine, "connect", _with_foreign_keys)
    Base.metadata.create_all(engine)
    return session_factory(engine)


def _with_foreign_keys(connection: Any, _record: object) -> None:
    """As in the app."""
    connection.execute("PRAGMA foreign_keys = ON")


@contextmanager
def file_db(folder: Path | URL) -> Iterator[SessionFactory]:
    """For a test with more than one thread. `memory_db` has one connection for all of them. With
    the address of a PostgreSQL database, the test runs as on a team server."""
    database = Database(folder / "sample.db" if isinstance(folder, Path) else folder)
    Base.metadata.create_all(database.engine)
    try:
        yield database.session
    finally:
        database.engine.dispose()


def session_factory(engine: object) -> SessionFactory:
    @contextmanager
    def session() -> Iterator[Session]:
        with Session(engine, expire_on_commit=False) as db, db.begin():  # type: ignore[arg-type]
            yield db

    return session


def eventually(is_so: Callable[[], object], seconds: float = 120) -> None:
    """Waits for work in another thread. It is patient, because a shared computer of GitHub can need
    more than 20 seconds for what takes 5 here."""
    end = time.monotonic() + seconds
    while not is_so():
        assert time.monotonic() < end, "It did not happen in time."
        time.sleep(0.02)


class Clock:
    """Each look at the clock is one second later."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def make_test_sets(session: SessionFactory | None = None) -> tuple[TestSets, FakeAudit]:
    audit = FakeAudit()
    return TestSets(session or memory_db(), AesSealer(KEY), audit, clock=Clock()), audit


def open_case(number: int, **changes: object) -> NewCase:
    values: dict[str, object] = {
        "text": CaseText(
            question=f"Sample question {number}?",
            reference=f"Sample answer {number}",
            passages=(
                Passage(
                    text=f"Sample passage {number}",
                    document_name=f"Sample guide {number % 5}.pdf",
                    document_id=f"doc-{number % 5}",
                    page=number + 1,
                ),
            ),
        ),
        "slice": ("Motor", "Travel")[number % 2],
    }
    return NewCase(**(values | changes))  # type: ignore[arg-type]


def blind_case(number: int, **changes: object) -> NewCase:
    text = CaseText(
        question=f"{MARKER} hidden question {number}?",
        reference=f"{MARKER} hidden answer {number}",
        passages=(
            Passage(
                text=f"{MARKER} hidden passage {number}",
                document_name="Sample hidden guide.pdf",
                document_id="doc-hidden",
            ),
        ),
        note=f"{MARKER} note",
    )
    return open_case(number, **({"text": text, "blind": True} | changes))
