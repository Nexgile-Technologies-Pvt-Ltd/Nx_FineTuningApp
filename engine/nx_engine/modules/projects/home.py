"""The home screen: whether the models are worth their money, and what needs attention."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from functools import cache

from sqlalchemy import select

from nx_engine.contracts.cost import Cost
from nx_engine.contracts.pricing import Pricing, PricingError, PurchasePath
from nx_engine.contracts.projects import ProjectsError, StageState
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.router import (
    DecisionFilter,
    Router,
    RouterError,
    UsageGroup,
    UsageRow,
)
from nx_engine.contracts.security import Audit
from nx_engine.core import db, events, registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import Page, PageRequest, utc_now

from .models import HomeRow, LineRow, ProjectRow
from .periods import PeriodError
from .pipeline import StageReport
from .service import CHANGED, ProjectsService
from .value import Baseline, Rate, Traffic, Value, ValueSettings, Wanted, work_out

_ONLY_ROW = "home"
_SOURCES = ("router", "cost", "pricing")
_ATTENTION = (StageState.FAILED, StageState.NEEDS_ATTENTION, StageState.OUT_OF_DATE)
"""The most urgent first."""


class SettingsError(PeriodError):
    title = "This cannot be saved"
    code = "projects.home_settings_not_valid"


# --- What people choose ----------------------------------------------------------------------------


def read_settings() -> ValueSettings:
    with db.read_session() as session:
        row = session.get(HomeRow, _ONLY_ROW)
        if row is None:
            return ValueSettings()
        baseline = None
        if row.baseline_model is not None and row.baseline_path is not None:
            baseline = Baseline(model=row.baseline_model, path=row.baseline_path)
        return ValueSettings(
            baseline=baseline,
            currency=row.currency,
            rates={
                code: Rate(rate=Decimal(said["rate"]), read_on=date.fromisoformat(said["read_on"]))
                for code, said in row.rates.items()
            },
        )


def save_settings(wanted: ValueSettings) -> ValueSettings:
    _check(wanted)
    values = {
        "baseline_model": wanted.baseline.model if wanted.baseline else None,
        "baseline_path": wanted.baseline.path if wanted.baseline else None,
        "currency": wanted.currency,
        "rates": {
            code: {"rate": f"{said.rate:f}", "read_on": said.read_on.isoformat()}
            for code, said in sorted(wanted.rates.items())
        },
    }
    with db.session() as session:
        row = session.get(HomeRow, _ONLY_ROW)
        if row is not None and all(getattr(row, name) == new for name, new in values.items()):
            return wanted
        if row is None:
            session.add(HomeRow(id=_ONLY_ROW, changed_at=utc_now(), **values))
        else:
            for name, new in values.items():
                setattr(row, name, new)
            row.changed_at = utc_now()
        registry.get(Audit).record(
            "projects.home_changed",
            "home",
            _ONLY_ROW,
            {
                "baseline_model": wanted.baseline.model if wanted.baseline else None,
                "baseline_path": wanted.baseline.path if wanted.baseline else None,
                "currency": wanted.currency,
                "rates": ", ".join(
                    f"1 {code} = {said.rate:f} {wanted.currency} on {said.read_on.isoformat()}"
                    for code, said in sorted(wanted.rates.items())
                ),
            },
            session=session,
        )
    events.publish(CHANGED, {"project_id": None, "line_id": None, "action": "home_changed"})
    return wanted


def read_rate(text: str) -> Decimal:
    try:
        rate = Decimal(text.strip())
    except InvalidOperation as error:
        raise SettingsError(f"“{text}” is not a rate.", next_step="Write it like 1.08.") from error
    if not rate.is_finite() or not Decimal("0.000001") <= rate <= Decimal(1_000_000):
        raise SettingsError(
            f"A rate of {text} cannot be right.", next_step="Enter a rate above zero, like 1.08."
        )
    return rate


def _check(wanted: ValueSettings) -> None:
    if wanted.baseline is not None:
        try:
            PurchasePath.parse(wanted.baseline.path)
        except PricingError as error:
            raise SettingsError(error.detail, next_step=error.next_step) from error
    if wanted.rates and wanted.currency is None:
        raise SettingsError(
            "A rate needs the currency that it leads to.",
            next_step="Choose the currency of the report first.",
        )
    if wanted.currency in wanted.rates:
        raise SettingsError(
            f"{wanted.currency} is the currency of the report, so it needs no rate.",
            next_step="Take this rate away.",
        )
    if any(said.read_on > utc_now().date() for said in wanted.rates.values()):
        raise SettingsError(
            "The date of a rate is in the future.",
            next_step="Enter the day on which you read the rate.",
        )


# --- What the period was worth ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Practice:
    """What belongs to the practice project."""

    projects: frozenset[str] = frozenset()
    lines: frozenset[str] = frozenset()


NO_PRACTICE = Practice()


def practice() -> Practice:
    with db.read_session() as session:
        projects = select(ProjectRow.id).where(ProjectRow.is_sample)
        return Practice(
            projects=frozenset(session.scalars(projects)),
            lines=frozenset(
                session.scalars(select(LineRow.id).where(LineRow.project_id.in_(projects)))
            ),
        )


class _NoTraffic:
    """Stands in for a router that this version of the app does not have."""

    def usage(
        self, where: DecisionFilter | None = None, *, by: Sequence[UsageGroup] = ()
    ) -> list[UsageRow]:
        return []


def value_of(wanted: Wanted) -> tuple[Value, NotAvailableError | None]:
    """The figures, and why there is no traffic at all if the router is missing."""
    missing: NotAvailableError | None = None
    traffic: Traffic
    try:
        traffic = registry.get(Router)
    except NotAvailableError as error:
        traffic, missing = _NoTraffic(), error
    found = work_out(wanted, traffic, registry.get(Cost), registry.get(Pricing), datetime.now(UTC))
    return found, missing


def made_up() -> bool:
    """True when one of the parts behind the figures is a stand-in with sample data."""
    return any(registry.current().source(name) == "fake" for name in _SOURCES)


@dataclass(frozen=True, slots=True)
class Names:
    project: Callable[[str], str]
    line: Callable[[str], str]
    model: Callable[[str], str]
    project_of: Callable[[str], str | None]


def names(service: ProjectsService) -> Names:
    """How the rows call their owners. What is deleted keeps its ID."""
    try:
        targets = {target.id: target.name for target in registry.get(Router).list_targets()}
    except NotAvailableError:
        targets = {}

    @cache
    def project(key: str) -> str:
        try:
            return service.get(key).name
        except ProjectsError:
            return key

    @cache
    def line(key: str) -> str:
        try:
            return service.get_line(key).name
        except ProjectsError:
            return key

    @cache
    def project_of(key: str) -> str | None:
        try:
            return service.get_line(key).project_id
        except ProjectsError:
            return None

    @cache
    def model(key: str) -> str:
        if key in targets:
            return targets[key]
        try:
            return registry.get(Router).get_target(key).name
        except (RouterError, NotAvailableError):
            pass
        try:
            return registry.get(Registry).get(key).name
        except (RegistryError, NotAvailableError):
            return key

    return Names(project, line, model, project_of)


# --- How the model lines stand ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class LineState:
    line_id: str
    name: str
    project_id: str
    project_name: str
    now: StageReport
    """Where the line is: the stage that runs, or the last one that is done."""
    attention: Sequence[StageReport]


def lines(service: ProjectsService, page: PageRequest, project_id: str | None) -> Page[LineState]:
    """The model lines, newest first. Each stage is asked from its own module, now."""
    query = (
        select(LineRow)
        .join(ProjectRow, ProjectRow.id == LineRow.project_id)
        .where(LineRow.archived_at.is_(None), ProjectRow.archived_at.is_(None))
    )
    if project_id is not None:
        query = query.where(LineRow.project_id == project_id)
    else:
        query = query.where(ProjectRow.is_sample.is_(False))
    with db.read_session() as session:
        rows = db.paginate(session, query, page, key=LineRow.id, newest_first=True)
        found = [
            (row.id, row.name, row.project_id, session.get_one(ProjectRow, row.project_id).name)
            for row in rows.items
        ]
    return Page(
        items=[_state(service, *one) for one in found],
        next_cursor=rows.next_cursor,
    )


def _state(
    service: ProjectsService, line_id: str, name: str, project_id: str, project_name: str
) -> LineState:
    stages = service.pipeline(line_id)
    urgent = [one for one in stages if one.status.state in _ATTENTION]
    return LineState(
        line_id=line_id,
        name=name,
        project_id=project_id,
        project_name=project_name,
        now=_now(stages),
        attention=sorted(urgent, key=lambda one: _ATTENTION.index(one.status.state)),
    )


def _now(stages: Sequence[StageReport]) -> StageReport:
    running = [one for one in stages if one.status.state is StageState.RUNNING]
    done = [one for one in stages if one.reported is StageState.DONE]
    return (running or done or stages[:1])[-1]
