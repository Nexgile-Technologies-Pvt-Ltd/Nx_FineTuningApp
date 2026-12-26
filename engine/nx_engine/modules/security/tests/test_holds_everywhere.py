"""Nothing under a legal hold is deleted, on any route: #197, ADM-10. With the tables and routes of every
module, and one made-up row in each table that belongs to a project."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from nx_engine import modules
from nx_engine.contracts.security import Actor, ActorKind, Retention, UnderHoldError
from nx_engine.core import db
from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now
from nx_engine.modules.security.identity.rights import API
from nx_engine.modules.security.models import HoldRow
from nx_engine.modules.security.retention import guard
from nx_engine.modules.security.retention.guard import DOCUMENT, PERSON, PROJECT, SPECIAL, WORKING
from nx_engine.modules.security.service import for_workspace
from nx_engine.modules.security.tests.contract_suite import RetentionSuite
from nx_engine.modules.security.tests.one_row_each import SEPARATED, TABLES, Filler, ids_of
from nx_engine.modules.security.tests.team_server import CLAIMS, PAYMENTS

GUARDED = [name for name in SEPARATED if name not in WORKING]
CLASSES = {
    mapper.local_table: mapper.class_
    for package in {"nx_engine.core", *(module.package for module in all_modules())}
    if find_spec(f"{package}.models")
    for mapper in import_module(f"{package}.models").Base.registry.mappers
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(
        settings,
        enable_modules=frozenset(module.name for module in all_modules()),
        disable_modules=frozenset(),
    )


@pytest.fixture
def filled(client: TestClient) -> Filler:
    """Everything belongs to the project PAYMENTS."""
    filler = Filler()
    with db.session() as session:  # waits for its turn, because the engine writes too
        filler.write(session.connection())
    return filler


def hold(
    kind: str, object_id: str, project_id: str | None, ended_at: datetime | None = None
) -> str:
    row = HoldRow(
        id=new_id(), kind=kind, object_id=object_id, object_name="Made up", project_id=project_id,
        why="Case 12", made_at=utc_now(), made_by="Ana", ended_at=ended_at, ended_by=None,
        ended_why=None,
    )  # fmt: skip
    with db.session() as session:
        session.add(row)
    return row.id


def key_of(table: sa.Table, row: dict[str, Any]) -> sa.ColumnElement[bool]:
    return sa.and_(*(column == row[column.name] for column in table.primary_key))


def ways_to_delete(table: sa.Table, row: dict[str, Any]) -> dict[str, Callable[[Session], Any]]:
    """All of them, as the modules write them."""
    ways: dict[str, Callable[[Session], Any]] = {
        "every row": lambda session: session.execute(sa.delete(table)),
        "one row": lambda session: session.execute(sa.delete(table).where(key_of(table, row))),
    }
    kind = CLASSES[table]
    ways["the object"] = lambda session: session.delete(
        session.scalars(sa.select(kind).where(key_of(table, row))).one()
    )
    special = SPECIAL.get(table.name)
    if special and special.gone:
        column, value = special.gone

        def mark(session: Session) -> None:
            found = session.scalars(sa.select(kind).where(key_of(table, row))).one()
            setattr(found, sa.inspect(kind).get_property_by_column(table.c[column]).key, value)

        ways["a mark on the object"] = mark
        ways["a mark"] = lambda session: session.execute(
            sa.update(table).where(key_of(table, row)).values({column: value})
        )
    return ways


def refused(filler: Filler) -> dict[str, list[str]]:
    """For each table, the ways to delete that the guard has stopped. Nothing is deleted in the end."""
    found: dict[str, list[str]] = {}
    for name in GUARDED:
        for way, delete in ways_to_delete(TABLES[name], filler.rows[name]).items():
            try:
                with db.session() as session:
                    delete(session)
                    session.flush()
                    raise InterruptedError
            except UnderHoldError:
                found.setdefault(name, []).append(way)
            except (InterruptedError, sa.exc.DBAPIError):
                """The guard lets it pass. Another table can still need the row."""
    return found


def test_a_hold_protects_every_row_of_the_project_however_somebody_deletes_it(
    filled: Filler,
) -> None:
    assert len(GUARDED) > 80
    assert refused(filled) == {}
    every = {name: list(ways_to_delete(TABLES[name], filled.rows[name])) for name in GUARDED}
    other = hold(PROJECT, CLAIMS, CLAIMS)
    assert refused(filled) == {}, "the hold on another project says nothing here"
    ended = hold(
        PROJECT, PAYMENTS, PAYMENTS, ended_at=utc_now() - guard.WAIT + timedelta(minutes=5)
    )
    assert refused(filled) == every, "the week after its end is not over"
    with db.session() as session:
        session.execute(
            sa.update(HoldRow).where(HoldRow.id == ended).values(ended_at=utc_now() - guard.WAIT)
        )
    assert refused(filled) == {}
    assert other


def test_a_hold_on_a_document_and_on_a_person(client: TestClient, filled: Filler) -> None:
    document = filled.rows["sources_document"]
    hold(DOCUMENT, document["id"], PAYMENTS)
    assert set(refused(filled)) == {"sources_document", "projects_projects"}

    person, version = new_id(), filled.rows["registry_versions"]
    hold(PERSON, person, None)
    assert set(refused(filled)) == {"sources_document", "projects_projects"}
    for_workspace().audit.record(
        "registry.version_changed", "version", version["id"], {},
        actor=Actor(kind=ActorKind.USER, name="Ben Osei", id=person), project_id=PAYMENTS,
    )  # fmt: skip
    assert set(refused(filled)) >= {"sources_document", "projects_projects", "registry_versions"}


def test_a_run_that_never_began_may_go(filled: Filler) -> None:
    hold(PROJECT, PAYMENTS, PAYMENTS)
    runs = TABLES["training_runs"]
    with db.session() as session:
        session.execute(sa.update(runs).values(started_at=None))
    assert "training_runs" not in refused(filled)


def test_every_table_that_may_lose_rows_has_a_reason() -> None:
    assert sorted(WORKING) == sorted(set(WORKING) & set(SEPARATED)), "a name that no table has"
    assert not set(WORKING) & set(SPECIAL)
    assert all(len(why) > 20 for why in WORKING.values())
    for name, special in SPECIAL.items():
        columns = {*([special.gone[0]] if special.gone else []), *filter(None, [special.begun])}
        assert columns <= set(TABLES[name].c.keys()), name


def test_no_module_deletes_without_a_session() -> None:
    """The guard stands in front of the sessions. So nobody may go around them."""
    around = re.compile(
        r"DELETE\s+FROM|TRUNCATE\s|DROP\s+TABLE|\.engine\.(begin|connect|raw_connection)\("
    )
    folder = Path(modules.__file__ or "").parent
    found = [
        f"{path.relative_to(folder)}:{number}"
        for path in folder.rglob("*.py")
        if not {"tests", "migrations", "security"} & set(path.relative_to(folder).parts)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if around.search(line)
    ]
    assert found == []


class TestRetention(RetentionSuite):
    @pytest.fixture
    def retention(self, client: TestClient) -> Retention:
        return for_workspace().retention

    @pytest.fixture
    def hold(self) -> Callable[[str, str], None]:
        def put(object_id: str, project_id: str) -> None:
            hold(PROJECT if object_id == project_id else DOCUMENT, object_id, project_id)

        return put


# -- the routes ----------------------------------------------------------------------------------------- #


def counts() -> dict[str, int]:
    """In one question, because PostgreSQL needs a moment for each."""
    each = [
        sa.select(sa.literal(name), sa.func.count()).select_from(TABLES[name]) for name in SEPARATED
    ]
    with db.read_session() as session:
        return {name: number for name, number in session.execute(sa.union_all(*each))}


@pytest.mark.timeout(400)  # hundreds of routes, and GitHub is slow with PostgreSQL
def test_no_route_deletes_anything_of_a_project_under_a_hold(
    client: TestClient, filled: Filler
) -> None:
    """Every route that changes something, with the IDs of the made-up rows."""
    hold(PROJECT, PAYMENTS, PAYMENTS)
    ids = ids_of(filled.rows)
    app: Any = client.app
    problems, stopped, before = [], 0, counts()
    for path, methods in app.openapi()["paths"].items():
        for method in {"delete", "post", "put", "patch"} & set(methods):
            if path.startswith((f"{API}core/", f"{API}security/")):
                continue
            asked = re.sub(r"\{(\w+)\}", lambda name: ids.get(name[1], PAYMENTS), path)
            answer = client.request(method, asked, json={} if method != "delete" else None)
            after = counts()
            gone = {
                it: before[it] - after[it]
                for it in before
                if after[it] < before[it] and it not in WORKING
            }
            if gone:
                problems.append(f"{answer.status_code} {method} {path}: {gone}")
            stopped += "security.under_hold_so_not_allowed" in answer.text
            before = after
    assert not problems, "\n".join(problems)
    assert stopped
