"""Each project's data is separate in the database (#191, NFR-4). Needs PostgreSQL."""

from __future__ import annotations

import itertools
import json
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nx_engine.contracts.security import THE_APP
from nx_engine.core import db, host, jobs
from nx_engine.core import events as core_events
from nx_engine.core.db import Database
from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings
from nx_engine.modules.security.identity import events, job_caller, tables, who
from nx_engine.modules.security.identity.rights import (
    API,
    EVERYWHERE,
    NOWHERE,
    Reach,
    needs,
    written_down,
)
from nx_engine.modules.security.identity.roles import Grant, Role
from nx_engine.modules.security.identity.separation import (
    NotInYourProjectsError,
    NotSeparatedError,
    set_up,
    state,
    tables_of,
    whole_server,
)
from nx_engine.modules.security.identity.tables import NoRuleError, TableRule, read, rules
from nx_engine.modules.security.tests import slow_job as slow_job
from nx_engine.modules.security.tests.team_server import (
    CLAIMS,
    PAYMENTS,
    TeamServer,
    as_server,
    running,
    with_a_user_of_its_own,
)

TABLES = tables_of(all_modules())
RULES = {it.table: it for it in rules(TABLES)}
SEPARATED = sorted(name for name, rule in RULES.items() if rule.shared is None)
THEIRS = {*SEPARATED, "datasets_passage"}
"""Whose content no route shows. Passages have no rule, but are found only through a row."""
MARK = "belongs-to-payments"
REAL = {("registry_keys", "state"): "trusted"}
"""Where a made-up text would stop a route before it shows anything."""


# -- which table belongs to a project --------------------------------------------------------------- #


def test_a_new_table_without_a_rule_is_found() -> None:
    def rule(*columns: sa.Column[Any], **more: Any) -> TableRule:
        metadata = sa.MetaData()
        sa.Table(
            "security_things",
            metadata,
            sa.Column("id", sa.String, primary_key=True),
            *columns,
            **more,
        )
        sa.Table(
            "security_lines",
            metadata,
            sa.Column("project_id", sa.String),
            sa.Column("id", sa.String),
        )
        return next(it for it in rules(metadata.tables) if it.table == "security_things")

    with pytest.raises(NoRuleError, match="does not say to which project"):
        rule()
    with pytest.raises(NoRuleError, match="says nothing that"):
        rule(info={"projects": "ask me later"})
    with pytest.raises(NoRuleError, match="say why"):
        rule(info={"projects": "shared: yes"})
    with pytest.raises(NoRuleError, match="there is no line_id"):
        rule(info={"projects": "line_id in security_lines.id"})
    assert rule(sa.Column("project_id", sa.String)) == read("security_things", "project_id")
    line: sa.Column[Any] = sa.Column("line_id", sa.ForeignKey("security_lines.id"), nullable=False)
    assert rule(line) == read("security_things", "line_id in security_lines.id")
    assert rule(info={"projects": "shared: prices are for everybody"}).shared


# -- one row of another project in every table ----------------------------------------------------- #


