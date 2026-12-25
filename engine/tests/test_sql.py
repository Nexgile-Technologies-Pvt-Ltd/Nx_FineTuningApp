"""The functions that stand for one thing in SQLite and in PostgreSQL."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from nx_engine.core import db, sql
from nx_engine.core.db import Database, UtcDateTime, metadata_for

AT = datetime(2026, 12, 25, 13, 30, 15, 250_000, tzinfo=UTC)
METADATA = metadata_for("test")
ROWS = sa.Table(
    "test_rows",
    METADATA,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("at", UtcDateTime()),
    sa.Column("names", sa.JSON),
    sa.Column("counts", sa.JSON),
)


@pytest.fixture(params=["sqlite", "postgres"], autouse=True)
def session(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[sa.orm.Session]:
    source: Path | sa.URL = tmp_path / "test.db"
    if request.param == "postgres":
        source = sa.make_url(request.getfixturevalue("empty_postgres"))
    opened = Database(source)
    METADATA.create_all(opened.engine)
    db.use(opened)
    with db.session() as session:
        rows = [
            {"id": 1, "at": AT, "names": ["en", "de"], "counts": {"name": 2, "phone": 1}},
            {"id": 2, "at": AT + timedelta(minutes=29), "names": ["de"], "counts": {"name": 3}},
            {"id": 3, "at": AT + timedelta(minutes=30), "names": [], "counts": {}},
        ]
        session.execute(sql.insert(ROWS), rows)
        yield session
    db.use(None)
    opened.close()


def test_hours_can_be_grouped_and_saved(session: sa.orm.Session) -> None:
    hour = sql.start_of_hour(ROWS.c.at)
    found = session.execute(sa.select(hour, sa.func.count()).group_by(hour).order_by(hour))
    first = datetime(2026, 12, 25, 13, tzinfo=UTC)
    assert [tuple(row) for row in found] == [(first, 2), (first + timedelta(hours=1), 1)]
    new = sa.select(sa.literal(9), hour).where(ROWS.c.id == 1)
    session.execute(sql.insert(ROWS).from_select(["id", "at"], new))
    assert session.scalar(sa.select(ROWS.c.at).where(ROWS.c.id == 9)) == first


def test_a_moment_in_seconds(session: sa.orm.Session) -> None:
    seconds = session.scalar(sa.select(sql.epoch(ROWS.c.at)).where(ROWS.c.id == 1))
    assert seconds == pytest.approx(AT.timestamp(), abs=0.002)


def test_the_larger_one_of_two_values(session: sa.orm.Session) -> None:
    found = session.scalars(sa.select(sql.larger(ROWS.c.id, 2)).order_by(ROWS.c.id))
    assert found.all() == [2, 2, 3]


def test_rows_with_a_text_in_their_list(session: sa.orm.Session) -> None:
    each = sql.items(ROWS.c.names)
    has = sa.exists().select_from(each).where(each.c.value == "en")
    assert session.scalars(sa.select(ROWS.c.id).where(has)).all() == [1]
    count = sa.select(each.c.value, sa.func.count()).select_from(ROWS).join(each, sa.true())
    found = session.execute(count.group_by(each.c.value).order_by(each.c.value))
    assert [tuple(row) for row in found] == [("de", 2), ("en", 1)]


def test_numbers_by_name(session: sa.orm.Session) -> None:
    each = sql.pairs(ROWS.c.counts)
    total = sa.func.sum(each.c.value), sa.func.count()
    count = sa.select(each.c.key, *total).select_from(ROWS).join(each, sa.true())
    found = session.execute(count.group_by(each.c.key).order_by(each.c.key))
    assert [tuple(row) for row in found] == [("name", 5, 2), ("phone", 1, 1)]
    has = sa.exists().select_from(each).where(each.c.key == "phone")
    assert session.scalars(sa.select(ROWS.c.id).where(has)).all() == [1]
