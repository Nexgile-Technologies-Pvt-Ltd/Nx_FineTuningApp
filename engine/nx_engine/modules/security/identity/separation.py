"""Keeps the data of each project apart, in the database of the team server itself (NFR-4).

PostgreSQL has rules for rows: https://www.postgresql.org/docs/current/ddl-rowsecurity.html. Each
transaction begins with the list of projects that its request may touch, and the database leaves out
all other rows, in lists, searches, counts and joins, whatever a module asks for. So a mistake in one
query cannot show another project, and an ID from another project is simply not there.

What the server does by itself, such as a schedule, reaches every project. A transaction that never
said anything reaches none.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.engine.interfaces import ExceptionContext
from sqlalchemy.orm import Session

from nx_engine.contracts.security import SecurityError
from nx_engine.core.db import Database
from nx_engine.core.errors import NotFoundError
from nx_engine.core.modules import CORE, ModuleInfo
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import EVERYWHERE, Reach
from nx_engine.modules.security.identity.tables import TableRule, Way, rules_and_problems

_log = logging.getLogger(__name__)

SETTING: Final = "nx.projects"
EVERY: Final = "*"
_ID: Final = re.compile(r"[0-9A-Za-z-]{1,64}")
_POLICY: Final = "nx_projects"
_NOT_ALLOWED: Final = "42501"
"""https://www.postgresql.org/docs/current/errcodes-appendix.html: insufficient_privilege."""


class NotSeparatedError(SecurityError):
    """The server does not start when the database would not keep the projects apart."""

    code = "security.projects_not_separated_so_not_available"
    next_step = (
        "Read “The database” in docs/roles.md, change the database, then start the server again."
    )


class NotInYourProjectsError(NotFoundError):
    """Somebody tried to write into another project. It is "not found", because "forbidden" would
    tell that it exists."""

    code = "security.project_not_found"

    def __init__(self) -> None:
        super().__init__(
            "This project does not exist, or your role does not cover it.",
            next_step="Load the page again. Ask an admin if you should have access.",
        )


# -- each transaction says what it may touch ----------------------------------------------------- #


def _text_of(reach: Reach) -> str:
    if reach.everywhere:
        return EVERY
    if not all(map(_ID.fullmatch, reach.projects)):
        raise ValueError("The ID of a project has a character that no ID has.")
    return ",".join(sorted(reach.projects))


def _say(connection: sa.Connection, reach: Reach) -> None:
    connection.exec_driver_sql(f"SELECT set_config('{SETTING}', '{_text_of(reach)}', true)")


@sa.event.listens_for(sa.Engine, "begin")
def _begin(connection: sa.Connection) -> None:
    if connection.dialect.name == "postgresql":
        _say(connection, who.reach())


@sa.event.listens_for(sa.Engine, "handle_error")
def _explain(context: ExceptionContext) -> None:
    error = context.original_exception
    code = getattr(error, "sqlstate", None)
    if code is None and error.args and isinstance(error.args[0], dict):  # pg8000
        code = error.args[0].get("C")
    if code == _NOT_ALLOWED and "row-level security" in str(error):
        raise NotInYourProjectsError from error


@contextmanager
def whole_server(session: Session | None = None) -> Iterator[None]:
    """Inside, whoever is acting reaches every project. For a number that the server needs from all
    of them, never for something that a route shows. Give the open `session` to change it too."""
    caller = who.caller()
    if caller is None or caller.reach.everywhere:
        yield
        return
    connection = None
    if session is not None and session.get_bind().dialect.name == "postgresql":
        session.flush()
        connection = session.connection()
        _say(connection, EVERYWHERE)
    try:
        with who.reaching(EVERYWHERE):
            yield
            if session is not None:
                session.flush()
    finally:
        if connection is not None and connection.get_transaction() is not None:
            # After an error of the database nothing works in this transaction until it is rolled
            # back, and that takes this change back too.
            with suppress(sa.exc.DBAPIError):
                _say(connection, caller.reach)


# -- the rules in the database -------------------------------------------------------------------- #


def tables_of(modules: Sequence[ModuleInfo]) -> Mapping[str, sa.Table]:
    """Every table of the core and of these modules."""
    found: dict[str, sa.Table] = {}
    for module in (CORE, *modules):
        name = f"{module.package}.models"
        try:
            models = importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name != name:
                raise
            continue  # a module without tables
        found |= {it.name: it for it in models.Base.metadata.tables.values()}
    return found


def set_up(database: Database, modules: Sequence[ModuleInfo]) -> None:
    """Puts the rules into the database, and takes away those that are not right any more.
    Raises NotSeparatedError."""
    if database.engine.dialect.name != "postgresql":
        raise NotSeparatedError("The team server needs PostgreSQL. This workspace is in a file.")
    found, problems = rules_and_problems(tables_of(modules))
    for problem in problems:  # the check on `main` fails, and here nobody loses the server
        _log.error("Only people with a role for every project see this table. %s", problem)
    wanted = {it.table: it for it in found}
    with database.engine.begin() as connection:
        _refuse_powerful_user(connection)
        names = _separated_tables(connection)
        for name in names:
            rule = wanted.get(name)
            # A table without a rule, or from an older version: nobody sees it who is limited.
            _apply(connection, _that_fits(rule, names) if rule else TableRule(name))


