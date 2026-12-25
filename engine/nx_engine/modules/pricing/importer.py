"""Read prices from a CSV file: first a preview, then the import.

One line is one rate. Lines for the same item, way of buying and start date belong to one price, so
a rate for longer prompts is a second line with ``over_input_tokens``.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum

from nx_engine.contracts.pricing import GpuPrice, PricingError, TokenRates, decimal_to_micros

from .service import (
    AnyPrice,
    NewPrice,
    PriceBook,
    check_new,
    describe,
    read_row,
    write_row,
)

COLUMNS = (
    "model",
    "gpu",
    "path",
    "currency",
    "starts_on",
    "read_on",
    "input",
    "output",
    "cached_input",
    "cache_write",
    "over_input_tokens",
    "hourly",
    "source_url",
    "source_note",
)
_NEEDED = ("path", "currency", "starts_on", "read_on")
MAX_LINES = 10_000
_ANY_TIME = datetime(2000, 1, 1, tzinfo=UTC)  # the preview is never saved


class RowState(StrEnum):
    NEW = "new"
    ALREADY_THERE = "already_there"  # the same price is in the book, so nothing happens
    NEEDS_CHOICE = "needs_choice"  # another price starts on the same day
    REFUSED = "refused"


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportRow:
    """One price from the file. ``lines`` are its line numbers, counted as in a spreadsheet."""

    lines: tuple[int, ...]
    state: RowState
    item: str
    summary: str = ""
    problem: str = ""
    next_step: str = ""
    existing: AnyPrice | None = None
    new: NewPrice | None = field(default=None, repr=False)


def preview(book: PriceBook, text: str, today: date) -> tuple[ImportRow, ...]:
    """What the import would do. Nothing is saved."""
    groups: dict[tuple[str, ...], list[tuple[int, Mapping[str, str]]]] = {}
    for line, values in _read(text):
        key = tuple(values[name] for name in ("model", "gpu", "path", "starts_on"))
        groups.setdefault(key, []).append((line, values))
    return tuple(_look_at(book, rows, today) for rows in groups.values())


def run(
    book: PriceBook, text: str, today: date, replace_lines: frozenset[int], reason: str
) -> list[AnyPrice]:
    """Import the file, all of it or nothing.

    ``replace_lines`` names the first line of each price that replaces the one in the book. Every
    other price that needs a choice stays out, so the old one is kept.
    """
    rows = preview(book, text, today)
    refused = [row for row in rows if row.state is RowState.REFUSED]
    if refused:
        first = refused[0]
        raise PricingError(
            "import_has_errors",
            f"{len(refused)} of {len(rows)} prices cannot be read. "
            f"The first is on line {first.lines[0]}: {first.problem}",
            "Correct the file and import it again. Nothing was saved.",
        )
    chosen: list[tuple[NewPrice, str | None]] = []
    for row in rows:
        assert row.new is not None
        if row.state is RowState.NEW:
            chosen.append((row.new, None))
        elif row.state is RowState.NEEDS_CHOICE and row.lines[0] in replace_lines:
            assert row.existing is not None
            chosen.append((row.new, row.existing.id))
    return book.add_all(chosen, reason)


def template() -> str:
    """An empty file with the right columns."""
    return ",".join(COLUMNS) + "\r\n"


def _read(text: str) -> list[tuple[int, Mapping[str, str]]]:
    # a spreadsheet may add a byte order mark, and uses ; where a comma is the decimal mark
    clean = text.removeprefix("\ufeff")
    first = clean.split("\n", 1)[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    reader = csv.DictReader(io.StringIO(clean, newline=""), delimiter=delimiter, strict=True)
    names = [(name or "").strip().lower() for name in reader.fieldnames or ()]
    missing = [name for name in _NEEDED if name not in names]
    unknown = [name for name in names if name not in COLUMNS]
    if missing or unknown or len(set(names)) != len(names):
        problem = f"Missing: {', '.join(missing)}." if missing else ""
        if unknown:
            problem += f" Not known: {', '.join(name or '(empty)' for name in unknown)}."
        raise PricingError(
            "import_columns",
            f"The columns of this file do not match. {problem}".strip(),
            f"Use these column names: {', '.join(COLUMNS)}.",
        )
    reader.fieldnames = names
    rows: list[tuple[int, Mapping[str, str]]] = []
    try:
        for raw in reader:
            extra = raw.pop(None, None)
            values = {name: (raw.get(name) or "").strip() for name in COLUMNS}
            if extra:
                values["_extra"] = "yes"
            if any(values.values()):
                rows.append((reader.line_num, values))
            if len(rows) > MAX_LINES:
                raise PricingError(
                    "import_too_long",
                    f"This file has more than {MAX_LINES:,} lines.",
                    "Split it into smaller files.",
                )
    except csv.Error as error:
        raise PricingError(
            "import_not_csv",
            f"Line {reader.line_num} is not valid CSV: {error}.",
            "Save the sheet as CSV again, then import that file.",
        ) from error
    if not rows:
        raise PricingError("import_empty", "This file has no prices.", "Add at least one line.")
    return rows


def _look_at(book: PriceBook, rows: list[tuple[int, Mapping[str, str]]], today: date) -> ImportRow:
    lines = tuple(line for line, _ in rows)
    item = rows[0][1]["model"] or rows[0][1]["gpu"]
    try:
        new = _build([values for _, values in rows])
        check_new(new, today)
        candidate = read_row(write_row(new, "preview", _ANY_TIME))
        existing = book.same_day(
            "gpu" if isinstance(candidate, GpuPrice) else "token", new.item, new.path, new.starts_on
        )
    except PricingError as error:
        return ImportRow(
            lines=lines,
            state=RowState.REFUSED,
            item=item,
            problem=error.detail,
            next_step=error.next_step,
        )
    if existing is None:
        state = RowState.NEW
    elif _same_price(existing) == _same_price(candidate):
        state = RowState.ALREADY_THERE
    else:
        state = RowState.NEEDS_CHOICE
    return ImportRow(
        lines=lines,
        state=state,
        item=item,
        summary=describe(candidate),
        existing=existing,
        new=new,
    )


def _same_price(price: AnyPrice) -> tuple[object, ...]:
    """All that makes two prices the same for the user."""
    amount = price.hourly_micros if isinstance(price, GpuPrice) else price.rates
    return (price.currency, price.starts_on, amount)


def _build(rows: list[Mapping[str, str]]) -> NewPrice:
    first = rows[0]
    if any("_extra" in row for row in rows):
        raise PricingError(
            "import_line",
            "This line has more values than the file has columns.",
            "Put text that holds a comma between double quotes.",
        )
    if bool(first["model"]) == bool(first["gpu"]):
        raise PricingError(
            "import_line",
            "A line needs either a model or a GPU.",
            "Fill in one of the two columns, and leave the other empty.",
        )
    for name in ("currency", "read_on", "source_url", "source_note"):
        if len({row[name] for row in rows}) > 1:
            raise PricingError(
                "import_line",
                f"The lines of one price have different values for {name}.",
                "Use the same value on each line, or another start date.",
            )
    hourly = None
    rates: list[TokenRates] = []
    if first["gpu"]:
        if len(rows) > 1:
            raise PricingError(
                "import_line", "This GPU price is in the file twice.", "Remove one of the lines."
            )
        hourly = decimal_to_micros(_filled(first, "hourly"))
    else:
        rates = sorted((_rate(row) for row in rows), key=lambda rate: rate.over_input_tokens)
    return NewPrice(
        item=first["model"] or first["gpu"],
        path=_filled(first, "path"),
        currency=_filled(first, "currency"),
        starts_on=_day(first, "starts_on"),
        read_on=_day(first, "read_on"),
        source_url=first["source_url"] or None,
        source_note=first["source_note"],
        rates=tuple(rates),
        hourly_micros=hourly,
    )


def _rate(row: Mapping[str, str]) -> TokenRates:
    if row["hourly"]:
        raise PricingError(
            "own_gpu_needs_hours",
            "A model has no hourly price.",
            "Enter the hourly price on a line for the GPU.",
        )
    over = row["over_input_tokens"] or "0"
    if not over.isascii() or not over.isdigit():
        raise PricingError(
            "import_line",
            f"“{over}” is not a number of tokens.",
            "Write a whole number without separators, such as 100000.",
        )
    return TokenRates(
        input_micros=decimal_to_micros(_filled(row, "input")),
        output_micros=decimal_to_micros(_filled(row, "output")),
        cached_input_micros=decimal_to_micros(row["cached_input"]) if row["cached_input"] else None,
        cache_write_micros=decimal_to_micros(row["cache_write"]) if row["cache_write"] else None,
        over_input_tokens=int(over),
    )


def _filled(row: Mapping[str, str], name: str) -> str:
    if not row[name]:
        # an empty price is not a price of zero
        raise PricingError(
            "import_line", f"The column {name} is empty.", "Fill it in, or remove the line."
        )
    return row[name]


def _day(row: Mapping[str, str], name: str) -> date:
    text = _filled(row, name)
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise PricingError(
            "import_line",
            f"“{text}” in the column {name} is not a date that the app can read for certain.",
            "Write the year first, such as 2026-12-25.",
        ) from error
