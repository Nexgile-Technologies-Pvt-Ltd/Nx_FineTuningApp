"""Nothing under a legal hold is deleted, on any route (ADM-10).

Asking each module to check would work until one forgets it. So this stands where every deletion passes:
in front of the database. It looks at each statement and each object that a session is about to delete,
in every module, and refuses when a hold protects one of the rows. Everything in that transaction is then
taken back. Files go only after the rows that name them, so they stay as well.

Every table that belongs to a project counts, a new one from its first day. `WORKING` names the others and
says why: a project under a hold still has to work, and there rows come and go every day.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from typing import Any, Final
from weakref import WeakSet

import sqlalchemy as sa
from sqlalchemy.orm import ORMExecuteState, Session, UOWTransaction

from nx_engine.contracts.security import UnderHoldError
from nx_engine.core.modules import all_modules
from nx_engine.core.types import utc_now
from nx_engine.modules.security.identity.separation import tables_of
from nx_engine.modules.security.identity.tables import TableRule, rules_and_problems
from nx_engine.modules.security.models import AuditRow, HoldRow

PROJECT, DOCUMENT, PERSON = "project", "document", "person"
WAIT: Final = timedelta(days=7)
"""(proposed) A hold protects for this long after somebody ended it, so that a mistake can be put right."""


@dataclass(frozen=True, slots=True)
class Guarded:
    """How the guard looks at a table."""

    gone: tuple[str, object] | None = None
    """The column and the value that say "deleted" where the row itself stays."""
    begun: str | None = None
    """A row without a value in this column is something that never began. It may go."""


SPECIAL: Final[Mapping[str, Guarded]] = {
    "datasets_version": Guarded(gone=("state", "deleted")),
    "fit_usage_imports": Guarded(gone=("state", "removed")),
    "sources_document": Guarded(gone=("state_code", "original_dropped")),
    "training_runs": Guarded(begun="started_at"),
}
_AGAIN = "The app works it out again whenever something changes."
_OF_VERSION = (
    "It goes with its dataset version, which is guarded, or when somebody changes a draft."
)
_SETTING = "A setting. What it was before is in the activity log."
WORKING: Final[Mapping[str, str]] = {
    "catalogue_rules": _SETTING,
    "cost_budget_spent": _AGAIN,
    "cost_budgets": _SETTING,
    "curation_dataset_chunks": _OF_VERSION,
    "curation_duplicate_clusters": _AGAIN,
    "curation_duplicate_keeps": "Which of two equal documents counts. The documents stay.",
    "curation_duplicate_members": _AGAIN,
    "curation_duplicate_pairs": _AGAIN,
    "curation_fingerprints": _AGAIN,
    "curation_folder_rules": _SETTING,
    "curation_map_conflicts": "Numbers of two rows. The next run looks for them again. The rows stay.",
    "curation_map_entries": "Terms and links that a person corrects or a new draft replaces. The documents stay.",
    "curation_map_not_needed": _SETTING,
    "curation_map_passages": _AGAIN,
    "curation_template_parts": _AGAIN,
    "curation_template_uses": _AGAIN,
    "curation_vectors": _AGAIN,
    "curation_version_answers": "What a person said about a date. The document and the log stay.",
    "curation_version_facts": _AGAIN,
    "datasets_answer_mark": _OF_VERSION,
    "datasets_compared": _AGAIN,
    "datasets_comparison": _AGAIN,
    "datasets_comparison_item": _AGAIN,
    "datasets_group": _AGAIN,
    "datasets_group_check": _AGAIN,
    "datasets_group_row": _AGAIN,
    "datasets_import_note": _OF_VERSION,
    "datasets_made_up_in_test": _OF_VERSION,
    "datasets_member": _OF_VERSION,
    "datasets_overlap": _AGAIN,
    "datasets_overlap_check": _AGAIN,
    "datasets_preference": _OF_VERSION,
    "datasets_review": _OF_VERSION,
    "datasets_review_item": _OF_VERSION,
    "datasets_review_sample": _OF_VERSION,
    "datasets_row": _OF_VERSION,
    "datasets_row_passage": _OF_VERSION,
    "datasets_ruled": _OF_VERSION,
    "datasets_ruling": _OF_VERSION,
    "datasets_ruling_answer": _OF_VERSION,
    "datasets_search": _OF_VERSION,
    "datasets_sketch": _OF_VERSION,
    "datasets_support": _OF_VERSION,
    "datasets_support_label": _OF_VERSION,
    "datasets_test_case": "A copy of what `evaluation` has. It is replaced as a whole.",
    "datasets_text_key": _OF_VERSION,
    "fit_probe_marks": _SETTING,
    "fit_probe_rows": "Questions that a probe has left out. Its report counts them.",
    "fit_usage_mappings": _SETTING,
    "fit_usage_rows": "They go with their import, which is guarded, or when the same file comes again.",
    "monitoring_live_samples": "It names stored traces, which have a keeper of their own.",
    "monitoring_traffic_days": "Numbers for each day, without content. They go after a fixed time.",
    "projects_deliveries": "A message about something that is stored elsewhere.",
    "projects_happenings": "A note for messages about something that is stored elsewhere.",
    "projects_message_rules": _SETTING,
    "projects_token_counts": _AGAIN,
    "security_audit_entries": "Its keeper stops in front of the first entry that a hold protects.",
    "sources_preview": "The list of a place that somebody looks at before they connect it.",
    "sources_sync_entry": "The list of files in an old report. The numbers and the documents stay.",
}


@dataclass(frozen=True, slots=True)
class Protected:
    """What the holds of today protect."""

    projects: Collection[str]
    documents: Collection[str]
    projects_of_documents: Collection[str]
    people: Collection[str]

    def __bool__(self) -> bool:
        return bool(self.projects or self.documents or self.people)


def is_active(now: datetime) -> sa.ColumnElement[bool]:
    return sa.or_(HoldRow.ended_at.is_(None), HoldRow.ended_at > now - WAIT)


def protected(connection: sa.Connection, now: datetime | None = None) -> Protected:
    found = connection.execute(
        sa.select(HoldRow.kind, HoldRow.object_id, HoldRow.project_id).where(
            is_active(now or utc_now())
        )
    ).all()

    def ids(kind: str) -> list[str]:
        return [row.object_id for row in found if row.kind == kind]

    return Protected(
        projects=ids(PROJECT),
        documents=ids(DOCUMENT),
        projects_of_documents=[row.project_id for row in found if row.kind == DOCUMENT],
        people=ids(PERSON),
    )


def did(people: Collection[str], *what: sa.ColumnElement[bool]) -> sa.ColumnElement[bool]:
    """Whether the activity log says that one of these people did something here."""
    return sa.exists().where(AuditRow.actor_id.in_(people), *what).correlate_except(AuditRow)


# -- which rows a hold protects ------------------------------------------------------------------- #


@cache
def _tables() -> tuple[Mapping[str, sa.Table], Mapping[str, TableRule]]:
    tables = tables_of(all_modules())
    return tables, {rule.table: rule for rule in rules_and_problems(tables)[0]}


def _is_within(
    table: sa.FromClause, name: str, projects: Collection[str]
) -> sa.ColumnElement[bool]:
    """Whether the row belongs to one of the projects. `identity/tables.py` says how to find out."""
    tables, rules = _tables()
    ways: list[sa.ColumnElement[bool]] = []
    for way in rules[name].ways if name in rules else ():
        if way.is_for_everybody:
            continue
        column = table.c[way.column]
        is_so = [table.c[way.kind] == way.value] if way.kind else []
        if way.table is None:
            ways.append(sa.and_(column.in_(projects), *is_so))
        else:
            owner = tables[way.table].alias()
            leads = _is_within(owner, way.table, projects)
            ways.append(sa.and_(sa.exists().where(owner.c[str(way.key)] == column, leads), *is_so))
    return sa.or_(sa.false(), *ways)


@cache
def _guarded(name: str) -> Guarded | None:
    """None: rows of this table can always go."""
    rule = _tables()[1].get(name)
    if name in WORKING or rule is None or not rule.ways:
        return None
    return SPECIAL.get(name, Guarded())


def _is_protected(table: sa.Table, holds: Protected) -> sa.ColumnElement[bool]:
    found = [_is_within(table, table.name, holds.projects)]
    if "id" in table.c:  # some are numbers, and PostgreSQL never compares these with a text
        found.append(did(holds.people, AuditRow.object_id == sa.cast(table.c.id, sa.Text)))
    if table.name == "sources_document":
        found.append(table.c.id.in_(holds.documents))
    if table.name == "projects_projects":
        found.append(table.c.id.in_(holds.projects_of_documents))
        found.append(did(holds.people, AuditRow.project_id == table.c.id))
    return sa.or_(*found)


def _refuse(
    session: Session,
    table: sa.Table,
    guarded: Guarded,
    *which: sa.ColumnElement[bool],
    params: Any = None,
) -> None:
    connection = session.connection()
    holds = protected(connection)
    if not holds:
        return
    query = sa.select(sa.true()).where(*which, _is_protected(table, holds)).limit(1)
    if guarded.begun:
        query = query.where(table.c[guarded.begun].is_not(None))
    if guarded.gone:
        column, value = guarded.gone
        query = query.where(table.c[column].is_distinct_from(value))
    sets = params if isinstance(params, list) else [params or {}]
    if any(connection.execute(query, one).first() is not None for one in sets):
        raise UnderHoldError("A legal hold protects this, so nobody can delete it.")


# -- where every deletion passes ------------------------------------------------------------------- #

_databases: WeakSet[sa.Engine] = WeakSet()


def protect(engine: sa.Engine) -> None:
    """From now on, whatever deletes in this database has to pass here. `security` calls it before any
    other module starts. A database without the holds, as some tests have, is not in the way."""
    _databases.add(engine)


def _is_ours(session: Session) -> bool:
    return session.get_bind().engine in _databases


@sa.event.listens_for(Session, "do_orm_execute")
def _statement(state: ORMExecuteState) -> None:
    if not (state.is_delete or state.is_update) or not _is_ours(state.session):
        return
    statement: Any = state.statement
    guarded = _guarded(statement.table.name)
    if guarded is None:
        return
    if state.is_update:
        if guarded.gone is None:
            return
        column, value = guarded.gone
        new = statement.compile().params
        if new.get(column) != value:
            return
    which = () if statement.whereclause is None else (statement.whereclause,)
    _refuse(state.session, statement.table, guarded, *which, params=state.parameters)


@sa.event.listens_for(Session, "before_flush")
def _objects(session: Session, _context: UOWTransaction, _instances: object) -> None:
    if not _is_ours(session):
        return
    for item in (*session.deleted, *session.dirty):
        mapper = sa.inspect(item).mapper
        table = mapper.local_table
        guarded = _guarded(getattr(table, "name", ""))
        if guarded is None or not isinstance(table, sa.Table):
            continue
        if item not in session.deleted:
            if guarded.gone is None:
                continue
            column, value = guarded.gone
            name = mapper.get_property_by_column(table.c[column]).key
            if value not in (sa.inspect(item).attrs[name].history.added or ()):
                continue
        key = zip(mapper.primary_key, mapper.primary_key_from_instance(item), strict=True)
        _refuse(session, table, guarded, *(column == value for column, value in key))
