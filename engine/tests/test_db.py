"""The database: turns between writers, blocks inside blocks, full disks and lists."""

import asyncio
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import sqlalchemy as sa
from nx_engine.contracts.hello import Hello
from nx_engine.core import db, registry
from nx_engine.core.db import Database
from nx_engine.core.disks import DiskFullError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.hello.models import GreetingRow
from nx_engine.testing import only_on_sqlite


def row(name: str = "Ada") -> GreetingRow:
    return GreetingRow(id=new_id(), name=name, message="Hello.", created_at=utc_now())


def names(database: Database) -> list[str]:
    with database.read_session() as session:
        return list(session.scalars(sa.select(GreetingRow.name).order_by(GreetingRow.id)))


def test_a_block_that_raises_saves_nothing(workspace: Database) -> None:
    with pytest.raises(RuntimeError), workspace.session() as session:
        session.add(row())
        session.flush()
        raise RuntimeError
    assert names(workspace) == []


def test_a_service_called_inside_a_block_is_saved_together_with_it(workspace: Database) -> None:
    hello = registry.get(Hello)
    with pytest.raises(RuntimeError), workspace.session() as session:
        session.add(row("outer"))
        greeting = hello.greet("inner")
        assert hello.get_greeting(greeting.id) == greeting  # sees what is not saved yet
        raise RuntimeError
    assert names(workspace) == []
    with workspace.session() as session:
        session.add(row("outer"))
        hello.greet("inner")
    assert sorted(names(workspace)) == ["inner", "outer"]


def test_an_inner_block_can_fail_alone(workspace: Database) -> None:
    with workspace.session() as session:
        session.add(row("outer"))
        with pytest.raises(RuntimeError), workspace.session() as inner:
            inner.add(row("inner"))
            raise RuntimeError
    assert names(workspace) == ["outer"]


def test_writers_take_turns_in_the_order_they_asked(workspace: Database) -> None:
    order: list[int] = []
    threads = []

    def write(number: int) -> None:
        with workspace.session() as session:
            order.append(number)
            session.add(row(str(number)))

    with workspace.session():
        for number in range(20):
            thread = threading.Thread(target=write, args=(number,))
            thread.start()
            threads.append(thread)
            while len(workspace._queue._waiting) <= number:
                time.sleep(0.001)
    for thread in threads:
        thread.join()
    assert order == list(range(20))
    assert len(names(workspace)) == 20