def _that_fits(rule: TableRule, names: Collection[str]) -> TableRule:
    """Without the ways over a table that is not there, because its module is switched off."""
    return replace(rule, ways=[it for it in rule.ways if it.table is None or it.table in names])


def _separated_tables(connection: sa.Connection) -> Sequence[str]:
    prefixes = ("alembic_version",)
    return [
        name
        for name in sorted(sa.inspect(connection).get_table_names())
        if not name.startswith(prefixes)
    ]


def _refuse_powerful_user(connection: sa.Connection) -> None:
    row = connection.exec_driver_sql(
        "SELECT rolsuper OR rolbypassrls, rolname FROM pg_roles WHERE rolname = current_user"
    ).one()
    if row[0]:
        raise NotSeparatedError(
            f"The database user “{row[1]}” sees every project, whatever the rules are."
        )


def _apply(connection: sa.Connection, rule: TableRule) -> None:
    quoted = connection.dialect.identifier_preparer.quote(rule.table)
    now = _state(connection, rule.table)
    if rule.shared is not None:
        if now is not None:
            for name in ("read", "add", "change", "remove"):
                connection.exec_driver_sql(f"DROP POLICY IF EXISTS {_POLICY}_{name} ON {quoted}")
            connection.exec_driver_sql(f"ALTER TABLE {quoted} NO FORCE ROW LEVEL SECURITY")
            connection.exec_driver_sql(f"ALTER TABLE {quoted} DISABLE ROW LEVEL SECURITY")
        return
    sees, adds = conditions(rule)
    mark = hashlib.sha256(f"{sees}\n{adds}".encode()).hexdigest()
    if now == mark:
        return
    policies = {
        "read": f"FOR SELECT USING ({sees})",
        "add": f"FOR INSERT WITH CHECK ({adds})",
        "change": f"FOR UPDATE USING ({sees}) WITH CHECK ({sees})",
        "remove": f"FOR DELETE USING ({sees})",
    }
    for name, text in policies.items():
        connection.exec_driver_sql(f"DROP POLICY IF EXISTS {_POLICY}_{name} ON {quoted}")
        connection.exec_driver_sql(f"CREATE POLICY {_POLICY}_{name} ON {quoted} {text}")
    # Without FORCE, the rules would not count for the owner of the table, which is the app.
    connection.exec_driver_sql(f"ALTER TABLE {quoted} ENABLE ROW LEVEL SECURITY")
    connection.exec_driver_sql(f"ALTER TABLE {quoted} FORCE ROW LEVEL SECURITY")
    connection.exec_driver_sql(f"COMMENT ON POLICY {_POLICY}_read ON {quoted} IS '{mark}'")
    _log.info("The rows of `%s` are now separate for each project.", rule.table)


def _state(connection: sa.Connection, table: str) -> str | None:
    """None: no rules yet. Otherwise the mark of those that are there, or "" when one is missing."""
    row = connection.execute(
        sa.text(
            """
            SELECT c.relrowsecurity, c.relforcerowsecurity, count(p.oid),
                   max(obj_description(p.oid, 'pg_policy'))
            FROM pg_class c LEFT JOIN pg_policy p ON p.polrelid = c.oid
            WHERE c.oid = to_regclass(quote_ident(:name))
            GROUP BY c.oid, c.relrowsecurity, c.relforcerowsecurity
            """
        ),
        {"name": table},
    ).one()
    on, forced, policies, mark = row
    if not on and not policies:
        return None
    return str(mark) if on and forced and policies == 4 and mark else ""


# The database works out a query in brackets once, and not again for each row.
_WHOLE: Final = f"(SELECT current_setting('{SETTING}', true)) = '{EVERY}'"
_MINE: Final = f"((SELECT string_to_array(current_setting('{SETTING}', true), ','))::text[])"


def conditions(rule: TableRule) -> tuple[str, str]:
    """Which rows somebody sees, and which they may add, in SQL."""
    ways = [_condition(rule.table, way) for way in rule.ways]
    if rule.empty_is_shared:
        ways.append(f"{rule.ways[0].column} IS NULL")
    sees = " OR ".join((_WHOLE, *ways))
    if rule.comes_first:
        return sees, "true"
    # The app may write down something of its own without a project, such as a cost.
    empty = [f"{way.column} IS NULL" for way in rule.ways if way.table is None and not way.kind]
    return sees, " OR ".join((sees, *empty))


def _condition(table: str, way: Way) -> str:
    column = f"{table}.{way.column}"
    if way.is_for_everybody:
        found = "true"
    elif way.table is None:
        found = f"{column} = ANY {_MINE}"
    else:
        # The rule of that table counts inside this query, so it ends at a project.
        found = f"EXISTS (SELECT 1 FROM {way.table} owner WHERE owner.{way.key} = {column})"  # noqa: S608 - names from tables.py
    return f"({table}.{way.kind} = '{way.value}' AND {found})" if way.kind else found


def state(database: Database) -> Mapping[str, Any]:
    """For the admin console: how many tables have rules."""
    with database.engine.begin() as connection:
        names = _separated_tables(connection)
        with_rules = [name for name in names if _state(connection, name)]
    return {"tables": len(names), "separated": len(with_rules)}
