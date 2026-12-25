"""To which project each row of each table belongs (NFR-4).

`separation.py` makes a rule of the database from it. A table with a column `project_id` or `line_id`
needs no line here, and neither does one with a foreign key to a table that has a rule. Any other
table says it where it is made, or in `KNOWN` below when it is older than this rule:

    class NoteRow(Base):
        __tablename__ = "x_notes"
        __table_args__ = {"info": {"projects": "line_id in projects_lines.id"}}

The text is one of these:

    project_id                                   this column has the ID of the project
    line_id in projects_lines.id                 the row belongs to a row of another table
    scope_id when scope=project                  only rows with this value belong that way
    ... or ...                                   one of several has to fit
    shared: the prices are for everybody         no project has it, and why nobody learns
                                                 anything about another project from it
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import sqlalchemy as sa

INFO: Final = "projects"
_NAME: Final = r"[a-z][a-z0-9_]*"
_WAY: Final = re.compile(
    rf"(?P<column>{_NAME})(?: in (?P<table>{_NAME})\.(?P<key>{_NAME}))?"
    rf"(?: when (?P<kind>{_NAME})=(?P<value>{_NAME}))?"
)

_LINE: Final = "line_id in projects_lines.id"
_ADMIN: Final = "shared: only routes for admins of the whole server show it"
_WHOLE: Final = "shared: only routes that need a role for every project show it"
_MODEL: Final = "shared: about base models, which everybody may see"

KNOWN: Final[Mapping[str, str]] = {
    # core
    "core_events": "shared: `identity/events.py` leaves out what belongs to other projects",
    "core_files": "shared: found only by the digest of the content",
    "core_file_uses": "shared: found only by the digest of the content",
    "core_server": "shared: the name of this installation",
    # catalogue
    "catalogue_addresses": _MODEL,
    "catalogue_approvals": (
        "scope_id when scope_kind=project or scope_id in projects_lines.id when scope_kind=line"
        " or everybody when scope_kind=workspace"
    ),
    "catalogue_confirmations": _MODEL,
    "catalogue_imported": _MODEL,
    "catalogue_lifted_defaults": _MODEL,
    "catalogue_permits": "shared: names a job and a base model, and no route shows it",
    "catalogue_rules": (
        "scope_id when scope_kind=project or scope_id in projects_lines.id when scope_kind=line"
        " or everybody when scope_kind=workspace"
    ),
    "catalogue_transfers": _MODEL,
    # compute
    "compute_estimates": "run_id in training_runs.id",
    "compute_runs": "shared: numbers of a run by its ID, and no route lists them",
    "compute_settings": "shared: about the computer",
    # cost
    "cost_budgets": (
        "scope_id when scope=project or scope_id in projects_lines.id when scope=line"
        " or scope_id in core_jobs.id when scope=job"
        " or scope_id in router_agents.id when scope=agent"
    ),
    "cost_budget_spent": "budget_id in cost_budgets.id",
    "cost_codes": _WHOLE,
    "cost_counting_rule": _WHOLE,
    "cost_months": _WHOLE,
    "cost_spread": _WHOLE,
    # curation
    "curation_chunks": "cut_id in curation_cuts.id",
    "curation_dataset_chunks": "dataset_version_id in curation_dataset_uses.dataset_version_id",
    # datasets
    "datasets_counter": "shared: the next free number",
    "datasets_overlap_decision": "shared: found only by the digest of two texts",
    "datasets_passage": "shared: found by the digest of all that it says, or through a row",
    "datasets_row": "rev in datasets_member.rev or row_key in datasets_member.row_key",
    "datasets_rubric": "scope or scope in projects_lines.id",
    "datasets_teacher": "shared: a model with its terms, found by its digest",
    # evaluation
    "evaluation_keys": "shared: keys that hide blind cases, and no route shows them",
    # fit
    "fit_usage_mappings": _WHOLE,
    # hello
    "hello_greetings": _ADMIN,
    # llm
    "llm_answers": "shared: found only by the digest of the whole request",
    "llm_connections": _MODEL,
    "llm_connection_models": _MODEL,
    # monitoring
    "monitoring_rounds": "shared: when the last round was",
    # pricing
    "pricing_prices": "shared: prices are for everybody",
    # projects
    "projects_home": "shared: the currency and the model that values are compared with",
    "projects_projects": "id",
    "projects_sessions": "shared: when the app ran",
    "projects_token_counts": "version_id in datasets_version.id",
    # registry
    "registry_card_templates": "shared: templates for everybody",
    "registry_card_texts": "subject_id in registry_versions.id or subject_id in datasets_version.id",
    "registry_keys": "shared: public keys, for everybody",
    "registry_link_checks": _WHOLE,
    # router
    "router_explanations": "shared: found only by the digest of the reason",
    "router_gateway": _WHOLE,
    "router_gpu_plans": "shared: prices are for everybody",
    "router_keys": "agent_id in router_agents.id",
    "router_log_gaps": "shared: when no log was written",
    "router_policies": _WHOLE,
    "router_policy_activations": _WHOLE,
    "router_policy_draft": _WHOLE,
    "router_rollout_steps": _WHOLE,
    "router_rollouts": _WHOLE,
    "router_targets": _WHOLE,
    "router_training_profiles": "version_id in registry_versions.id",
    # security
    "security_alerts": _ADMIN,
    "security_audit_head": "shared: the number and digest of the last entry",
    "security_connections": _WHOLE,
    "security_custom_roles": _ADMIN,
    "security_deleted_items": _ADMIN,
    "security_deletion_questions": _ADMIN,
    "security_deletions": _ADMIN,
    "security_egress_rules": _WHOLE,
    "security_emergency_codes": _ADMIN,
    "security_emergency_uses": "shared: admins see them all, and everybody else only their own",
    "security_holds": "shared: each deletion asks for them, and only routes for admins show them",
    "security_identity_providers": _ADMIN,
    "security_log_targets": _ADMIN,
    "security_people": _ADMIN,
    "security_project_labels": "project_id",
    "security_role_rules": _ADMIN,
    "security_secrets": _ADMIN,
    "security_server_secrets": _ADMIN,
    "security_service_accounts": "shared: admins see them all, and everybody else only their own",
    "security_service_keys": "shared: admins see them all, and everybody else only their own",
    "security_sessions": "shared: everybody sees only their own sessions",
    "security_settings": _ADMIN,
    "security_sign_ins": "shared: found only by a secret code",
    "security_synced_groups": _ADMIN,
    "security_synced_members": _ADMIN,
    "security_synced_people": _ADMIN,
    "security_syncs": _ADMIN,
    "security_time_limits": _ADMIN,
    "security_vaults": "shared: every project can have references to it, and only admins see its settings",
    # serving
    "serving_model_files": _WHOLE,
    "serving_processes": _WHOLE,
    # sources
    "sources_preview": "source_id in sources_source.id",
    "sources_reader_server": _WHOLE,
    "sources_reading": "shared: found only by the digest of the file",
    "sources_sync_entry": "sync_id in sources_sync.id",
    "sources_upload": "source_id in sources_source.id",
    "sources_version": "document_id in sources_document.id",
}
MAY_BE_EMPTY: Final[Mapping[str, str]] = {
    "core_jobs": "a job without a project works for all of them, such as loading a base model",
}
"""Tables in which a row without a project is for everybody. In all others, only people with a role
for every project see such a row."""
COMES_FIRST: Final = frozenset(
    {"datasets_row", "datasets_row_passage", "datasets_sketch", "datasets_text_key"}
)
"""Tables whose rows are written before the row that says to which project they belong."""


class NoRuleError(Exception):
    """A table says nothing, or something that nobody can read."""


@dataclass(frozen=True, slots=True)
class Way:
    """One way in which a row belongs to a project."""

    column: str
    table: str | None = None
    key: str | None = None
    kind: str | None = None
    value: str | None = None

    @property
    def is_for_everybody(self) -> bool:
        return self.column == "everybody"


@dataclass(frozen=True, slots=True)
class TableRule:
    table: str
    ways: Sequence[Way] = ()
    shared: str | None = None
    """Why nothing separates this table."""
    empty_is_shared: bool = False
    comes_first: bool = False


def read(table: str, text: str) -> TableRule:
    if text.startswith("shared:"):
        why = text.removeprefix("shared:").strip()
        if len(why) < 10:
            raise NoRuleError(f"{table}: after “shared:” say why nobody learns anything from it.")
        return TableRule(table, shared=why)
    ways = []
    for part in text.split(" or "):
        found = _WAY.fullmatch(part.strip())
        if found is None:
            raise NoRuleError(f"{table}: “{part}” says nothing that `tables.py` knows.")
        ways.append(Way(**found.groupdict()))
    return TableRule(
        table, ways, empty_is_shared=table in MAY_BE_EMPTY, comes_first=table in COMES_FIRST
    )


def rules(tables: Mapping[str, sa.Table]) -> Sequence[TableRule]:
    """The rule for each table. Raises NoRuleError with all that is missing."""
    found, problems = rules_and_problems(tables)
    if problems:
        raise NoRuleError("\n".join(problems))
    return found


def rules_and_problems(
    tables: Mapping[str, sa.Table],
) -> tuple[Sequence[TableRule], Sequence[str]]:
    said: dict[str, str] = {}
    for name, table in tables.items():
        if text := table.info.get(INFO) or KNOWN.get(name):
            said[name] = str(text)
        elif "project_id" in table.c:
            said[name] = "project_id"
        elif "line_id" in table.c and "projects_lines" in tables:
            said[name] = _LINE
    # A foreign key leads to the project when its table does. Some lead there over two others.
    while found := {
        name: way
        for name, table in tables.items()
        if name not in said and (way := _by_key(table, said, set(tables)))
    }:
        said |= found
    problems = [
        f"`{name}` does not say to which project its rows belong. Give it a column `project_id`, or "
        f'`__table_args__ = {{"info": {{"{INFO}": "..."}}}}`, see security/identity/tables.py'
        for name in tables
        if name not in said
    ]
    read_rules = []
    for name, text in sorted(said.items()):
        if name not in tables:
            continue
        try:
            read_rules.append(_checked(read(name, text), tables))
        except NoRuleError as error:
            problems.append(str(error))
    circle = _in_a_circle(read_rules)
    problems += [f"{name}: its rule leads back to itself." for name in circle]
    return [rule for rule in read_rules if rule.table not in circle], problems


def _by_key(table: sa.Table, said: Mapping[str, str], tables: Collection[str]) -> str | None:
    """The first key that leads to a table with a rule. None: there is none, or not yet."""
    for column in table.columns:
        for key in column.foreign_keys:
            parent = key.column.table.name
            if column.nullable or parent == table.name:
                continue
            if parent not in said and parent in tables:
                return None
            if not said[parent].startswith("shared:"):
                return f"{column.name} in {parent}.{key.column.name}"
    return None


def _in_a_circle(read_rules: Sequence[TableRule]) -> Collection[str]:
    """The database refuses rules that lead back to where they began."""
    found = []
    leads = {rule.table: {way.table for way in rule.ways if way.table} for rule in read_rules}
    for start in leads:
        seen, ahead = set[str](), set(leads[start])
        while ahead:
            name = ahead.pop()
            if name not in seen:
                seen.add(name)
                ahead |= leads.get(name, set())
        if start in seen:
            found.append(start)
    return found


def _checked(rule: TableRule, tables: Mapping[str, sa.Table]) -> TableRule:
    columns: Any = tables[rule.table].c
    for way in rule.ways:
        missing = [
            name
            for name in (way.kind, None if way.is_for_everybody else way.column)
            if name and name not in columns
        ]
        if way.table and (way.table not in tables or str(way.key) not in tables[way.table].c):
            missing.append(f"{way.table}.{way.key}")
        if missing:
            raise NoRuleError(f"{rule.table}: there is no {', '.join(missing)}.")
    return rule
