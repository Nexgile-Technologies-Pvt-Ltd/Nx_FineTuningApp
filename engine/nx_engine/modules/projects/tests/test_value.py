"""What a period cost and what it saved, on requests whose sums are worked out by hand.

All names, prices and amounts are made up. The prices of the stand-in for `pricing` for 1M tokens of
`sample-large` are 5.00 in and 25.00 out, and from 1 December 2026 on 4.00 in and 20.00 out.
"""

from __future__ import annotations

import csv
import io
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.cost import (
    Activity,
    Cost,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage, Money, Pricing
from nx_engine.contracts.projects import Projects, Stage, StageState, StageStatus
from nx_engine.contracts.router import DecisionEntry, ModelKind, Result, Router
from nx_engine.contracts.security import Audit
from nx_engine.core import registry
from nx_engine.core.types import PageRequest
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_EURO,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_OWN_GPU,
    SAMPLE_SMALL,
    FakePricing,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.router import FRONTIER_TARGET_ID, OLD_VERSION_ID, FakeRouter
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.projects import home
from nx_engine.modules.projects.periods import Period, PeriodError, PeriodKind, read_zone
from nx_engine.modules.projects.service import ProjectsService
from nx_engine.modules.projects.value import (
    Baseline,
    LeftOut,
    Rate,
    Value,
    ValueSettings,
    Wanted,
    work_out,
)
from nx_engine.modules.projects.value_words import notes_of

from .support import Keeper, a_line, a_project

BERLIN = ZoneInfo("Europe/Berlin")
UTC_ZONE = ZoneInfo("UTC")
WEEK = Period.of(PeriodKind.WEEK, date(2026, 12, 2), BERLIN)
"""From Monday, 30 November, to Sunday, 6 December. It crosses a month, and the price changes."""
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
LARGE = ValueSettings(baseline=Baseline(model=SAMPLE_LARGE, path=SAMPLE_DIRECT))
SAMPLE = FakeRouter().entries[0]
SAMPLE_FILE = Path(__file__).parents[5] / "fixtures" / "home" / "week.json"


def usd(amount: str) -> Money:
    return Money.from_decimal(amount, "USD")


def eur(amount: str) -> Money:
    return Money.from_decimal(amount, "EUR")


class World:
    """The stand-ins of the three modules behind the figures, with an empty log."""

    def __init__(self) -> None:
        self.router = FakeRouter(with_log=False)
        self.cost = FakeCost()
        self.pricing = FakePricing()

    def request(self, at: str, cost: Money | None = None, **more: Any) -> None:
        """1,000 tokens in and 100 out, by default answered by the tuned version for nothing."""
        kind = more.get("kind", ModelKind.TUNED)
        tuned = kind is ModelKind.TUNED
        target = OLD_VERSION_ID if tuned else FRONTIER_TARGET_ID
        values: dict[str, Any] = {
            "id": f"01900000-0000-7000-9300-{len(self.router.entries):012d}",
            "at": datetime.fromisoformat(at),
            "decision": replace(SAMPLE.decision, target_id=target),
            "kind": kind,
            "line_id": CLAIMS_LINE_ID if tuned else None,
            "version_id": OLD_VERSION_ID if tuned else None,
            "input_tokens": 1_000,
            "cached_input_tokens": None,
            "output_tokens": 100,
            "cost": Money.zero("USD") if tuned and cost is None else cost,
            "is_test": False,
            "result": Result.ANSWERED,
        }
        entry: DecisionEntry = replace(SAMPLE, **(values | more))
        self.router.entries.append(entry)

    def gpu(self, at: str, hours: int, path: str = SAMPLE_OWN_GPU) -> None:
        self.cost.record(
            CostEntry(
                key=f"gpu {at} {path}",
                occurred_at=datetime.fromisoformat(at),
                scope=CostScope(
                    activity=Activity.SERVING,
                    project_id=CLAIMS_PROJECT_ID,
                    line_id=CLAIMS_LINE_ID,
                ),
                source=CostSource(SourceKind.JOB, "sample-server"),
                item=SAMPLE_GPU,
                path=path,
                usage=GpuUsage(1, hours * 3_600),
            )
        )

    def value(self, settings: ValueSettings = LARGE, period: Period = WEEK, **more: Any) -> Value:
        now = more.pop("now", NOW)
        wanted = Wanted(period=period, settings=settings, **more)
        found = work_out(wanted, self.router, self.cost, self.pricing, now)
        assert_adds_up(found)
        return found


def assert_adds_up(value: Value) -> None:
    """Every figure is the sum of its rows, and also of its days."""
    for sums in ([*value.rows.values()], [step for _, step in value.steps]):
        for name in ("requests", "input_tokens", "output_tokens", "gpu_seconds", "compared"):
            assert sum(getattr(one, name) for one in sums) == getattr(value.total, name), name
        for name in ("would_cost", "did_cost", "saving", "requests_without_price"):
            assert sum(getattr(one, name) for one in sums) == getattr(value.total, name), name
        for amount in value.total.amounts():
            assert sum(one.paid[amount.currency] for one in sums) == amount.total_picos


def money(picos: int, value: Value) -> Money:
    assert value.currency is not None
    return Money.from_picos(picos, value.currency)


@pytest.fixture
def world() -> World:
    return World()


# --- Periods ---------------------------------------------------------------------------------------


def test_a_period_starts_at_midnight_where_the_user_is() -> None:
    assert WEEK.days.start == datetime(2026, 11, 29, 23, tzinfo=UTC)
    assert WEEK.days.end == datetime(2026, 12, 6, 23, tzinfo=UTC)
    month = Period.of(PeriodKind.MONTH, date(2026, 12, 31), BERLIN)
    assert (month.days.first, month.days.last) == (date(2026, 12, 1), date(2026, 12, 31))
    quarter = Period.of(PeriodKind.QUARTER, date(2027, 2, 10), BERLIN)
    assert (quarter.days.first, quarter.days.last) == (date(2027, 1, 1), date(2027, 3, 31))
    assert month.before == date(2026, 11, 30)


@pytest.mark.parametrize("kind", list(PeriodKind))
@pytest.mark.parametrize("zone", ["Europe/Berlin", "Africa/Cairo", "Asia/Kolkata", "UTC"])
def test_every_moment_is_in_exactly_one_period_and_one_step(kind: PeriodKind, zone: str) -> None:
    """Three years, with every change of the clock. In Cairo it jumps over midnight."""
    here = Period.of(kind, date(2025, 1, 1), read_zone(zone))
    while here.days.first < date(2028, 1, 1):
        following = Period.of(kind, here.days.after, here.days.zone)
        assert here.days.end == following.days.start
        steps = here.steps()
        assert (steps[0].start, steps[-1].end) == (here.days.start, here.days.end)
        assert all(
            a.end == b.start and a.start < a.end for a, b in zip(steps, steps[1:], strict=False)
        )
        assert Period.of(kind, following.before, here.days.zone) == here
        here = following


@pytest.mark.parametrize(
    ("day", "hours"), [(date(2026, 3, 29), 167), (date(2026, 10, 25), 169), (date(2026, 7, 1), 168)]
)
def test_a_week_with_a_change_of_the_clock_has_its_real_length(day: date, hours: int) -> None:
    week = Period.of(PeriodKind.WEEK, day, BERLIN)
    assert week.days.end - week.days.start == timedelta(hours=hours)


def test_the_hour_that_the_clock_shows_twice_counts_once(world: World) -> None:
    # 02:30 in Berlin happens at 00:30 and at 01:30 UTC on 25 October 2026.
    world.request("2026-10-25T00:30:00+00:00")
    world.request("2026-10-25T01:30:00+00:00")
    value = world.value(period=Period.of(PeriodKind.WEEK, date(2026, 10, 25), BERLIN))
    assert value.total.requests == 2
    assert [step.requests for _, step in value.steps] == [0, 0, 0, 0, 0, 0, 2]


def test_the_weeks_of_a_quarter_end_with_it() -> None:
    steps = Period.of(PeriodKind.QUARTER, date(2026, 11, 1), UTC_ZONE).steps()
    assert (steps[0].first, steps[0].last) == (date(2026, 10, 1), date(2026, 10, 4))
    assert (steps[-1].first, steps[-1].last) == (date(2026, 12, 28), date(2026, 12, 31))


def test_an_unknown_time_zone_is_refused() -> None:
    for name in ("Nowhere/Land", "", "../etc/passwd"):
        with pytest.raises(PeriodError):
            read_zone(name)


# --- Savings ---------------------------------------------------------------------------------------


def test_a_period_adds_up_to_the_sums_made_by_hand(world: World) -> None:
    world.request("2026-11-30T10:00:00+01:00", usd("0.0075"), kind=ModelKind.FRONTIER)
    world.request("2026-12-02T10:00:00+01:00")
    world.request("2026-12-03T10:00:00+01:00")
    value = world.value()
    total = value.total
    assert (total.requests, total.input_tokens, total.output_tokens) == (3, 3_000, 300)
    assert total.amounts() == [usd("0.0075")]
    assert (value.tuned_requests, value.routed_requests) == (2, 3)
    # 0.0075 at the old price, and two times 0.0060 at the new one
    assert money(total.would_cost, value) == usd("0.0195")
    assert money(total.saving, value) == usd("0.0120")


def test_each_request_uses_the_price_of_its_time(world: World) -> None:
    """The price book changes at 00:00 UTC, which is 01:00 in Berlin."""
    world.request("2026-12-01T00:30:00+01:00")  # still 30 November in UTC
    before = world.value()
    assert money(before.total.saving, before) == usd("0.0075")
    world.request("2026-12-01T01:30:00+01:00")
    after = world.value()
    assert money(after.total.saving, after) == usd("0.0135")
    assert [span.price and span.price.starts_on for span in after.prices] == [
        date(2026, 9, 1),
        date(2026, 12, 1),
    ]
    assert after.prices[0].end == datetime(2026, 12, 1, tzinfo=UTC) == after.prices[1].start


def test_the_last_moment_is_in_the_period_and_the_next_one_is_not(world: World) -> None:
    world.request("2026-12-06T23:59:59.999999+01:00")
    world.request("2026-12-07T00:00:00+01:00")
    assert world.value().total.requests == 1


def test_a_saving_below_zero_is_a_loss(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", usd("0.02"), kind=ModelKind.FRONTIER)
    value = world.value()
    assert money(value.total.saving, value) == usd("-0.0140")


def test_the_gpus_that_answer_are_part_of_the_cost(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00")
    world.gpu("2026-12-02T10:00:00+01:00", hours=2)
    value = world.value()
    assert value.total.amounts() == [usd("8")]
    assert value.total.gpu_seconds == 7_200
    assert money(value.total.saving, value) == usd("-7.994")
    assert "no_gpu_hours" not in {note.code for note in notes_of(value)}


def test_gpus_without_a_single_request_are_a_loss(world: World) -> None:
    world.gpu("2026-12-02T10:00:00+01:00", hours=1)
    value = world.value()
    assert value.total.requests == 0
    assert money(value.total.saving, value) == usd("-4")


def test_the_figures_say_when_no_gpu_hours_are_recorded(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00")
    assert "no_gpu_hours" in {note.code for note in notes_of(world.value())}


def test_a_gpu_without_a_price_counts_as_free_and_the_figures_say_so(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00")
    world.gpu("2026-12-02T10:00:00+01:00", hours=3, path="own_gpu:local")
    notes = {note.code: note.text for note in notes_of(world.value())}
    assert notes["gpu_free"].startswith("3.0 GPU hours count as free")


def test_requests_without_a_price_are_counted_and_never_free(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", None, kind=ModelKind.OPEN)
    world.request("2026-12-02T11:00:00+01:00")
    value = world.value()
    assert value.total.requests_without_price == 1
    assert value.total.left_out == {LeftOut.NO_PRICE: 1}
    assert value.total.compared == 1
    note = next(note for note in notes_of(value) if note.code == "no_price")
    assert note.text == "1 request is without a known price. Its cost is missing here."


def test_a_request_without_tokens_is_no_saving(world: World) -> None:
    world.request(
        "2026-12-02T10:00:00+01:00",
        input_tokens=None,
        output_tokens=None,
        cost=None,
        result=Result.FAILED,
    )
    value = world.value()
    assert (value.total.requests, value.total.compared) == (1, 0)
    assert value.total.requests_without_price == 0
    assert value.total.left_out == {LeftOut.NO_TOKENS: 1}


def test_another_baseline_changes_the_savings_and_nothing_else(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", usd("0.006"), kind=ModelKind.FRONTIER)
    world.request("2026-12-02T11:00:00+01:00", eur("0.01"), kind=ModelKind.FRONTIER)
    world.request("2026-12-03T10:00:00+01:00")
    world.gpu("2026-12-03T10:00:00+01:00", hours=1)

    def without_savings(value: Value) -> list[object]:
        return [
            [
                (key, s.requests, s.input_tokens, s.output_tokens, s.gpu_seconds, s.amounts())
                for key, s in value.rows.items()
            ],
            value.total.amounts(),
            (value.tuned_requests, value.routed_requests, value.paid_in_one()),
        ]

    seen = [
        world.value(replace(chosen, currency=currency, rates=rates))
        for currency, rates in (
            (None, {}),
            ("USD", {"EUR": Rate(rate=Decimal("1.08"), read_on=date(2026, 12, 1))}),
        )
        for chosen in (
            LARGE,
            ValueSettings(baseline=Baseline(model=SAMPLE_SMALL, path=SAMPLE_DIRECT)),
            ValueSettings(baseline=Baseline(model=SAMPLE_EURO, path=SAMPLE_DIRECT)),
            ValueSettings(),
        )
    ]
    for group in (seen[:4], seen[4:]):
        assert all(without_savings(value) == without_savings(group[0]) for value in group)
        assert len({value.total.saving for value in group}) == len(group)


def test_without_a_baseline_there_is_no_saving(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", usd("0.006"), kind=ModelKind.FRONTIER)
    value = world.value(ValueSettings())
    assert (value.currency, value.total.compared, list(value.prices)) == (None, 0, [])


def test_two_currencies_stay_apart_until_there_is_a_rate(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", usd("0.006"), kind=ModelKind.FRONTIER)
    world.request("2026-12-02T11:00:00+01:00", eur("0.01"), kind=ModelKind.FRONTIER)
    apart = world.value()
    assert apart.total.amounts() == [eur("0.01"), usd("0.006")]
    assert apart.paid_in_one() is None
    assert apart.total.left_out == {LeftOut.OTHER_CURRENCY: 1}
    assert {"several_currencies", "other_currency"} <= {note.code for note in notes_of(apart)}

    rate = Rate(rate=Decimal("1.08"), read_on=date(2026, 12, 1))
    joined = world.value(replace(LARGE, currency="USD", rates={"EUR": rate}))
    assert joined.total.amounts() == apart.total.amounts()
    assert joined.paid_in_one() == usd("0.0168")
    assert money(joined.total.saving, joined) == usd("-0.0048")
    assert not {"several_currencies", "other_currency"} & {note.code for note in notes_of(joined)}


def test_a_baseline_in_another_currency_needs_a_rate_too(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", usd("0.006"), kind=ModelKind.FRONTIER)
    euro = ValueSettings(baseline=Baseline(model=SAMPLE_EURO, path=SAMPLE_DIRECT))
    alone = world.value(euro)
    assert (alone.currency, alone.total.left_out) == ("EUR", {LeftOut.OTHER_CURRENCY: 1})
    rate = Rate(rate=Decimal("1.1"), read_on=date(2026, 12, 1))
    value = world.value(replace(euro, currency="USD", rates={"EUR": rate}))
    # 0.0013 EUR are 0.00143 USD
    assert (value.currency, money(value.total.would_cost, value)) == ("USD", usd("0.00143"))


def test_days_before_the_first_price_are_left_out_and_named(world: World) -> None:
    world.request("2026-11-30T10:00:00+01:00")
    world.request("2026-12-02T10:00:00+01:00")
    small = ValueSettings(baseline=Baseline(model=SAMPLE_SMALL, path=SAMPLE_DIRECT))
    value = world.value(small)
    assert (value.total.compared, value.total.left_out) == (1, {LeftOut.NO_BASELINE_PRICE: 1})
    note = next(note for note in notes_of(value) if note.code == "no_baseline_price")
    assert note.text.endswith("starts on 2026-12-01. 1 request cannot be compared.")


def test_tests_are_left_out_unless_asked_for(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00", is_test=True)
    world.request("2026-12-02T11:00:00+01:00")
    assert world.value().total.requests == 1
    assert world.value(include_tests=True).total.requests == 2


def test_an_empty_period_has_no_rows_at_all(world: World) -> None:
    value = world.value()
    assert (dict(value.rows), value.total.requests, value.tuned_requests) == ({}, 0, 0)
    assert not value.total.is_compared


def test_the_rest_of_a_running_period_is_not_asked_for(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00")
    value = world.value(now=datetime(2026, 12, 2, 12, tzinfo=UTC))
    assert value.is_running
    assert value.total.requests == 1
    assert all(span.start < datetime(2026, 12, 2, 12, tzinfo=UTC) for span in value.prices)


def test_the_rows_behind_one_day(world: World) -> None:
    world.request("2026-12-02T10:00:00+01:00")
    world.request("2026-12-03T10:00:00+01:00")
    day = world.value(step=date(2026, 12, 3))
    assert (day.total.requests, len(day.steps)) == (1, 1)
    assert world.value(step=date(2027, 1, 1)).total.requests == 0


# --- The routes ------------------------------------------------------------------------------------


@pytest.fixture
def screen(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    # The requests of these tests are invented, whichever parts of the app are switched on.
    monkeypatch.setattr(home, "made_up", lambda: True)
    here = registry.current()
    here.provide(Audit, FakeAudit())
    here.provide(Router, world.router)
    here.provide(Cost, world.cost)
    here.provide(Pricing, world.pricing)
    yield client


HOME = "/api/v1/projects/home"
WEEK_QUERY = {"period": "week", "day": "2026-12-02", "time_zone": "Europe/Berlin"}


def choose(screen: TestClient, model: str = SAMPLE_LARGE, **more: object) -> None:
    body = {"baseline": {"model": model, "path": SAMPLE_DIRECT}, **more}
    answer = screen.put(f"{HOME}/settings", json=body)
    assert answer.status_code == 200, answer.text


def test_the_screen_gets_the_figures_with_the_price_behind_them(
    screen: TestClient, world: World
) -> None:
    choose(screen)
    world.request("2026-12-02T10:00:00+01:00", usd("0.006"), kind=ModelKind.FRONTIER)
    world.request("2026-12-03T10:00:00+01:00")
    found = screen.get(f"{HOME}/value", params=WEEK_QUERY).json()
    assert found["period"]["first_day"] == "2026-11-30"
    assert found["period"]["start"] == "2026-11-29T23:00:00Z"
    assert found["period"]["time_zone"] == "Europe/Berlin"
    assert found["total"]["saving"] == {"amount_micros": "6000", "currency": "USD"}
    assert found["total"]["input_tokens"] == "2000"
    assert [row["kind"] for row in found["rows"]] == ["frontier", "tuned"]
    price = found["prices"][-1]
    assert price["output"] == {"amount_micros": "20000000", "currency": "USD"}
    assert (price["starts_on"], price["read_on"]) == ("2026-12-01", "2026-12-01")
    assert len(found["steps"]) == 7


def test_the_file_has_the_same_numbers_and_says_what_they_are(
    screen: TestClient, world: World
) -> None:
    choose(
        screen,
        currency="USD",
        rates=[{"currency": "EUR", "rate": "1.08", "read_on": "2026-12-01"}],
    )
    world.request(
        "2026-12-02T10:00:00+01:00", Money(6_000, "USD", picos=1), kind=ModelKind.FRONTIER
    )
    world.request("2026-12-02T10:00:00+01:00", eur("0.01"), kind=ModelKind.FRONTIER)
    world.request("2026-12-03T10:00:00+01:00")
    world.gpu("2026-12-03T10:00:00+01:00", hours=1)
    answer = screen.get(f"{HOME}/value.csv", params=WEEK_QUERY)
    assert answer.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig"), newline="")))
    models = [row for row in rows if row["row"] == "model"]
    totals = [row for row in rows if row["row"] == "total"]
    for name in ("requests", "input_tokens", "output_tokens", "gpu_hours", "saving"):
        added = sum(Decimal(row[name]) for row in models if row[name])
        assert added == Decimal(next(row[name] for row in totals if row[name])), name
    for currency in ("EUR", "USD"):
        added = sum(Decimal(row["cost"]) for row in models if row["cost_currency"] == currency)
        assert added == Decimal(next(r["cost"] for r in totals if r["cost_currency"] == currency))
    shown = screen.get(f"{HOME}/value", params=WEEK_QUERY).json()["total"]["saving"]
    assert round(Decimal(totals[-1]["saving"] or totals[0]["saving"]) * 1_000_000) == int(
        shown["amount_micros"]
    )
    for row in rows:
        assert (row["period_from"], row["period_to"]) == ("2026-11-30", "2026-12-06")
        assert row["time_zone"] == "Europe/Berlin"
        assert row["baseline"] == SAMPLE_LARGE
        assert "20.00 USD for 1M output tokens, from 2026-12-01" in row["baseline_price"]
        assert row["rates"] == "1 EUR = 1.08 USD, read on 2026-12-01"
        assert row["test_requests"] == "left out"


def test_the_sample_of_the_screen_is_what_the_engine_answers(
    screen: TestClient, world: World
) -> None:
    """The tests of the screen use this file. `NX_WRITE_SAMPLES=1` writes it again."""
    choose(screen)
    for hour in range(8, 14):
        world.request(f"2026-11-30T{hour:02}:00:00+01:00", usd("0.0075"), kind=ModelKind.FRONTIER)
    for day in range(1, 5):
        for minute in range(20):
            world.request(f"2026-12-0{day}T09:{minute:02}:00+01:00", input_tokens=30_000)
    world.request("2026-12-04T10:00:00+01:00", eur("0.01"), kind=ModelKind.FRONTIER)
    for minute in range(3):
        world.request(f"2026-12-04T11:{minute:02}:00+01:00", None, kind=ModelKind.OPEN)
    world.gpu("2026-12-02T10:00:00+01:00", hours=2)
    found = screen.get(f"{HOME}/value", params=WEEK_QUERY).json()
    # 6 x 0.0075 at the old price, and 80 x 0.122 at the new one, against 2 GPU hours at 4.00
    assert found["total"]["would_cost"]["amount_micros"] == str(45_000 + 80 * 122_000)
    assert found["total"]["did_cost"]["amount_micros"] == str(45_000 + 8_000_000)
    names = {CLAIMS_PROJECT_ID: "Sample: Claims", CLAIMS_LINE_ID: "Sample: Claims triage"}
    for row in found["rows"]:
        row["project"] = names.get(row["project_id"], row["project"])
        row["line"] = names.get(row["line_id"], row["line"])
    if os.environ.get("NX_WRITE_SAMPLES"):
        about = "Made up. Not a result. The engine worked out the sums from invented requests."
        text = json.dumps({"about": about, "value": found}, indent=1, ensure_ascii=False)
        SAMPLE_FILE.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert json.loads(SAMPLE_FILE.read_text(encoding="utf-8"))["value"] == found


def test_choosing_a_baseline_is_in_the_activity_log_once(screen: TestClient) -> None:
    log = registry.get(Audit)
    choose(screen)
    choose(screen)
    changes = [
        entry for entry in log.search(limit=50).entries if entry.action == "projects.home_changed"
    ]
    assert len(changes) == 1
    assert screen.get(f"{HOME}/settings").json()["baseline"]["model"] == SAMPLE_LARGE


@pytest.mark.parametrize(
    "body",
    [
        {"rates": [{"currency": "EUR", "rate": "1.08", "read_on": "2026-12-01"}]},
        {"currency": "USD", "rates": [{"currency": "USD", "rate": "1", "read_on": "2026-12-01"}]},
        {"currency": "USD", "rates": [{"currency": "EUR", "rate": "0", "read_on": "2026-12-01"}]},
        {"currency": "USD", "rates": [{"currency": "EUR", "rate": "x", "read_on": "2026-12-01"}]},
        {"currency": "USD", "rates": [{"currency": "EUR", "rate": "NaN", "read_on": "2026-12-01"}]},
        {"currency": "USD", "rates": [{"currency": "EUR", "rate": "1", "read_on": "2999-12-01"}]},
        {"currency": "dollar"},
        {"baseline": {"model": "sample-large", "path": "somewhere"}},
    ],
)
def test_settings_that_make_no_sense_are_refused(
    screen: TestClient, body: dict[str, object]
) -> None:
    assert screen.put(f"{HOME}/settings", json=body).status_code == 422
    assert screen.get(f"{HOME}/settings").json() == {
        "baseline": None,
        "currency": None,
        "rates": [],
    }


def test_a_wrong_time_zone_or_year_gets_a_plain_answer(screen: TestClient) -> None:
    for query in ({"time_zone": "Nowhere"}, {"day": "9999-12-31"}, {"day": "0001-01-01"}):
        answer = screen.get(f"{HOME}/value", params=query)
        assert (answer.status_code, answer.json()["code"]) == (422, "projects.period_not_valid")


# --- The model lines -------------------------------------------------------------------------------


def test_each_line_says_where_it_is_and_what_needs_attention(screen: TestClient) -> None:
    service = registry.get(Projects)
    assert isinstance(service, ProjectsService)
    project = service.create_project(a_project())
    line = service.create_line(project.id, a_line())
    other = service.create_line(project.id, a_line("Sample: Other"))
    keeper = Keeper(stages=[Stage.CONNECT, Stage.CURATE, Stage.TRAIN])
    service.register(keeper)
    states = {
        Stage.CONNECT: StageState.DONE,
        Stage.CURATE: StageState.NEEDS_ATTENTION,
        Stage.TRAIN: StageState.FAILED,
    }
    for stage, state in states.items():
        keeper.states[line.id, stage] = StageStatus(
            stage=stage, state=state, reason=f"Sample {state}"
        )
    found = screen.get(f"{HOME}/lines").json()["items"]
    assert [one["line_id"] for one in found] == [other.id, line.id]
    assert found[1]["now"]["title"] == "Connect"
    assert [one["state"] for one in found[1]["attention"]] == ["failed", "needs_attention"]
    service.archive_line(other.id)
    assert len(home.lines(service, PageRequest(), project.id).items) == 1


def test_the_practice_project_counts_only_on_its_own_page(screen: TestClient, world: World) -> None:
    practice = screen.post("/api/v1/projects/sample").json()
    of_practice = {"project_id": practice["project_id"], "line_id": practice["line_id"]}
    world.request("2026-12-02T10:00:00+01:00")
    world.request("2026-12-02T11:00:00+01:00", **of_practice)
    world.request("2026-12-02T12:00:00+01:00", **of_practice)
    world.cost.record(
        CostEntry(
            key="practice",
            occurred_at=datetime(2026, 12, 2, 12, tzinfo=UTC),
            scope=CostScope(activity=Activity.SERVING, **of_practice),
            source=CostSource(SourceKind.JOB, "sample-server"),
            item=SAMPLE_GPU,
            path=SAMPLE_OWN_GPU,
            usage=GpuUsage(1, 3_600),
        )
    )

    def total(**more: str) -> tuple[int, int]:
        found = screen.get(f"{HOME}/value", params=WEEK_QUERY | more).json()["total"]
        return found["requests"], int(found["gpu_seconds"])

    assert total() == (1, 0)
    assert total(project_id=practice["project_id"]) == (2, 3_600)
    everywhere = screen.get(f"{HOME}/lines").json()["items"]
    assert practice["line_id"] not in [one["line_id"] for one in everywhere]
    own = screen.get(f"{HOME}/lines", params={"project_id": practice["project_id"]}).json()
    assert [one["line_id"] for one in own["items"]] == [practice["line_id"]]
