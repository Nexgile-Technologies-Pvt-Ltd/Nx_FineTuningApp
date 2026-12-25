"""Turn a line of the file into one use, or into the reason why it cannot count."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from nx_engine.contracts.pricing import MICROS_PER_UNIT, PICOS_PER_MICRO

from .mapping import COUNTS, NAMES, UsageMapping, UsageRole
from .reading import SourceLine
from .values import (
    DateOrder,
    DecimalMark,
    Moment,
    UnreadableError,
    day_and_month,
    is_missing,
    read_count,
    read_moment,
    read_number,
    readings,
)

REASONS = {
    "no_date": "The line has no date",
    "date_not_understood": "The date cannot be read",
    "date_out_of_range": "The date is before 2015 or in the future",
    "date_order_open": "The date can be read in two ways",
    "number_not_understood": "A number cannot be read",
    "number_mark_open": "A number can be read in two ways",
    "count_not_whole": "A number of tokens or requests is not whole",
    "count_negative": "A number of tokens or requests is below zero",
    "cached_above_input": "More tokens are cached than there are input tokens",
    "currency_not_understood": "The currency is not a code of three letters, such as USD",
    "nothing_to_count": "The line has neither tokens nor spend",
    "too_many_values": "The line has more values than the first line has names",
    "not_json": "The line is not a JSON record",
    "line_too_long": "The line is longer than 64 MB",
}


@dataclass(slots=True)
class Use:
    """What one line says. None means that it does not say."""

    day: date
    task: str = ""
    agent: str = ""
    model: str = ""
    requests: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    output_assumed: bool = False
    cached: int = 0
    cache_write: int = 0
    spend_picos: int | None = None
    currency: str = ""


@dataclass(frozen=True, slots=True)
class Skipped:
    code: str
    example: str = ""
    """The cell that could not be read, cut short."""


_NO_LINES = (UsageRole.INPUT, UsageRole.OUTPUT, UsageRole.SPEND)
_PICOS = Decimal(MICROS_PER_UNIT * PICOS_PER_MICRO)


class Interpreter:
    """Applies one mapping to line after line."""

    def __init__(self, mapping: UsageMapping, today: date) -> None:
        self._mapping = mapping
        self._columns = {role: mapping.columns.get(role) for role in UsageRole}
        self._today = today
        self._share = (
            mapping.output_percent / 100
            if mapping.output_percent is not None and not mapping.columns.get(UsageRole.OUTPUT)
            else None
        )

    def moment(self, line: SourceLine) -> Moment:
        column = self._columns[UsageRole.DAY]
        if column is None:
            if self._mapping.day_for_all is None:
                raise UnreadableError("no_date")
            return Moment(self._mapping.day_for_all, None)
        moment = read_moment(
            line.values.get(column), self._mapping.date_order, self._mapping.time_zone
        )
        # One day of slack, because a zone can be ahead of UTC.
        if (moment.day - self._today).days > 1:
            raise UnreadableError("date_out_of_range")
        return moment

    def read(self, line: SourceLine) -> Use | Skipped:
        if line.problem:
            return Skipped(line.problem)
        role = UsageRole.DAY
        try:
            use = Use(self.moment(line).day)
            mark = self._mapping.decimal_mark
            counts: dict[UsageRole, int | None] = {}
            for role in COUNTS:
                column = self._columns[role]
                counts[role] = (
                    read_count(line.values.get(column), mark) if column is not None else None
                )
            role = UsageRole.SPEND
            spend = self._columns[UsageRole.SPEND]
            amount = read_number(line.values.get(spend), mark) if spend is not None else None
        except UnreadableError as error:
            return Skipped(str(error), self._example(line, role))

        if all(
            value is None for value in (counts[UsageRole.INPUT], counts[UsageRole.OUTPUT], amount)
        ):
            return Skipped("nothing_to_count")
        use.requests = counts[UsageRole.REQUESTS] if self._columns[UsageRole.REQUESTS] else 1
        use.cached = counts[UsageRole.CACHED] or 0
        use.cache_write = counts[UsageRole.CACHE_WRITE] or 0
        use.input_tokens = counts[UsageRole.INPUT]
        if use.input_tokens is not None and self._mapping.cached_is_extra:
            use.input_tokens += use.cached + use.cache_write
        if use.cached + use.cache_write > (use.input_tokens or 0):
            if use.input_tokens is not None:
                return Skipped("cached_above_input", self._example(line, UsageRole.CACHED))
            use.cached = use.cache_write = 0
        use.output_tokens = counts[UsageRole.OUTPUT]
        if self._share is not None and use.input_tokens is not None:
            use.output_tokens = round(use.input_tokens * self._share)
            use.output_assumed = True
        if amount is not None:
            use.spend_picos = int((amount * _PICOS).to_integral_value())
            currency = self._currency(line)
            if currency is None:
                return Skipped("currency_not_understood", self._example(line, UsageRole.CURRENCY))
            use.currency = currency
        use.task = self._name(line, UsageRole.TASK, self._mapping.task_for_all)
        use.agent = self._name(line, UsageRole.AGENT, None)
        use.model = self._name(line, UsageRole.MODEL, self._mapping.model_for_all)
        return use

    def _name(self, line: SourceLine, role: UsageRole, for_all: str | None) -> str:
        column = self._columns[role]
        if column is None:
            return for_all or ""
        value = line.values.get(column)
        return "" if value is None else " ".join(str(value).split())

    def _currency(self, line: SourceLine) -> str | None:
        column = self._columns[UsageRole.CURRENCY]
        if column is None:
            return self._mapping.currency
        code = str(line.values.get(column) or self._mapping.currency or "").strip().upper()
        return code if len(code) == 3 and code.isascii() and code.isalpha() else None

    def _example(self, line: SourceLine, role: UsageRole) -> str:
        column = self._columns[role]
        value = line.values.get(column) if column is not None else None
        text = "" if value is None else " ".join(str(value).split())
        return text if len(text) <= 40 else f"{text[:39]}…"


# --------------------------------------------------------------------------- what the sample shows


@dataclass(frozen=True, slots=True)
class Decision[T]:
    """How the cells of the sample are to be read."""

    choice: T | None
    """None when both ways fit, when the file mixes them, or when it makes no difference."""
    ask: bool
    examples: tuple[str, ...] = ()
    mixed: bool = False


def decide_mark(counts: Iterable[object], amounts: Iterable[object]) -> Decision[DecimalMark]:
    possible = set(DecimalMark)
    clear: dict[DecimalMark, str] = {}
    unclear: list[str] = []
    # An amount shows the mark more clearly than a count, so it comes first as an example.
    for value, whole in [*((v, False) for v in amounts), *((v, True) for v in counts)]:
        if not isinstance(value, str) or is_missing(value):
            continue
        found = readings(value)
        if whole:
            # Nobody writes tokens with three decimals, so 1,000 is one thousand and not one.
            largest = max(found.values(), default=None)
            found = {m: n for m, n in found.items() if n == largest and n == n.to_integral_value()}
        if len(found) == 1:
            only = next(iter(found))
            possible &= {only}
            clear.setdefault(only, value.strip())
        elif len(set(found.values())) == 2:
            unclear.append(value.strip())
    if len(clear) == 2:
        return Decision(None, True, tuple(clear.values()), mixed=True)
    if len(clear) == 1:
        mark, example = next(iter(clear.items()))
        return Decision(mark, False, (example, *unclear[:2]))
    return Decision(None, bool(unclear), tuple(unclear[:3]))


def decide_order(dates: Iterable[object]) -> Decision[DateOrder]:
    clear: dict[DateOrder, str] = {}
    unclear: list[str] = []
    for value in dates:
        numbers = day_and_month(value) if isinstance(value, str) else None
        if numbers is None:
            continue
        one, two = numbers
        text = str(value).strip()
        if one > 12 >= two:
            clear.setdefault(DateOrder.DAY_FIRST, text)
        elif two > 12 >= one:
            clear.setdefault(DateOrder.MONTH_FIRST, text)
        elif one != two:
            unclear.append(text)
    if len(clear) == 2:
        return Decision(None, True, tuple(clear.values()), mixed=True)
    if len(clear) == 1:
        order, example = next(iter(clear.items()))
        return Decision(order, False, (example, *unclear[:2]))
    return Decision(None, bool(unclear), tuple(unclear[:3]))


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    """Something the file leaves open. The import waits for the answer when ``needed`` is set."""

    code: str
    text: str
    needed: bool
    examples: tuple[str, ...] = ()


def questions(mapping: UsageMapping, sample: Sequence[SourceLine]) -> tuple[Question, ...]:
    """What the user has to decide, the needed answers first."""
    asked: list[Question] = []

    def ask(code: str, text: str, *, needed: bool = True, examples: tuple[str, ...] = ()) -> None:
        asked.append(Question(code=code, text=text, needed=needed, examples=examples))

    def cells(*roles: UsageRole) -> list[object]:
        names = [mapping.columns[role] for role in roles if role in mapping.columns]
        return [line.values.get(name) for line in sample for name in names]

    if not any(role in mapping.columns for role in _NO_LINES):
        ask(
            "nothing_chosen",
            "Choose the column with the input tokens, the output tokens or the spend.",
        )
    if UsageRole.DAY not in mapping.columns and mapping.day_for_all is None:
        ask(
            "day",
            "The file has no dates. Give one day for all lines, such as the last day of the month.",
        )
    order = decide_order(cells(UsageRole.DAY))
    if mapping.date_order is None and order.ask:
        ask(
            "date_order",
            "The file writes dates in both orders. Choose one. The other lines are skipped and listed."
            if order.mixed
            else "Is the first number of a date the day or the month?",
            examples=order.examples,
        )
    mark = decide_mark(cells(*COUNTS), cells(UsageRole.SPEND))
    if mapping.decimal_mark is None and mark.ask:
        ask(
            "decimal_mark",
            "The file writes numbers in two ways. Choose one. The other lines are skipped and listed."
            if mark.mixed
            else "Does the comma or the point separate the decimals?",
            examples=mark.examples,
        )
    elif mapping.decimal_mark is None and mark.choice is DecimalMark.COMMA:
        ask(
            "decimal_mark",
            "This file seems to use a comma for decimals. Please confirm it.",
            examples=mark.examples,
        )
    if (
        UsageRole.SPEND in mapping.columns
        and UsageRole.CURRENCY not in mapping.columns
        and mapping.currency is None
    ):
        ask("currency", "The file does not name the currency of the spend. Which one is it?")

    if UsageRole.CACHED in mapping.columns or UsageRole.CACHE_WRITE in mapping.columns:
        ask("cached", "Are the cached tokens part of the input tokens, or do they come on top?", needed=False)  # fmt: skip
    if UsageRole.TASK not in mapping.columns and mapping.task_for_all is None:
        ask("task", "No column names the task. Give one name for all lines, or they are shown as “No task name”.", needed=False)  # fmt: skip
    if UsageRole.OUTPUT not in mapping.columns and mapping.output_percent is None:
        ask("output", "The file has no output tokens. Assume a share of the input, or they stay unknown.", needed=False)  # fmt: skip
    if UsageRole.SPEND not in mapping.columns:
        ask("spend", "The file has no spend. The app calculates it from the price book, and marks it as calculated.", needed=False)  # fmt: skip
    if UsageRole.MODEL not in mapping.columns and mapping.model_for_all is None:
        ask("model", "No column names the model. Without it, a missing spend cannot be calculated.", needed=False)  # fmt: skip
    return tuple(asked)


def fill_in(mapping: UsageMapping, sample: Sequence[SourceLine]) -> UsageMapping:
    """Set what the sample shows without any doubt. A decimal comma still waits for a yes."""

    def cells(*roles: UsageRole) -> list[object]:
        names = [mapping.columns[role] for role in roles if role in mapping.columns]
        return [line.values.get(name) for line in sample for name in names]

    changes: dict[str, object] = {}
    order = decide_order(cells(UsageRole.DAY))
    if mapping.date_order is None and order.choice is not None:
        changes["date_order"] = order.choice
    mark = decide_mark(cells(*COUNTS), cells(UsageRole.SPEND))
    if mapping.decimal_mark is None and mark.choice is DecimalMark.POINT:
        changes["decimal_mark"] = mark.choice
    return mapping.model_copy(update=changes)


def assumptions(mapping: UsageMapping) -> tuple[str, ...]:
    """What the numbers of this import rest on, for the report."""
    found = []
    if UsageRole.REQUESTS not in mapping.columns:
        found.append("Each line counts as one request, because no column says how many there were.")
    if mapping.output_percent is not None and UsageRole.OUTPUT not in mapping.columns:
        found.append(
            f"Output tokens are assumed to be {mapping.output_percent.normalize():f}% of the input tokens."
        )
    if mapping.day_for_all is not None and UsageRole.DAY not in mapping.columns:
        found.append(
            f"All lines count on {mapping.day_for_all.isoformat()}, because the file has no dates."
        )
    for role, value in (
        (UsageRole.TASK, mapping.task_for_all),
        (UsageRole.MODEL, mapping.model_for_all),
    ):
        if role not in mapping.columns and value:
            found.append(f"All lines belong to the {role.value} “{value}”.")
    if mapping.time_zone != "UTC" and UsageRole.DAY in mapping.columns:
        found.append(
            f"Times without a zone are read as {mapping.time_zone}. Days are counted in UTC."
        )
    return tuple(found)


def name_columns(mapping: UsageMapping) -> tuple[str, ...]:
    return tuple(mapping.columns[role] for role in NAMES if role in mapping.columns)