class Filler:
    """Writes one row into every table that belongs to the project PAYMENTS."""

    def __init__(self, reach: str = PAYMENTS) -> None:
        self.rows: dict[str, dict[str, Any]] = {"projects_projects": {"id": reach}}
        self.project = reach

    def value(self, table: str, column: str) -> Any:
        """What another row has to say to belong to the row of this table."""
        return self.row(table)[column]

    def row(self, name: str) -> dict[str, Any]:
        done = self.rows.get(name)
        if done is not None and len(done) > 1:
            return done
        table, rule = TABLES[name], RULES[name]
        row = self.rows.setdefault(name, {})
        for column in table.columns:
            if column.name in row:
                continue
            row[column.name] = REAL.get((name, column.name)) or self._made_up(name, column)
        for column in table.columns:
            for key in column.foreign_keys:
                parent = key.column.table.name
                row[column.name] = None if parent == name else self.value(parent, key.column.name)
        if rule.ways:
            way = rule.ways[0]
            row[way.column] = self.value(way.table, str(way.key)) if way.table else self.project
            if way.kind:
                row[way.kind] = way.value
        return row

    def _made_up(self, table: str, column: sa.Column[Any]) -> Any:
        kind = column.type
        mark = MARK if table in THEIRS else "for-everybody"
        if column.name == "project_id":
            return self.project
        if isinstance(kind, sa.String):
            length = kind.length or 1000
            if column.name.endswith("_id") or column.name == "id" or length == 36:
                return new_id()
            return (mark + column.name)[:length]
        if isinstance(kind, sa.Boolean):
            return False
        if isinstance(kind, sa.Integer):
            return 77
        if isinstance(kind, sa.Numeric | sa.Float):
            return 7
        if isinstance(kind, sa.LargeBinary):
            return b"payments"
        if isinstance(kind, sa.JSON):
            return {"note": mark}
        return datetime(2026, 12, 1, tzinfo=UTC)

    def write(self, connection: sa.Connection) -> None:
        for name in SEPARATED:
            self.row(name)
        written: set[str] = set()

        def add(name: str) -> None:
            if name in written:
                return
            written.add(name)
            for column in TABLES[name].columns:
                for key in column.foreign_keys:
                    add(key.column.table.name)
            connection.execute(sa.insert(TABLES[name]).values(**self.rows[name]))

        for name in list(self.rows):
            # Some modules refuse changes with a trigger, for example in a frozen dataset.
            connection.exec_driver_sql(f"ALTER TABLE {name} DISABLE TRIGGER USER")
            add(name)


@pytest.fixture
def database(empty_postgres: str) -> Iterator[Database]:
    opened = Database(sa.make_url(with_a_user_of_its_own(empty_postgres)))
    opened.migrate(all_modules())
    set_up(opened, all_modules())
    yield opened
    opened.close()


def acting_in(*projects: str) -> Any:
    caller = TeamServer.caller("ben", ())
    return who.acting(replace(caller, reach=Reach(frozenset(projects))))


def counts(database: Database) -> dict[str, int]:
    with database.engine.begin() as connection:
        return {
            name: connection.scalar(sa.select(sa.func.count()).select_from(TABLES[name])) or 0
            for name in SEPARATED
        }


def test_no_table_shows_the_rows_of_another_project(database: Database) -> None:
    with database.engine.begin() as connection:
        Filler().write(connection)
    assert set(counts(database).values()) == {1}
    with acting_in(PAYMENTS):
        assert {it: found for it, found in counts(database).items() if found != 1} == {}
    with acting_in(CLAIMS, PAYMENTS):
        assert set(counts(database).values()) == {1}
    with acting_in(CLAIMS):
        assert {it: found for it, found in counts(database).items() if found != 0} == {}
    with acting_in():
        assert set(counts(database).values()) == {0}


def test_nothing_of_another_project_can_be_changed(database: Database) -> None:
    with database.engine.begin() as connection:
        Filler().write(connection)
    with acting_in(CLAIMS):
        for name in SEPARATED:
            table = TABLES[name]
            column = next(iter(table.columns))
            with database.engine.begin() as connection:
                changed = connection.execute(sa.update(table).values({column.name: column}))
                gone = connection.execute(sa.delete(table))
            assert (changed.rowcount, gone.rowcount) == (0, 0), name
    assert set(counts(database).values()) == {1}


def test_nothing_can_be_put_into_another_project(database: Database) -> None:
    project = TABLES["projects_projects"]
    line = TABLES["projects_lines"]
    filler = Filler()
    filler.row("projects_lines")
    with database.engine.begin() as connection:
        connection.execute(sa.insert(project).values(**filler.rows["projects_projects"]))
    with acting_in(CLAIMS):
        with pytest.raises(NotInYourProjectsError), database.engine.begin() as connection:
            connection.execute(sa.insert(line).values(**filler.rows["projects_lines"]))
        with pytest.raises(NotInYourProjectsError), database.session() as session:
            session.execute(sa.insert(line).values(**filler.rows["projects_lines"]))
    with acting_in(PAYMENTS):
        with database.session() as session:
            session.execute(sa.insert(line).values(**filler.rows["projects_lines"]))
        with pytest.raises(NotInYourProjectsError), database.session() as session:
            session.execute(sa.update(line).values(project_id=CLAIMS))  # nor moved there


