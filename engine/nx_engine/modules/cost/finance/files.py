"""The two files for the finance system. The same content always gives the same bytes."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from decimal import Decimal

from nx_engine.contracts.cost import Activity

from .reports import CostCharge, CostMonthReport, RunKind

NOT_ASSIGNED = "not assigned"

ACTIVITY_NAMES = {
    Activity.TRAINING: "training",
    Activity.GENERATION: "making examples",
    Activity.EVALUATION: "evaluation",
    Activity.SERVING: "answering requests",
}

COSTS_HEADER = (
    "month",
    "original_month",
    "business_unit_code",
    "business_unit",
    "cost_centre_code",
    "cost_centre",
    "project_id",
    "project",
    "model_line_id",
    "model_line",
    "kind_of_work_code",
    "kind_of_work",
    "costs",
    "corrections",
    "costs_without_price",
    "amount",
    "currency",
)

LINES_HEADER = (
    "month",
    "kind",
    "counts",
    "reason",
    "project_id",
    "project",
    "model_line_id",
    "model_line",
    "days_live",
    "versions",
    "run_id",
)

RUN_NAMES = {
    RunKind.FIRST_MODEL: "first model",
    RunKind.RETRAIN: "retrain",
    RunKind.EXPERIMENT: "experiment",
}


def costs_file(report: CostMonthReport) -> str:
    """One row for each kind of cost and owner. The amounts have all their digits, so that they add
    up to the ledger."""
    return write_csv(COSTS_HEADER, (_cost_row(report.month, charge) for charge in report.charges))


def _cost_row(month: str, charge: CostCharge) -> list[object]:
    return [
        month,
        charge.original_month,
        charge.business_unit_code,
        cell_name(charge.business_unit or NOT_ASSIGNED),
        charge.cost_centre_code,
        cell_name(charge.cost_centre or NOT_ASSIGNED),
        charge.project.id if charge.project else "",
        cell_name(charge.project.label if charge.project else NOT_ASSIGNED),
        charge.line.id if charge.line else "",
        cell_name(charge.line.label if charge.line else NOT_ASSIGNED),
        charge.activity_code,
        ACTIVITY_NAMES[charge.activity],
        charge.entries,
        charge.corrections,
        charge.open_entries,
        charge.exact_amount or "",
        charge.currency or "",
    ]


def lines_file(report: CostMonthReport) -> str:
    """What counts towards the price and what does not, with the reason."""
    rows: list[list[object]] = [
        [
            report.month,
            "model line",
            "yes" if line.counts else "no",
            line.reason,
            line.project.id,
            cell_name(line.project.label),
            line.line.id,
            cell_name(line.line.label),
            line.days_live,
            " ".join(line.versions),
            "",
        ]
        for line in report.lines
    ]
    rows += [
        [
            report.month,
            RUN_NAMES[run.kind],
            "yes" if run.counts else "no",
            run.reason,
            run.project.id if run.project else "",
            cell_name(run.project.label if run.project else NOT_ASSIGNED),
            run.line.id if run.line else "",
            cell_name(run.line.label if run.line else NOT_ASSIGNED),
            "",
            run.version or "",
            run.job_id,
        ]
        for run in report.runs
    ]
    return write_csv(LINES_HEADER, rows)


def only(file: str, wanted: dict[str, str]) -> str:
    """The rows for one business unit or cost centre. An empty text asks for "not assigned"."""
    if not wanted:
        return file
    rows = csv.reader(io.StringIO(file, newline=""))
    header = next(rows)
    cells = {header.index(name): cell_name(value or NOT_ASSIGNED) for name, value in wanted.items()}
    return write_csv(header, (row for row in rows if all(row[at] == cells[at] for at in cells)))


def amounts_in(file: str) -> dict[str, Decimal]:
    """Add up a file as the finance system would, to compare it with the ledger."""
    found: dict[str, Decimal] = {}
    for row in csv.DictReader(io.StringIO(file, newline="")):
        if row["currency"]:
            found[row["currency"]] = found.get(row["currency"], Decimal(0)) + Decimal(row["amount"])
    return found


def write_csv(header: Iterable[str], rows: Iterable[Iterable[object]]) -> str:
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(header)
    writer.writerows(rows)
    return text.getvalue()


def cell_name(text: str) -> str:
    """A spreadsheet runs a cell that starts like a formula, and people choose these names."""
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text
