"""Months for finance: what they hold, closing them, the codes, and the rule that counts lines."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import Activity, BudgetScope, CostError, EntryPage
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.core import db

from .. import ledger
from ..models import CodeRow, CountingRuleRow, EntryRow, LiveTimeRow, MonthRow
from ..names import CostOwner, names
from ..views import money
from . import charges, counting, files
from .charges import Charge, Closing, Part, Sum
from .live import LiveTimes, read_live_times
from .month import Month, day_in_words
from .reports import (
    CodeKind,
    CostCharge,
    CostCountingRule,
    CostExactAmount,
    CostLineCount,
    CostMonthReport,
    CostMonthSummary,
    CostRunCount,
    LineCountsWhen,
    RunKind,
)

CODE_LENGTH = 100

type Codes = dict[tuple[CodeKind, str], str]


@dataclass(frozen=True, slots=True)
class MonthInList:
    month: Month
    closed_at: datetime | None
    summary: CostMonthSummary
    cannot_close: CostError | None


@dataclass(frozen=True, slots=True)
class Comparison:
    """The file of a month beside the ledger, for one currency."""

    currency: str
    ledger: Decimal
    """What occurred in the month, by all that the ledger knows now."""
    added_late: Decimal
    """From earlier months. It arrived after they were closed."""
    moved_on: Decimal
    """From this month. It arrived after this month was closed, and is in a later file."""
    file: Decimal

    @property
    def is_equal(self) -> bool:
        return self.ledger + self.added_late - self.moved_on == self.file


@dataclass(frozen=True, slots=True)
class MonthOpened:
    month: Month
    report: CostMonthReport
    costs_file: str
    lines_file: str
    comparison: list[Comparison]
    cannot_close: CostError | None


class Finance:
    def __init__(
        self,
        projects: Projects,
        audit: Audit,
        live: LiveTimes,
        now: Callable[[], datetime],
    ) -> None:
        self._projects = projects
        self._audit = audit
        self._now = now
        self.live = live

    # months

    def months(self) -> list[MonthInList]:
        """From the first month with a cost to the present one, newest first."""
        now = self._now()
        with db.read_session() as session:
            closed = {Month.read(row.month): row for row in session.scalars(select(MonthRow))}
            month, last, found = _first_month(session, now), Month.of(now), []
            rule = _read_rule(session)
            while month <= last:
                row = closed.get(month)
                found.append(
                    MonthInList(
                        month=month,
                        closed_at=row.closed_at if row else None,
                        summary=CostMonthSummary.model_validate(row.summary)
                        if row
                        else self._summary(session, _part(session, month, now), rule, now),
                        cannot_close=_cannot_close(session, month, now),
                    )
                )
                month = month.next()
        return found[::-1]

    def open(self, month: Month) -> MonthOpened:
        """Everything about one month, as it was at one moment."""
        with db.read_session() as session:
            row = session.get(MonthRow, str(month))
            if row is not None:
                report = CostMonthReport.model_validate_json(row.report)
                costs_file, lines_file = row.costs_file, row.lines_file
            else:
                report = self._report(session, month, closed_at=None)
                costs_file, lines_file = files.costs_file(report), files.lines_file(report)
            return MonthOpened(
                month=month,
                report=report,
                costs_file=costs_file,
                lines_file=lines_file,
                comparison=self._compare(session, month, costs_file),
                cannot_close=_cannot_close(session, month, self._now()),
            )

    def costs_file(self, month: Month, wanted: dict[str, str]) -> str:
        """The file for the finance system. A closed month gives the same bytes every time."""
        with db.read_session() as session:
            row = session.get(MonthRow, str(month))
            file = row.costs_file if row else files.costs_file(self._report(session, month, None))
        return files.only(file, wanted)

    def lines_file(self, month: Month) -> str:
        with db.read_session() as session:
            row = session.get(MonthRow, str(month))
            return row.lines_file if row else files.lines_file(self._report(session, month, None))

    def close(self, month: Month) -> None:
        """Make a month final. There is no way back: what comes later goes into the next month."""
        self.live.catch_up()
        with db.session() as session:
            _wait_for_other_writers(session)
            now = self._now()
            if (refusal := _cannot_close(session, month, now)) is not None:
                raise refusal
            through = charges.last_sequence(session)
            report = self._report(session, month, closed_at=now)
            row = MonthRow(
                month=str(month),
                closed_at=now,
                through_sequence=through,
                summary=report.summary.model_dump(mode="json"),
                report=report.model_dump_json(),
                costs_file=files.costs_file(report),
                lines_file=files.lines_file(report),
            )
            session.add(row)
            self._audit.record(
                "cost.month_closed",
                "month",
                row.month,
                {
                    "entry_count": report.summary.entries,
                    "open_entry_count": report.summary.open_entries,
                    "counted_lines": report.summary.counted_lines,
                    "costs_file_sha256": digest(row.costs_file),
                    "lines_file_sha256": digest(row.lines_file),
                },
                session=session,
            )

    def late_entries(self, month: Month, cursor: str | None, limit: int) -> EntryPage:
        """The costs of earlier, closed months that are in this one."""
        with db.read_session() as session:
            late = _part(session, month, self._now()).late
            return ledger.read_page(session, None, cursor, limit, also=late)

    # the codes of the customer

    def codes(self) -> list[tuple[CodeKind, str, str]]:
        """Everything that can have a code: kind, value and code. An empty value is "not assigned"."""
        with db.read_session() as session:
            codes = _read_codes(session)
            seen = charges.owners_seen(session)
        projects = self._projects.list_projects(include_archived=True)
        values: dict[CodeKind, set[str | None]] = {
            CodeKind.BUSINESS_UNIT: {
                *seen["business_unit"],
                *(it.business_unit for it in projects),
            },
            CodeKind.COST_CENTRE: {*seen["cost_centre"], *(it.cost_centre for it in projects)},
            CodeKind.ACTIVITY: {activity.value for activity in Activity},
        }
        for kind, value in codes:
            values[kind].add(value)
        found = []
        for kind, known in values.items():
            if kind is not CodeKind.ACTIVITY:
                known = known | {""}
            found += [
                (kind, value, codes.get((kind, value), ""))
                for value in sorted((it or "" for it in known), key=lambda it: (it == "", it))
            ]
        return list(dict.fromkeys(found))

    def set_code(self, kind: CodeKind, value: str, code: str) -> None:
        """An empty code takes it away. Closed months keep the code that they were closed with."""
        code = code.strip()
        if code and (len(code) > CODE_LENGTH or not code[0].isalnum() or not code.isprintable()):
            raise CostError(
                "code_not_usable",
                f"“{code[:40]}” cannot be a code.",
                f"Begin with a letter or a digit, and use at most {CODE_LENGTH} characters on one "
                "line. A spreadsheet could take a code that begins with a sign for a formula.",
            )
        if kind is CodeKind.ACTIVITY and value not in set(Activity):
            raise CostError(
                "kind_of_work_unknown",
                f"“{value[:40]}” is not a kind of work that the ledger knows.",
                "Choose one of the list.",
            )
        with db.session() as session:
            row = session.get(CodeRow, (kind.value, value))
            before = row.code if row else ""
            if code == before:
                return
            if row is None:
                session.add(
                    CodeRow(kind=kind.value, value=value, code=code, changed_at=self._now())
                )
            elif code:
                row.code, row.changed_at = code, self._now()
            else:
                session.delete(row)
            self._audit.record(
                "cost.code_changed",
                "cost_code",
                f"{kind.value}:{value}"[:200],
                {"old_code": before or None, "new_code": code or None},
                session=session,
            )

    # the rule

    def rule(self) -> CostCountingRule:
        with db.read_session() as session:
            return _read_rule(session)

    def set_rule(self, rule: CostCountingRule) -> CostCountingRule:
        """The new rule holds for every month that is still open."""
        with db.session() as session:
            before = _read_rule(session)
            if rule == before:
                return rule
            row = session.scalar(select(CountingRuleRow))
            if row is None:
                row = CountingRuleRow(id="rule")
                session.add(row)
            row.line_counts_when = rule.line_counts_when.value
            row.at_least_days = rule.at_least_days
            row.count_retrains = rule.count_retrains
            row.count_experiments = rule.count_experiments
            row.changed_at = self._now()
            self._audit.record(
                "cost.counting_rule_changed",
                "counting_rule",
                "rule",
                {
                    **{
                        f"old_{name}": value
                        for name, value in before.model_dump(mode="json").items()
                    },
                    **{
                        f"new_{name}": value for name, value in rule.model_dump(mode="json").items()
                    },
                },
                category=AuditCategory.POLICY_CHANGE,
                session=session,
            )
        return rule

    # inside

    def _compare(self, session: Session, month: Month, file: str) -> list[Comparison]:
        """Whether the file adds up to the ledger. The file is read like a stranger would read it,
        and the ledger is added up on its own."""
        part = _part(session, month, self._now())
        occurred = [EntryRow.occurred_at >= month.start, EntryRow.occurred_at < month.end]
        in_file = files.amounts_in(file)
        known = _decimals(charges.read_sum(session, occurred))
        kept = _decimals(charges.read_sum(session, [*part.where, *occurred]))
        late = _decimals(charges.read_sum(session, part.late))
        zero = Decimal(0)
        return [
            Comparison(
                currency=currency,
                ledger=known.get(currency, zero),
                added_late=late.get(currency, zero),
                moved_on=known.get(currency, zero) - kept.get(currency, zero),
                file=in_file.get(currency, zero),
            )
            for currency in sorted({*in_file, *known, *late})
        ]

    def _report(
        self, session: Session, month: Month, closed_at: datetime | None
    ) -> CostMonthReport:
        now = closed_at or self._now()
        part = _part(session, month, now)
        rule, codes = _read_rule(session), _read_codes(session)
        project_name = names(self._projects, BudgetScope.PROJECT)
        line_name = names(self._projects, BudgetScope.LINE)
        live = read_live_times(session, month)
        # a deleted line is still known by the name that it had while it was live
        old_names = {time.line.id: time.line.label for time in live}

        def line_owner(line_id: str | None) -> CostOwner | None:
            if line_id is None:
                return None
            name = line_name(line_id)
            return CostOwner(
                id=line_id, label=old_names.get(line_id, name) if name == line_id else name
            )

        def project_owner(project_id: str | None) -> CostOwner | None:
            return CostOwner(id=project_id, label=project_name(project_id)) if project_id else None

        rows = charges.read_charges(session, part)
        runs = charges.read_runs(session, part)
        lines = counting.count_lines(rule, month, now, self._lines(), live)
        counted_runs = counting.count_runs(
            rule,
            month,
            now,
            runs,
            live,
            {run.line_id: line_owner(run.line_id) for run in runs},
            {run.project_id: project_owner(run.project_id) for run in runs},
        )
        return CostMonthReport(
            month=str(month),
            closed_at=closed_at,
            summary=_sum_up(
                charges.read_sum(session, part.where, part.through), lines, counted_runs
            ),
            charges=[
                _show_charge(row, codes, project_owner(row.project_id), line_owner(row.line_id))
                for row in rows
            ],
            rule=rule,
            rule_text=counting.in_words(rule),
            lines=lines,
            runs=counted_runs,
            live_times_known=self.live.known,
        )

    def _summary(
        self, session: Session, part: Part, rule: CostCountingRule, now: datetime
    ) -> CostMonthSummary:
        live = read_live_times(session, part.month)
        lines = counting.count_lines(rule, part.month, now, [], live)
        runs = counting.count_runs(
            rule, part.month, now, charges.read_runs(session, part), live, {}, {}
        )
        return _sum_up(charges.read_sum(session, part.where, part.through), lines, runs)

    def _lines(self) -> list[counting.KnownLine]:
        return [
            counting.KnownLine(
                CostOwner(id=line.id, label=line.name),
                CostOwner(id=project.id, label=project.name),
                line.created_at,
            )
            for project in self._projects.list_projects(include_archived=True)
            for line in self._projects.list_lines(project.id, include_archived=True)
        ]


def digest(file: str) -> str:
    return sha256(file.encode()).hexdigest()


# --------------------------------------------------------------------------- which month


def _last_closing(session: Session, before: Month | None = None) -> Closing | None:
    query = select(MonthRow).order_by(MonthRow.month.desc()).limit(1)
    if before is not None:
        query = query.where(MonthRow.month < str(before))
    row = session.scalar(query)
    return Closing(Month.read(row.month), row.through_sequence) if row else None


def _first_month(session: Session, now: datetime) -> Month:
    if (first := session.scalar(select(func.min(MonthRow.month)))) is not None:
        return Month.read(first)
    times = (charges.first_time(session), session.scalar(select(func.min(LiveTimeRow.started_at))))
    return Month.of(min([now, *(time for time in times if time is not None)]))


def _first_open(session: Session, now: datetime) -> Month:
    last = _last_closing(session)
    return last.month.next() if last else _first_month(session, now)


def _part(session: Session, month: Month, now: datetime) -> Part:
    row = session.get(MonthRow, str(month))
    if row is not None:
        return Part(month, _last_closing(session, month), row.through_sequence)
    is_next = month == _first_open(session, now)
    return Part(month, _last_closing(session) if is_next else None, takes_late=is_next)


def _cannot_close(session: Session, month: Month, now: datetime) -> CostError | None:
    """Why this month cannot be closed now, with the next step."""
    if session.get(MonthRow, str(month)) is not None:
        return CostError(
            "month_closed",
            f"{month.words} is closed already.",
            "Save its files. A later cost or correction goes into the next month.",
            status=409,
        )
    first = _first_open(session, now)
    if month < first:
        return CostError(
            "month_before_first",
            f"{month.words} is before the first month of the ledger.",
            f"Begin with {first.words}.",
            status=409,
        )
    if now < month.end:
        return CostError(
            "month_not_over",
            f"{month.words} is not over yet.",
            f"Close it on {day_in_words(month.end.date())} or later. Months end at 00:00 UTC.",
            status=409,
        )
    if month != first:
        return CostError(
            "earlier_month_open",
            f"{first.words} is still open, and months are closed in order.",
            f"Close {first.words} first.",
            status=409,
        )
    return None


def _wait_for_other_writers(session: Session) -> None:
    """SQLite has one writer at a time. PostgreSQL has many, and an entry that is on its way could
    get a lower number than the last one that this month holds."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("LOCK TABLE cost_entries IN SHARE MODE"))


