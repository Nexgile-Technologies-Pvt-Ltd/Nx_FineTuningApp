"""The figures of the home screen as a file for a spreadsheet. The same figures give the same bytes."""

from __future__ import annotations

import csv
import io

from nx_engine.contracts.pricing import Money, TokenPrice

from .home import Names
from .value import RowKey, Sums, Value
from .value_words import KIND_WORDS

HEADER = (
    "row",
    "project",
    "model_line",
    "model",
    "kind",
    "requests",
    "input_tokens",
    "output_tokens",
    "gpu_hours",
    "cost",
    "cost_currency",
    "requests_without_price",
    "compared_requests",
    "cost_with_baseline",
    "cost_of_compared",
    "saving",
    "saving_currency",
    "period_from",
    "period_to",
    "time_zone",
    "baseline",
    "baseline_price",
    "rates",
    "test_requests",
    "sample_data",
)


def write(value: Value, names: Names, *, include_tests: bool, made_up: bool) -> str:
    """One row for each model and currency, and then the totals. The amounts have all their digits,
    so that the rows add up to the totals."""
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(HEADER)
    days = value.period.days
    about = [
        days.first.isoformat(),
        days.last.isoformat(),
        days.zone.key,
        _cell(value.settings.baseline.model) if value.settings.baseline else "",
        _prices(value),
        _rates(value),
        "included" if include_tests else "left out",
        "yes" if made_up else "no",
    ]
    for key, sums in value.rows.items():
        writer.writerows([*row, *about] for row in _rows("model", _owner(key, names), sums, value))
    writer.writerows([*row, *about] for row in _rows("total", ["", "", "", ""], value.total, value))
    return text.getvalue()


def _owner(key: RowKey, names: Names) -> list[str]:
    project = key.project_id or (names.project_of(key.line_id) if key.line_id else None)
    return [
        _cell(names.project(project)) if project else "",
        _cell(names.line(key.line_id)) if key.line_id else "",
        _cell(key.target_id if key.is_gpu else names.model(key.target_id)) if key.target_id else "",
        "GPU" if key.is_gpu else KIND_WORDS[key.kind],
    ]


def _rows(name: str, owner: list[str], sums: Sums, value: Value) -> list[list[object]]:
    """A second currency gets a row of its own, in which every count is empty. So a column can be
    added up without counting anything twice."""
    amounts = sums.amounts()
    first = amounts[0] if amounts else None
    is_compared = value.currency is not None and sums.is_compared
    rows: list[list[object]] = [
        [
            name,
            *owner,
            sums.requests,
            sums.input_tokens,
            sums.output_tokens,
            f"{sums.gpu_seconds / 3600:.4f}" if sums.gpu_seconds else "",
            _exact(first),
            first.currency if first else "",
            sums.requests_without_price,
            sums.compared,
            _picos(sums.would_cost, value) if is_compared else "",
            _picos(sums.did_cost, value) if is_compared else "",
            _picos(sums.saving, value) if is_compared else "",
            value.currency if is_compared else "",
        ]
    ]
    for amount in amounts[1:]:
        rows.append(
            [name, *owner, "", "", "", "", _exact(amount), amount.currency, *[""] * 6],
        )
    return rows


def _exact(amount: Money | None) -> str:
    return f"{amount.to_decimal():f}" if amount is not None else ""


def _picos(picos: int, value: Value) -> str:
    assert value.currency is not None
    return _exact(Money.from_picos(picos, value.currency))


def _prices(value: Value) -> str:
    return "; ".join(price_words(span.price) for span in value.prices if span.price is not None)


def price_words(price: TokenPrice) -> str:
    rate = price.rates[0]
    given = Money(rate.input_micros, price.currency).show()
    returned = Money(rate.output_micros, price.currency).show()
    return (
        f"{given} for 1M input tokens and {returned} for 1M output tokens, "
        f"from {price.starts_on.isoformat()}, read on {price.read_on.isoformat()}"
    )


def _rates(value: Value) -> str:
    settings = value.settings
    return "; ".join(
        f"1 {code} = {said.rate:f} {settings.currency}, read on {said.read_on.isoformat()}"
        for code, said in sorted(settings.rates.items())
    )


def _cell(text: str) -> str:
    """A spreadsheet runs a cell that starts like a formula, and people choose these names."""
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text
