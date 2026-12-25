"""Puts the panels and the changes of one model line on one time axis."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time
from functools import cache

from nx_engine.contracts.monitoring import Monitoring
from nx_engine.contracts.registry import Registry, RegistryError, Version
from nx_engine.contracts.router import ModelKind, Router
from nx_engine.contracts.security import Audit
from nx_engine.core import registry
from nx_engine.core.errors import AppError, NotAvailableError

from .. import home
from ..service import ProjectsService
from ..value import Value, Wanted
from . import changes, panels
from .span import DAY, Asked, midnight
from .views import (
    Drift,
    LineVersion,
    Nothing,
    Quality,
    Savings,
    Timeline,
    TrafficShare,
)

_SOURCES = ("router", "cost", "pricing", "monitoring", "registry")


def read(
    service: ProjectsService,
    line_id: str,
    *,
    days: int,
    last_day: date | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Timeline:
    line = service.get_line(line_id)
    until = now()
    if last_day is not None:
        until = min(until, datetime.combine(last_day, time.min, tzinfo=UTC) + DAY)
    asked = Asked(
        line_id=line_id,
        project_id=line.project_id,
        since=midnight(until) - days * DAY,
        until=until,
    )
    audit = registry.get(Audit)
    versions = _versions(line_id)
    value, no_router = home.value_of(
        Wanted(period=asked.period(), settings=home.read_settings(), line_id=line_id)
    )
    found = changes.read(asked, audit, _names(service, versions), value.prices)
    for price in changes.other_prices(asked, audit, _used_prices(line_id), _baseline(value)):
        found.changes.append(price)
    found.changes.sort(key=lambda it: (it.at, it.id))
    requests = panels.Requests() if no_router else panels.requests(asked, registry.get(Router))
    not_there = Nothing(reason=no_router.detail) if no_router else None
    shown = Timeline(
        line_id=line_id,
        line_name=line.name,
        project_id=line.project_id,
        since=asked.since,
        until=until,
        whole_days_until=asked.whole_until,
        is_sample_data=any(registry.current().source(name) == "fake" for name in _SOURCES),
        versions=[
            LineVersion(id=it.id, name=it.name, number=it.number)
            for it in sorted(versions.values(), key=lambda it: it.number)
        ],
        quality=_quality(asked, requests, found),
        drift=_drift(asked, found),
        traffic=TrafficShare(days=[], nothing=not_there)
        if not_there
        else panels.traffic(asked, requests),
        savings=Savings(days=[], nothing=not_there) if not_there else panels.savings(asked, value),
        changes=found.changes,
        left_out_changes=found.is_cut,
    )
    return _with_removed(shown, asked, audit)


def _quality(asked: Asked, requests: panels.Requests, found: changes.Found) -> Quality:
    try:
        return panels.quality(asked, registry.get(Monitoring), requests, found.starts)
    except AppError as error:
        return Quality(days=[], nothing=Nothing(reason=error.detail, next_step=error.next_step))


def _drift(asked: Asked, found: changes.Found) -> Drift:
    try:
        return panels.drift(asked, registry.get(Monitoring), found.starts)
    except AppError as error:
        return Drift(days=[], nothing=Nothing(reason=error.detail, next_step=error.next_step))


def _with_removed(shown: Timeline, asked: Asked, audit: Audit) -> Timeline:
    """What a rule removed says more than where the first number is."""
    panels_of: dict[str, object] = {
        name: getattr(shown, name).model_copy(update={"begins": begins})
        for name, begins in panels.removed_by_rule(audit, asked.project_id).items()
        if begins.at > asked.since
    }
    return shown.model_copy(update=panels_of)


# --- Names -----------------------------------------------------------------------------------------


def _versions(line_id: str) -> dict[str, Version]:
    try:
        versions = registry.get(Registry)
    except NotAvailableError:
        return {}
    found: dict[str, Version] = {}
    cursor: str | None = None
    while True:
        page = versions.list_versions(line_id, cursor=cursor, limit=200)
        found.update({it.id: it for it in page.items})
        cursor = page.next_cursor
        if cursor is None:
            return found


def _names(service: ProjectsService, versions: dict[str, Version]) -> changes.Names:
    of_models = home.names(service).model

    @cache
    def version(key: str) -> str:
        if key in versions:
            return versions[key].name
        try:
            return registry.get(Registry).get(key).name
        except (RegistryError, NotAvailableError):
            return "A deleted version"

    return changes.Names(
        version=version,
        model=lambda key: version(key) if key in versions else of_models(key),
        line_versions=frozenset(versions),
    )


# --- Prices ----------------------------------------------------------------------------------------


def _baseline(value: Value) -> tuple[str, str] | None:
    chosen = value.settings.baseline
    return (chosen.model, chosen.path) if chosen else None


def _used_prices(line_id: str) -> set[tuple[str, str]]:
    """The models that can answer in place of the line, and the line itself, as the price book
    calls them."""
    try:
        targets = registry.get(Router).list_targets()
    except NotAvailableError:
        return set()
    return {
        (it.model_id, it.price_path)
        for it in targets
        if it.model_id
        and it.price_path
        and (it.kind is not ModelKind.TUNED or it.line_id == line_id)
    }