def test_a_connection_that_says_nothing_sees_nothing(database: Database) -> None:
    with database.engine.begin() as connection:
        Filler().write(connection)
        connection.exec_driver_sql("RESET nx.projects")
        assert connection.scalar(sa.select(sa.func.count()).select_from(TABLES["core_jobs"])) == 0


def test_a_table_without_a_rule_is_hidden_and_the_server_starts(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with database.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE x_new (id text)")
        connection.exec_driver_sql("INSERT INTO x_new VALUES ('1')")
    without = {name: text for name, text in tables.KNOWN.items() if name != "core_server"}
    monkeypatch.setattr(tables, "KNOWN", without)
    set_up(database, all_modules())
    for name in ("x_new", "core_server"):
        with acting_in(CLAIMS), database.engine.begin() as connection:
            assert connection.exec_driver_sql(f"SELECT count(*) FROM {name}").scalar() == 0


def test_a_module_that_is_switched_off_has_no_tables(empty_postgres: str) -> None:
    modules = [it for it in all_modules() if it.name in {"security", "catalogue", "pricing"}]
    opened = Database(sa.make_url(with_a_user_of_its_own(empty_postgres)))
    opened.migrate(modules)
    set_up(opened, all_modules())
    with acting_in(CLAIMS), opened.engine.begin() as connection:
        assert not connection.exec_driver_sql("SELECT count(*) FROM catalogue_rules").scalar()
    opened.migrate(all_modules())
    set_up(opened, all_modules())  # now with the tables of the others
    opened.close()


def test_a_number_from_all_projects(database: Database) -> None:
    with database.engine.begin() as connection:
        Filler().write(connection)
    query = sa.select(sa.func.count()).select_from(TABLES["core_jobs"])
    with acting_in(CLAIMS):
        with whole_server(), database.read_session() as session:
            assert session.scalar(query) == 1
        with database.session() as session:
            assert session.scalar(query) == 0
            with whole_server(session):
                assert session.scalar(query) == 1
            assert session.scalar(query) == 0
            with pytest.raises(KeyError), whole_server(session):
                raise KeyError
            assert session.scalar(query) == 0


# -- the rules themselves ---------------------------------------------------------------------------- #


def test_the_rules_are_put_right_at_each_start(database: Database) -> None:
    before = state(database)
    assert before["separated"] >= len(SEPARATED)
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP POLICY nx_projects_read ON core_jobs")
        connection.exec_driver_sql("ALTER TABLE cost_entries NO FORCE ROW LEVEL SECURITY")
        connection.exec_driver_sql("ALTER TABLE projects_lines DISABLE ROW LEVEL SECURITY")
        connection.exec_driver_sql("CREATE TABLE from_an_older_version (id text)")
        connection.exec_driver_sql("INSERT INTO from_an_older_version VALUES ('x')")
        Filler().write(connection)
    set_up(database, all_modules())
    with acting_in(CLAIMS):
        assert set(counts(database).values()) == {0}
        with database.engine.begin() as connection:
            old = connection.exec_driver_sql("SELECT count(*) FROM from_an_older_version").scalar()
            assert old == 0


def test_a_powerful_user_of_the_database_is_refused(empty_postgres: str) -> None:
    opened = Database(sa.make_url(empty_postgres))
    try:
        with pytest.raises(NotSeparatedError, match="sees every project"):
            set_up(opened, all_modules())
    finally:
        opened.close()


def test_the_server_does_not_start_with_a_file(workspace: Database) -> None:
    if workspace.file is None:
        pytest.skip("not run: this workspace is in PostgreSQL")
    with pytest.raises(NotSeparatedError, match="needs PostgreSQL"):
        set_up(workspace, all_modules())


# -- every route -------------------------------------------------------------------------------------- #


@pytest.fixture
def server(
    settings: Settings, empty_postgres: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TeamServer]:
    settings = replace(
        settings,
        database_url=empty_postgres,
        enable_modules=frozenset(module.name for module in all_modules()),
        disable_modules=frozenset(),
    )
    # `fit`, `router` and `training` ask for the file of the database, which PostgreSQL has not
    # (#6, #14, #19). This is what they need.
    folder = property(lambda _: host.workspace().folder / "workspace.db")
    monkeypatch.setattr(Database, "path", folder)
    with running(as_server(settings, monkeypatch), monkeypatch) as opened:
        yield opened


NOT_ON_POSTGRESQL_YET = {f"{API}curation/privacy/summary": "#10: it adds up JSON"}
"""Routes that fail on PostgreSQL, whoever asks. Their owners know."""


def _ids(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """The ID of the other project's object for each name in the path of a route."""
    found: dict[str, str] = {}
    for table, row in rows.items():
        name = table.partition("_")[2].removesuffix("s")
        for column in ("id", f"{name}_id"):
            if isinstance(row.get(column), str):
                found.setdefault(f"{name}_id", row[column])
    return found


def test_no_route_shows_anything_of_another_project(server: TeamServer) -> None:
    """Every route that reads, by somebody with all roles in one project, with the IDs of another."""
    filler = Filler()
    with db.current().engine.begin() as connection:
        filler.write(connection)
    ids = _ids(filler.rows)
    texts = {True: set[str](), False: set[str]()}
    for table, row in filler.rows.items():
        texts[table in THEIRS] |= {
            it for it in row.values() if isinstance(it, str) and re.fullmatch(r"[0-9a-f-]{36}", it)
        }
    theirs = texts[True] - texts[False]
    server.add("ben", *((role, CLAIMS) for role in Role))
    app: Any = server.client.app
    problems = []
    for method, path, need in needs(app.openapi()["paths"], written_down()):
        if method != "GET" or need is None or need.everywhere or need.desktop_only:
            continue
        if path in {f"{API}core/events"} or path.startswith(f"{API}security/sign-in"):
            continue
        fields = app.openapi()["paths"][path]["get"].get("parameters", [])
        query = {
            it["name"]: PAYMENTS if it["name"] == "project_id" else ids.get(it["name"], new_id())
            for it in fields
            if it["in"] == "query" and it["name"].endswith("_id")
        }
        asked = re.sub(r"\{(\w+)\}", lambda name: ids.get(name[1], PAYMENTS), path)
        for more in (
            query,
            {
                it["name"]: query[it["name"]]
                for it in fields
                if it.get("required") and it["name"] in query
            },
        ):
            answer = server.ask("ben", "GET", asked, params=more)
            text = answer.text
            for known in (*re.findall(r"[0-9a-f-]{36}", asked), *more.values()):
                text = text.replace(known, "")
            shown = sorted(it for it in theirs if it in text)
            failed = answer.status_code >= 500 and path not in NOT_ON_POSTGRESQL_YET
            if MARK in text or shown or failed:
                problems.append(f"{answer.status_code} {asked} {more}: {text[:300]}")
    assert not problems, "\n".join(problems)


def test_live_events_of_other_projects_do_not_arrive(server: TeamServer) -> None:
    filler = Filler()
    with db.current().engine.begin() as connection:
        filler.write(connection)
    their_line = filler.rows["projects_lines"]["id"]
    their_job = filler.rows["core_jobs"]["id"]
    our_job = jobs.submit("security.wait_for_test", {"until": "/"}, CLAIMS)
    ours = events.OnlyOurs()

    def arrives(topic: str, data: dict[str, Any]) -> bool:
        text = f"id: 7\nevent: {topic}\ndata: {json.dumps(data)}\n\n".encode()
        kept = ours(text)
        assert kept in {text, b"id: 7\n\n"}
        return kept == text

    with acting_in(CLAIMS):
        assert arrives("events.connected", {})
        assert arrives("sources.synced", {"project_id": CLAIMS})
        assert not arrives("sources.synced", {"project_id": PAYMENTS})
        assert arrives("projects.changed", {"project_id": None})
        assert arrives("jobs.progress", {"id": our_job, "done": 1})
        assert not arrives("jobs.progress", {"id": their_job, "done": 1})
        assert not arrives("fit.verdict_decided", {"line_id": their_line})
        assert not arrives("x.nobody_knows_whose", {"thing_id": new_id()})
    with who.acting(replace(TeamServer.caller("ana", ()), reach=EVERYWHERE)):
        assert arrives("x.nobody_knows_whose", {"thing_id": new_id()})
        assert arrives("jobs.progress", {"id": their_job, "done": 1})


def test_the_stream_of_events_goes_through_the_gate(server: TeamServer) -> None:
    """Asks as somebody who came back, so that the answer has something to say at once."""
    server.add("ben", (Role.VIEWER, CLAIMS))
    before = core_events.hub().newest
    for project in (PAYMENTS, CLAIMS):
        core_events.publish("sources.synced", {"project_id": project})
    until = time.monotonic() + 10
    while core_events.hub().newest < before + 2 and time.monotonic() < until:
        time.sleep(0.02)
    token = {"authorization": "Bearer ben", "last-event-id": str(before)}
    with server.client.stream("GET", events.PATH, headers=token) as answer:
        first, second = itertools.islice(answer.iter_text(), 2)
    assert first == f"id: {before + 1}\n\n"
    assert CLAIMS in second


def test_a_job_reaches_what_whoever_started_it_reaches(server: TeamServer) -> None:
    fillers = Filler(), Filler(CLAIMS)
    with db.current().engine.begin() as connection:
        for filler in fillers:
            for name in ("projects_projects", "projects_lines"):
                filler.row(name)
                filler.rows[name]["name_key"] = filler.project
                connection.execute(sa.insert(TABLES[name]).values(**filler.rows[name]))

    def reached(project_id: str | None) -> Any:
        return jobs.wait(jobs.submit("security.look_around", {}, project_id)).result

    ours = {"who": "Ben", "projects": [CLAIMS]}
    with acting_in(CLAIMS):
        assert reached(CLAIMS) == ours
        assert reached(None) == ours
        with pytest.raises(NotInYourProjectsError):
            reached(PAYMENTS)
    with acting_in(CLAIMS, PAYMENTS):
        theirs = jobs.submit("security.look_around", {}, PAYMENTS)
        assert jobs.wait(theirs).result == {"who": "Ben", "projects": [CLAIMS, PAYMENTS]}
    with acting_in(CLAIMS), pytest.raises(jobs.JobNotFoundError):
        jobs.get(theirs)
    assert reached(PAYMENTS) == {"who": THE_APP.name, "projects": [CLAIMS, PAYMENTS]}


def test_a_job_acts_in_the_name_of_whoever_started_it() -> None:
    grants = [Grant(Role.BUILDER, CLAIMS), Grant(Role.VIEWER, PAYMENTS)]
    ana = replace(TeamServer.caller("ana", grants), reach=Reach(frozenset({CLAIMS, PAYMENTS})))
    with who.acting(ana):
        text = job_caller.read()
    assert "session" not in str(text)
    with job_caller.act_as(text):
        assert who.current() == ana.actor
        assert who.reach() == ana.reach
        assert who.rights() == ana_rights(ana)
        with job_caller.act_as(text, PAYMENTS):
            assert who.reach() == Reach(frozenset({PAYMENTS}))
    with who.acting(replace(ana, reach=EVERYWHERE)):
        text = job_caller.read()
    with job_caller.act_as(text):
        assert who.reach().everywhere
    with job_caller.act_as(None):
        assert who.current() == THE_APP
        assert who.reach().everywhere


def ana_rights(ana: who.Caller) -> Any:
    with who.acting(ana):
        return who.rights()


def test_reach_is_what_the_transaction_says(database: Database) -> None:
    def said() -> Any:
        with database.engine.begin() as connection:
            return connection.exec_driver_sql(
                "SELECT current_setting('nx.projects', true)"
            ).scalar()

    assert who.reach() == EVERYWHERE
    assert said() == "*"
    with who.reaching(NOWHERE):
        assert said() == "*"  # nobody is acting, so it is the server itself
    with acting_in(PAYMENTS, CLAIMS):
        assert said() == f"{CLAIMS},{PAYMENTS}"
    with acting_in("x'; DROP TABLE core_jobs; --"), pytest.raises(ValueError, match="character"):
        said()