# --------------------------------------------------------------------------- between the two


def _read_codes(session: Session) -> Codes:
    return {(CodeKind(row.kind), row.value): row.code for row in session.scalars(select(CodeRow))}


def _read_rule(session: Session) -> CostCountingRule:
    row = session.scalar(select(CountingRuleRow))
    if row is None:
        return CostCountingRule()
    return CostCountingRule(
        line_counts_when=LineCountsWhen(row.line_counts_when),
        at_least_days=row.at_least_days,
        count_retrains=row.count_retrains,
        count_experiments=row.count_experiments,
    )


def _exact(amount: Money) -> str:
    return f"{amount.to_decimal():f}"


def _decimals(total: Sum) -> dict[str, Decimal]:
    return {amount.currency: amount.to_decimal() for amount in total.amounts}


def _sum_up(
    total: Sum, lines: Sequence[CostLineCount], runs: Iterable[CostRunCount]
) -> CostMonthSummary:
    counted = [run.kind for run in runs if run.counts]
    return CostMonthSummary(
        amounts=[money(amount) for amount in total.amounts],
        exact_amounts=[
            CostExactAmount(exact=_exact(amount), currency=amount.currency)
            for amount in total.amounts
        ],
        entries=total.entries,
        corrections=total.corrections,
        open_entries=total.open_entries,
        counted_lines=sum(line.counts for line in lines),
        counted_retrains=counted.count(RunKind.RETRAIN),
        counted_experiments=counted.count(RunKind.EXPERIMENT),
    )


def _show_charge(
    row: Charge, codes: Codes, project: CostOwner | None, line: CostOwner | None
) -> CostCharge:
    amount = row.amount
    return CostCharge(
        original_month=str(row.original_month),
        business_unit=row.business_unit,
        business_unit_code=codes.get((CodeKind.BUSINESS_UNIT, row.business_unit or ""), ""),
        cost_centre=row.cost_centre,
        cost_centre_code=codes.get((CodeKind.COST_CENTRE, row.cost_centre or ""), ""),
        project=project,
        line=line,
        activity=row.activity,
        activity_code=codes.get((CodeKind.ACTIVITY, row.activity.value), ""),
        entries=row.entries,
        corrections=row.corrections,
        open_entries=row.open_entries,
        amount=money(amount) if amount else None,
        exact_amount=_exact(amount) if amount else None if row.is_unknown else "0",
        currency=amount.currency if amount else None,
    )
