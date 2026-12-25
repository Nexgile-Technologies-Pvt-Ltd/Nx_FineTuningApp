"""The filter of traces: as it is stored, and the views that a project keeps (TRC-2)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from nx_engine.contracts.security import Actor
from nx_engine.contracts.traces import (
    AnswerState,
    CaseSide,
    Opinion,
    Origin,
    TraceFilter,
    TracesError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.models import ViewRow
from nx_engine.modules.traces.ports import Ports

LONGEST_NAME = 100
MOST_VIEWS = 200
_SETS = {"states": AnswerState, "origins": Origin, "sides": CaseSide, "opinions": Opinion}
_TIMES = ("since", "until")


class ViewNotFoundError(TracesError):
    code = "traces.view_not_found"
    status = 404
    next_step = "Load the page again."


class ViewNameError(TracesError):
    code = "traces.view_name_not_valid"
    status = 409
    next_step = "Give the view another name."


def filter_to(where: TraceFilter) -> dict[str, Any]:
    """Only what is set. The project is not part of it."""
    found: dict[str, Any] = {}
    for it in fields(where):
        value = getattr(where, it.name)
        if it.name == "project_id" or not value:
            continue
        if it.name in _SETS:
            found[it.name] = sorted(value)
        else:
            found[it.name] = value.isoformat() if it.name in _TIMES else value
    return found


def filter_from(raw: Mapping[str, Any], project_id: str | None = None) -> TraceFilter:
    values: dict[str, Any] = dict(raw)
    for name, kind in _SETS.items():
        values[name] = frozenset(kind(value) for value in raw.get(name, ()))
    for name in _TIMES:
        if name in raw:
            values[name] = datetime.fromisoformat(raw[name]).astimezone(UTC)
    return TraceFilter(project_id=project_id, **values)


@dataclass(frozen=True, slots=True, kw_only=True)
class ViewChoice:
    name: str
    where: TraceFilter = field(default_factory=TraceFilter)
    last_days: int | None = None
    """The last so many days, counted from when somebody opens the view."""


class Views:
    """Filters with a name. Everybody in the project sees them."""

    def __init__(self, ports: Ports) -> None:
        self._ports = ports

    def rows(self, project_id: str) -> Sequence[ViewRow]:
        found = select(ViewRow).where(ViewRow.project_id == project_id)
        with self._ports.read_session() as session:
            return sorted(session.scalars(found), key=lambda row: row.name.casefold())

    def save(self, project_id: str, choice: ViewChoice, actor: Actor | None = None) -> ViewRow:
        """A view with the same name gets the new filter."""
        name = " ".join(choice.name.split())
        if not name or len(name) > LONGEST_NAME:
            raise ViewNameError(f"A name has from 1 to {LONGEST_NAME} characters.")
        if choice.last_days is not None and not 1 <= choice.last_days <= 3650:
            raise TracesError("This is no number of days.", next_step="Use 1 to 3,650 days.")
        who = actor or self._ports.security.identity.current()
        with self._ports.session() as session:
            mine = list(session.scalars(select(ViewRow).where(ViewRow.project_id == project_id)))
            row = next((it for it in mine if it.name.casefold() == name.casefold()), None)
            if row is None:
                if len(mine) >= MOST_VIEWS:
                    raise ViewNameError(
                        f"A project can have {MOST_VIEWS} views.",
                        next_step="Delete one that nobody needs.",
                    )
                row = ViewRow(id=new_id(), project_id=project_id)
                session.add(row)
            row.name, row.wanted, row.last_days = name, filter_to(choice.where), choice.last_days
            row.made_by, row.made_at = who.name, self._ports.now()
            self._note("traces.view_saved", row, actor, session)
        return row

    def delete(self, view_id: str, actor: Actor | None = None) -> None:
        with self._ports.session() as session:
            row = session.get(ViewRow, view_id)
            if row is None:
                raise ViewNotFoundError("This view is not here any more.")
            session.delete(row)
            self._note("traces.view_deleted", row, actor, session)

    def filter_of(self, row: ViewRow) -> TraceFilter:
        where = filter_from(row.wanted, row.project_id)
        if row.last_days is None:
            return where
        since = self._ports.now() - timedelta(days=row.last_days)
        return replace(where, since=since, until=None)

    def _note(self, action: str, row: ViewRow, actor: Actor | None, session: Any) -> None:
        self._ports.security.audit.record(
            action,
            "trace_view",
            row.id,
            {"name": row.name},
            project_id=row.project_id,
            actor=actor,
            session=session,
        )
