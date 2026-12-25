"""The net savings of a month for finance: a page to read and print, and a table.

The method is on the first page (FIN-3). The page has no scripts and loads nothing, and every text
from outside is escaped.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime
from html import escape

from nx_engine import __version__
from nx_engine.contracts.cost import DeductionKind, NetSaving, SavingState
from nx_engine.contracts.fit import CostBaseline
from nx_engine.contracts.pricing import Money

from ..finance.files import NOT_ASSIGNED, cell_name, write_csv
from ..finance.month import day_in_words
from .service import LineInMonth, SavingsMonth

NAMES = {
    DeductionKind.TRAINING: "Training",
    DeductionKind.EXAMPLES: "Making training examples",
    DeductionKind.EVALUATION: "Evaluation",
    DeductionKind.IDLE_GPUS: "GPUs that waited",
    DeductionKind.FAILED_ANSWERS: "Failed answers and repeats",
    DeductionKind.LOST_CACHE: "Lost prompt cache",
}
STATES = {
    SavingState.REPORTED: "reported",
    SavingState.NO_BASELINE: "no baseline",
    SavingState.TRAFFIC_UNKNOWN: "requests not known",
}
NOT_AVAILABLE = "not available"

HEADER = (
    "month",
    "month_is_over",
    "project_id",
    "project",
    "model_line_id",
    "model_line",
    "position",
    "item",
    "amount",
    "currency",
    "note",
)

_CSS = """
:root{color-scheme:light}
body{margin:0 auto;max-width:60rem;padding:1.5rem;background:#fff;color:#191919;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
h1{font-size:1.6rem;line-height:1.25;margin:0 0 .5rem}h2{font-size:1.15rem;margin:2rem 0 .5rem}
table{border-collapse:collapse;width:100%;margin:.5rem 0}
th,td{text-align:start;vertical-align:top;padding:.35rem .75rem .35rem 0;
border-bottom:1px solid #e2e2de;overflow-wrap:break-word}
.n{text-align:end;white-space:nowrap;font-variant-numeric:tabular-nums}
.sum td{font-weight:600;border-top:2px solid #191919}
.note{border:1px solid #b9b9b3;border-inline-start-width:4px;padding:.5rem .75rem;margin:.75rem 0}
.quiet{color:#5a5a57}section{margin-top:3rem}li{margin:.35rem 0}
@media print{body{max-width:none;padding:0;font-size:11pt}section{break-before:page;margin-top:0}
h2{break-after:avoid}tr,.note{break-inside:avoid}}
"""
_POLICY = "default-src 'none'; style-src 'unsafe-inline'"


# --- The method -------------------------------------------------------------------------------------


def method(spread_months: int) -> tuple[tuple[str, str], ...]:
    """Every rule behind the numbers, in the words of the first page."""
    spread = (
        "All of it counts in the month in which it was paid."
        if spread_months == 1
        else f"Each cost is spread over {spread_months} months in equal parts, beginning with the "
        "month in which it was paid. So a month can carry a part of an earlier training."
    )
    return (
        (
            "Cost before",
            "What the same requests would have cost with the model that did the work before. The "
            "prices are those of the baseline, which was frozen with a date and never changes. Only "
            "requests that the tuned model answered count.",
        ),
        (
            "Cost of the answers",
            "What the cost ledger has for these answers: the requests, and the GPU time in which the "
            "model server worked. When model lines share a server, this time is split by their "
            "tokens.",
        ),
        (
            "Training, examples and evaluation",
            f"What it cost to make the model. {spread}",
        ),
        (
            "GPUs that waited",
            "GPU time in which the model server ran and had no request. When model lines share a "
            "server, each of them carries an equal part, because each of them kept it running.",
        ),
        (
            "Failed answers and repeats",
            "Requests that failed or broke off count with their share of the tokens. When another "
            "model answered instead, only what it cost more than the model before counts. When it "
            "cost less, that is no saving of the tuned model.",
        ),
        (
            "Lost prompt cache",
            "The model before read a part of its input from a cache, at a lower price. The baseline "
            "says how much. What the tuned model does not read from a cache is lost.",
        ),
        (
            "Not available",
            "Nobody measured it. It is never counted as zero without a word: the cost is then in "
            "another line of the same statement, or a note says that it is missing.",
        ),
        (
            "Amounts",
            "Each line of a statement is rounded once, to a cent, and to six digits when all of it "
            "is below one unit of the currency. Gross and net are calculated from the rounded lines, "
            "so they add up exactly. No currency is converted.",
        ),
        ("Months", "They begin and end at 00:00 UTC."),
    )


# --- The page ---------------------------------------------------------------------------------------


def page(found: SavingsMonth) -> str:
    title = f"Net savings in {found.month.words}"
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            f"<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>",
            f"<h1>{escape(title)}</h1>",
            *_first_page(found),
            *_all_lines(found),
            *(text for one in found.lines for text in _one_line(one)),
            "</main></body></html>\n",
        ]
    )


def _first_page(found: SavingsMonth) -> Iterator[str]:
    yield f'<p class="quiet">Made {_when(found.made_at)} with Nx FineTuningApp {__version__}.</p>'
    if not found.is_over:
        yield _note(
            "This month is not over. The answers count up to the time above, and the cost of making "
            "the model with its part of the whole month."
        )
    yield "<h2>How this is calculated</h2>"
    yield (
        "<p>Gross saving = cost before - cost of the answers.<br>"
        "Net saving = gross saving - each deduction that is listed.</p>"
    )
    rows = (
        f'<tr><th scope="row">{escape(name)}</th><td>{escape(text)}</td></tr>'
        for name, text in method(found.spread_months)
    )
    yield f"<table><tbody>{''.join(rows)}</tbody></table>"


def _all_lines(found: SavingsMonth) -> Iterator[str]:
    yield "<section><h2>All model lines</h2>"
    if not found.lines:
        yield "<p>No model line had costs or requests in this month.</p></section>"
        return
    yield "<p>A model line that lost money comes first.</p>"
    rows = [
        _row(
            escape(one.line.label),
            escape(one.project.label if one.project else NOT_ASSIGNED),
            _amount(one.found.saving.gross),
            _amount(_deducted(one.found.saving)),
            _net(one.found.saving),
        )
        for one in found.lines
    ]
    rows += [
        _row(
            f"Sum of {total.lines} model line{'' if total.lines == 1 else 's'}",
            "",
            _amount(total.gross),
            _amount(total.gross - total.net),
            f"{'At most ' if total.is_at_most else ''}{_amount(total.net)}",
            name="sum",
        )
        for total in found.sums
    ]
    head = ("Model line", "Project", "Gross saving", "Deductions", "Net saving")
    yield _table(head, rows, numbers=3)
    yield "</section>"


def _one_line(one: LineInMonth) -> Iterator[str]:
    saving = one.found.saving
    yield f"<section><h2>{escape(one.line.label)}</h2>"
    yield f"<p>{escape(saving.reason)}</p>"
    for caveat in saving.caveats:
        yield _note(caveat.text)
    if saving.net is not None:
        rows = [
            _row(escape(name), _amount(amount), escape(note), name="sum" if is_sum else "")
            for name, amount, note, is_sum in statement(saving)
        ]
        yield _table(("", "Amount", "What it is"), rows, numbers=1, first=1)
    if one.found.baseline is not None:
        yield f'<p class="quiet">{escape(_baseline(one.found.baseline))}</p>'
    if one.found.made:
        rows = [
            _row(
                NAMES[part.kind],
                part.paid_in.words,
                _amount(Money.from_picos(part.total, one.found.currency or "")),
                f"{part.number}",
                _amount(Money.from_picos(part.part, one.found.currency or "")),
            )
            for part in one.found.made
        ]
        yield "<h2>What making the model cost</h2>"
        head = ("For", "Paid in", "Paid", "Month of the spread", "Part of this month")
        yield _table(head, rows, numbers=3)
    yield "</section>"


def statement(saving: NetSaving) -> Iterator[tuple[str, Money | None, str, bool]]:
    """The lines of a statement, in order: name, amount, note, and whether it is a sum."""
    yield "Cost before", saving.old_cost, f"{saving.requests:,} requests", False
    unknown = "" if saving.answers_cost else "Nobody knows it yet, so it is not in the net saving."
    yield "Cost of the answers", _minus(saving.answers_cost), unknown, False
    yield "Gross saving", saving.gross, "", True
    for one in saving.deductions:
        yield NAMES[one.kind], _minus(one.amount), one.detail, False
    yield "Net saving", saving.net, "At most" if saving.is_at_most else "", True


def _baseline(one: CostBaseline) -> str:
    cached = (
        f"{Money(one.cached_input_micros, one.currency).show()} for cached input, "
        if one.cached_input_micros is not None
        else ""
    )
    source = f" Source: {one.source_url}." if one.source_url else ""
    return (
        f"Baseline {one.number}: {one.model}, bought as {one.path}, for 1M tokens "
        f"{Money(one.input_micros, one.currency).show()} for input, {cached}"
        f"{Money(one.output_micros, one.currency).show()} for output. Frozen "
        f"{day_in_words(one.frozen_at.astimezone(UTC).date())} by {one.frozen_by}. The price was "
        f"read on {day_in_words(one.read_on)}.{source}"
    )


# --- The table --------------------------------------------------------------------------------------


def table(found: SavingsMonth) -> str:
    """One row for each line of each statement. Costs are below zero, so that the rows from "Cost
    before" to the last deduction add up to "Net saving"."""
    rows: list[list[object]] = []
    for one in found.lines:
        saving = one.found.saving
        start: list[object] = [
            str(found.month),
            "yes" if found.is_over else "no",
            one.project.id if one.project else "",
            cell_name(one.project.label if one.project else NOT_ASSIGNED),
            one.line.id,
            cell_name(one.line.label),
        ]
        if saving.net is None:
            rows.append(
                [*start, 1, "Net saving", "", "", f"{STATES[saving.state]}. {saving.reason}"]
            )
            continue
        missing = " ".join(caveat.text for caveat in saving.caveats)
        for position, (name, amount, note, _) in enumerate(statement(saving), 1):
            is_net = name == "Net saving"
            rows.append(
                [
                    *start,
                    position,
                    name,
                    "" if amount is None else f"{amount.to_decimal():f}",
                    saving.net.currency,
                    " ".join(
                        it
                        for it in (
                            NOT_AVAILABLE + "." if amount is None else "",
                            f"{note}." if is_net and note else note,
                            missing if is_net else "",
                        )
                        if it
                    ),
                ]
            )
    return write_csv(HEADER, rows)


# --- Small pieces -----------------------------------------------------------------------------------


def _deducted(saving: NetSaving) -> Money | None:
    return None if saving.gross is None or saving.net is None else saving.gross - saving.net


def _minus(amount: Money | None) -> Money | None:
    return None if amount is None else -amount


def _net(saving: NetSaving) -> str:
    if saving.net is None:
        return escape(STATES[saving.state].capitalize())
    return f"{'At most ' if saving.is_at_most else ''}{_amount(saving.net)}"


def _amount(amount: Money | None) -> str:
    return NOT_AVAILABLE.capitalize() if amount is None else amount.show()


def _when(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%d at %H:%M} UTC"


def _note(text: str) -> str:
    return f'<p class="note">{escape(text)}</p>'


def _row(*cells: str, name: str = "") -> tuple[str, Sequence[str]]:
    return name, cells


def _table(
    head: Sequence[str],
    rows: Iterable[tuple[str, Sequence[str]]],
    *,
    numbers: int,
    first: int | None = None,
) -> str:
    """``numbers`` columns stand on the right side. They begin at ``first``, or are the last ones."""
    begin = len(head) - numbers if first is None else first
    kind = [' class="n"' if begin <= n < begin + numbers else "" for n in range(len(head))]
    names = "".join(f'<th scope="col"{kind[n]}>{escape(it)}</th>' for n, it in enumerate(head))
    body = "".join(
        f"<tr{f' class="{name}"' if name else ''}>"
        f"{''.join(f'<td{kind[n]}>{cell}</td>' for n, cell in enumerate(cells))}</tr>"
        for name, cells in rows
    )
    return f"<table><thead><tr>{names}</tr></thead><tbody>{body}</tbody></table>"