def test_a_writer_that_waits_too_long_gets_a_clear_error(
    workspace: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db, "WAIT_FOR_TURN", 0.05)
    errors: list[Exception] = []

    def write() -> None:
        try:
            with workspace.session():
                pass
        except db.DatabaseBusyError as error:
            errors.append(error)

    with workspace.session():
        thread = threading.Thread(target=write)
        thread.start()
        thread.join()
    assert len(errors) == 1
    with workspace.session() as session:  # the queue still works
        session.add(row())


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_a_refused_row_is_the_same_error_on_both_databases(
    kind: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """The modules catch `IntegrityError`, and go on with the row that was faster."""
    source: Path | sa.URL = tmp_path / "test.db"
    if kind == "postgres":
        source = sa.make_url(request.getfixturevalue("empty_postgres"))
    database, tables = Database(source), sa.MetaData()
    parents = sa.Table("parents", tables, sa.Column("id", sa.Integer, primary_key=True))
    parent: sa.Column[int] = sa.Column("parent", sa.ForeignKey(parents.c.id), nullable=False)
    positive = sa.CheckConstraint("number > 0", name="positive")
    children = sa.Table("children", tables, parent, sa.Column("number", sa.Integer), positive)
    tables.create_all(database.engine)
    with database.session() as session:
        session.execute(parents.insert().values(id=1))
    for refused in (
        parents.insert().values(id=1),  # there already
        children.insert().values(parent=2, number=1),  # points to nothing
        children.insert().values(parent=None, number=1),  # lacks a value
        children.insert().values(parent=1, number=0),  # breaks a rule
    ):
        with pytest.raises(sa.exc.IntegrityError), database.session() as session:
            session.execute(refused)
    with pytest.raises(sa.exc.DBAPIError) as other, database.session() as session:
        session.execute(sa.text("SELECT something FROM nowhere"))
    assert not isinstance(other.value, sa.exc.IntegrityError)
    with database.session() as session:
        session.execute(children.insert().values(parent=1, number=1))
    database.close()


def test_one_writer_at_a_time_on_postgresql_too(empty_postgres: str) -> None:
    """Many services read a row, decide, and write it back. On SQLite nobody comes between, so also not here."""
    # Two of them, as the engine and a job in a process of its own.
    both = [Database(sa.make_url(empty_postgres)) for _ in range(2)]
    table = sa.Table("counts", sa.MetaData(), sa.Column("name", sa.Text, primary_key=True))
    table.append_column(sa.Column("number", sa.Integer))
    table.create(both[0].engine)

    def count(turn: int) -> None:
        with both[turn % 2].session() as session:
            found = session.scalar(sa.select(table.c.number))
            time.sleep(0.002)
            if found is None:
                session.execute(table.insert().values(name="all", number=1))
            else:
                session.execute(table.update().values(number=found + 1))

    with ThreadPoolExecutor(12) as pool:
        list(pool.map(count, range(60)))
    with both[0].read_session() as session:
        assert session.scalar(sa.select(table.c.number)) == 60
    for database in both:
        database.close()


def test_a_writer_that_waits_too_long_on_postgresql_gets_the_same_error(
    empty_postgres: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, job = (Database(sa.make_url(empty_postgres)) for _ in range(2))
    monkeypatch.setattr(db, "WAIT_FOR_TURN", 0.2)
    with engine.session():
        with pytest.raises(db.DatabaseBusyError), job.session():
            pass
        with job.read_session() as session:  # reading waits for nobody
            assert session.scalar(sa.select(1)) == 1
    with job.session() as session:
        assert session.scalar(sa.select(1)) == 1
    engine.close()
    job.close()


def test_reading_goes_on_while_somebody_writes(workspace: Database) -> None:
    with workspace.session() as session:
        session.add(row())
        session.flush()
        seen: list[list[str]] = []
        thread = threading.Thread(target=lambda: seen.append(names(workspace)))
        thread.start()
        thread.join(10)
    assert seen == [[]]


def test_two_tasks_never_share_a_block(workspace: Database) -> None:
    async def first(inside: asyncio.Event, done: asyncio.Event) -> None:
        with workspace.session():
            inside.set()
            await done.wait()

    async def both() -> None:
        inside, done = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(first(inside, done))
        await inside.wait()
        with pytest.raises(RuntimeError, match="await"), workspace.session():
            pass
        done.set()
        await task

    asyncio.run(both())


@pytest.fixture
def full_disk(workspace: Database) -> Iterator[Database]:
    """SQLite gives the same error at its own page limit as on a full disk, and so on every system."""

    def limit(connection: object, _record: object, _proxy: object) -> None:
        cursor = connection.cursor()  # type: ignore[attr-defined]
        pages = cursor.execute("PRAGMA page_count").fetchone()[0]
        cursor.execute(f"PRAGMA max_page_count = {pages + 5}")

    sa.event.listen(workspace.engine, "checkout", limit)
    yield workspace
    sa.event.remove(workspace.engine, "checkout", limit)


@only_on_sqlite
def test_a_full_disk_undoes_the_write_and_reading_goes_on(full_disk: Database) -> None:
    with full_disk.session() as session:
        session.add(row("before"))
    with pytest.raises(DiskFullError) as error, full_disk.session() as session:
        session.add(row("x" * 500_000))
    assert error.value.code == "core.disk_full"
    assert "are needed" in error.value.detail
    assert names(full_disk) == ["before"]
    with full_disk.session() as session:
        session.add(row("after"))
    assert names(full_disk) == ["before", "after"]


@only_on_sqlite
def test_a_log_that_cannot_shrink_is_reported(
    workspace: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, client
) -> None:
    # The migrations of all modules have left a log of their own. SQLite would write into it again from its start.
    with workspace.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    monkeypatch.setattr(db, "WAL_WARNING", workspace.wal_bytes() + 1_000_000)
    assert client.get("/api/v1/core/storage").json()["warnings"] == []
    with workspace.read_session() as reader:
        reader.scalars(sa.select(GreetingRow.name)).all()
        for _ in range(4):
            with workspace.session() as session:
                session.add_all([row("x" * 1000) for _ in range(300)])
        storage = client.get("/api/v1/core/storage").json()
    assert "write-ahead log has grown" in caplog.text
    assert int(storage["log_bytes"]) > 1_000_000
    assert "write-ahead log has grown" in storage["warnings"][0]
    assert workspace.longest_read() == 0


def test_a_locked_database_gives_a_clear_error(tmp_path: Path) -> None:
    import sqlite3

    monkey = Database(tmp_path / "locked.db")
    sa.event.listen(
        monkey.engine, "checkout", lambda c, _r, _p: c.execute("PRAGMA busy_timeout = 50")
    )
    with monkey.read_session() as session:
        session.execute(sa.text("SELECT 1"))
    other = sqlite3.connect(tmp_path / "locked.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(db.DatabaseBusyError), monkey.session():
        pass
    other.close()
    monkey.close()
