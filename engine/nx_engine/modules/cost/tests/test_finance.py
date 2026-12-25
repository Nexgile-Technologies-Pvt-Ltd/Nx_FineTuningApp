"""Months for finance (FIN-4). All costs, names and codes are made up."""

from __future__ import annotations

import csv
import io
import itertools
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Cost,
    CostEntry,
    CostError,
    CostFilter,
    CostScope,
    CostSource,
    GroupBy,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage, Money, TokenUsage
from nx_engine.contracts.registry import (
    TOPIC_STATUS_CHANGED,
    StatusChange,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.security import LOCAL_USER
from nx_engine.core import db, events, registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_UNPRICED,
    FakePricing,
)
from nx_engine.fakes.projects import (
    ARCHIVED_LINE_ID,
    CLAIMS_LINE_ID,
    CLAIMS_PROJECT_ID,
    FRAUD_LINE_ID,
    SERVICE_LINE_ID,
    FakeProjects,
)
from nx_engine.fakes.registry import LIVE_VERSION_ID, ROLLBACK_VERSION_ID, FakeRegistry
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.cost.finance.month import Month
from nx_engine.modules.cost.finance.reports import (
    CodeKind,
    CostCountingRule,
    LineCountsWhen,
    RunKind,
)
from nx_engine.modules.cost.finance.service import MonthOpened, digest
from nx_engine.modules.cost.line import CostOfALine
from nx_engine.modules.cost.savings.read import Sources
from nx_engine.modules.cost.service import CostService

URL = "/api/v1/cost"
OCTOBER, NOVEMBER, DECEMBER = Month(2026, 10), Month(2026, 11), Month(2026, 12)


def at(month: int, day: int, hour: int = 12) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


@dataclass
class World:
    """The real service in an open workspace, with a clock that the test moves."""

    now: datetime = field(default_factory=lambda: at(12, 5))
    projects: FakeProjects = field(default_factory=FakeProjects)
    pricing: FakePricing = field(default_factory=FakePricing)
    audit: FakeAudit = field(default_factory=FakeAudit)
    versions: FakeRegistry | None = field(default_factory=lambda: FakeRegistry(samples=False))

    def __post_init__(self) -> None:
        self._keys = itertools.count(1)
        self.cost = CostService(
            self.pricing,
            self.projects,
            self.audit,
            now=lambda: self.now,
            sources=Sources(fit=lambda: None, router=lambda: None, versions=lambda: self.versions),
        )
        self.finance = self.cost.finance

    def paid(self, when: datetime, amount: str | None = "1", **scope: Any) -> str:
        """A cost that somebody measured, or one without a price."""
        key = f"sample-{next(self._keys)}"
        currency = scope.pop("currency", "USD")
        scope.setdefault("activity", Activity.SERVING)
        entry = CostEntry(
            key=key,
            occurred_at=when,
            scope=CostScope(**scope),
            source=CostSource(SourceKind.REQUEST, key),
            item=SAMPLE_UNPRICED if amount is None else SAMPLE_LARGE,
            path=SAMPLE_DIRECT,
            usage=TokenUsage(1000, 0),
            measured_amount=None if amount is None else Money.from_decimal(amount, currency),
        )
        return self.cost.record(entry).entry.id

    def used(self, when: datetime, tokens: int, **scope: Any) -> None:
        """A request at $4.00 for 1M tokens, so one token is 4 micros."""
        key = f"sample-{next(self._keys)}"
        self.cost.record(
            CostEntry(
                key=key,
                occurred_at=when,
                scope=CostScope(activity=Activity.SERVING, **scope),
                source=CostSource(SourceKind.REQUEST, key),
                item=SAMPLE_LARGE,
                path=SAMPLE_DIRECT,
                usage=TokenUsage(tokens, 0),
            )
        )

    def trained(self, when: datetime, job_id: str, line_id: str = CLAIMS_LINE_ID) -> None:
        """A run on this computer. It is free, and still a run."""
        self.cost.record(
            CostEntry(
                key=f"training:{job_id}:{next(self._keys)}",
                occurred_at=when,
                scope=CostScope(activity=Activity.TRAINING, line_id=line_id, job_id=job_id),
                source=CostSource(SourceKind.JOB, job_id),
                item=SAMPLE_GPU,
                path=THIS_COMPUTER,
                usage=GpuUsage(1, 60),
            )
        )

    def open(self, month: Month) -> MonthOpened:
        return self.finance.open(month)

    def rows(self, month: Month) -> list[dict[str, str]]:
        return read(self.finance.costs_file(month, {}))

    def ledger_total(self, start: datetime | None, end: datetime | None) -> dict[str, Decimal]:
        total = self.cost.totals(GroupBy.NOTHING, CostFilter(start=start, end=end)).total
        return {amount.currency: amount.to_decimal() for amount in total.amounts}


def read(file: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(file, newline="")))


def added_up(rows: list[dict[str, str]]) -> dict[str, Decimal]:
    """What the finance system would do with the file."""
    found: dict[str, Decimal] = {}
    for row in rows:
        if row["currency"]:
            found[row["currency"]] = found.get(row["currency"], Decimal(0)) + Decimal(row["amount"])
    return {currency: amount for currency, amount in found.items() if amount}


@pytest.fixture
def world(workspace: db.Database) -> World:
    return World()


# the total of the file is the total of the ledger


def test_the_file_adds_up_to_the_ledger(world: World) -> None:
    """Many costs in three months, some without a price, in two currencies, down to fractions of a
    micro-unit. Every digit has to be the same."""
    chance = random.Random(72)
    lines = [CLAIMS_LINE_ID, FRAUD_LINE_ID, SERVICE_LINE_ID, None]
    ids = []
    for _ in range(300):
        when = at(10, 1, 0) + timedelta(minutes=chance.randrange(65 * 24 * 60))
        amount = chance.choice(
            [None, "0", f"{chance.randrange(10**7)}.{chance.randrange(10**6):06}"]
        )
        ids.append(
            world.paid(
                when,
                amount,
                line_id=chance.choice(lines),
                activity=chance.choice(list(Activity)),
                currency=chance.choice(["USD", "EUR"]),
            )
        )
    for tokens in (1, 3, 7):
        world.cost.record(
            CostEntry(
                key=f"cached-{tokens}",
                occurred_at=at(11, 30, 23),
                scope=CostScope(activity=Activity.SERVING),
                source=CostSource(SourceKind.REQUEST, "sample"),
                item=SAMPLE_LARGE,
                path=SAMPLE_DIRECT,
                usage=TokenUsage(tokens, 0, cached_input_tokens=tokens),
            )
        )
    for month in (OCTOBER, NOVEMBER, DECEMBER):
        assert added_up(world.rows(month)) == world.ledger_total(month.start, month.end)

    # and it stays true when months are closed and corrections arrive
    world.finance.close(OCTOBER)
    for entry_id in chance.sample(ids, 40):
        entry = world.cost.get(entry_id)
        assert entry is not None
        currency = entry.amount.currency if entry.amount else "USD"
        world.cost.correct(entry_id, Money.from_decimal("12.345678", currency), "Sample reason")
    world.finance.close(NOVEMBER)
    for _ in range(20):
        world.paid(at(chance.choice([10, 11, 12]), 3), "0.000001")
    files = {month: world.rows(month) for month in (OCTOBER, NOVEMBER, DECEMBER)}
    assert added_up([row for rows in files.values() for row in rows]) == world.ledger_total(
        None, None
    )
    for month, rows in files.items():
        opened = world.open(month)
        assert all(found.is_equal for found in opened.comparison)
        assert {it.currency: it.ledger for it in opened.comparison if it.ledger} == (
            world.ledger_total(month.start, month.end)
        )
        assert {it.currency: it.file for it in opened.comparison if it.file} == added_up(rows)


def test_an_entry_on_the_border_is_in_one_month_only(world: World) -> None:
    world.paid(NOVEMBER.end - timedelta(microseconds=1), "1")
    world.paid(NOVEMBER.end, "2")
    assert [row["amount"] for row in world.rows(NOVEMBER)] == ["1"]
    assert [row["amount"] for row in world.rows(DECEMBER)] == ["2"]


def test_a_missing_cost_centre_stays_in_the_file(world: World) -> None:
    """It goes to "not assigned", not away. The customer can give that a code too."""
    world.finance.set_code(CodeKind.COST_CENTRE, "", "9999")
    world.finance.set_code(CodeKind.BUSINESS_UNIT, "Sample Retail", "RT-1")
    world.finance.set_code(CodeKind.ACTIVITY, "serving", "610000")
    world.paid(at(11, 3), "5", line_id=SERVICE_LINE_ID)  # its project has no cost centre
    world.paid(at(11, 3), "7")  # belongs to nobody
    assigned, nobody = world.rows(NOVEMBER)
    assert (assigned["business_unit"], assigned["business_unit_code"]) == ("Sample Retail", "RT-1")
    assert (assigned["cost_centre"], assigned["cost_centre_code"]) == ("not assigned", "9999")
    assert assigned["kind_of_work_code"] == "610000"
    assert (nobody["business_unit"], nobody["business_unit_code"]) == ("not assigned", "")
    assert (nobody["project"], nobody["model_line"]) == ("not assigned", "not assigned")
    assert added_up([assigned, nobody]) == {"USD": Decimal(12)}


def test_the_file_for_one_business_unit_or_cost_centre(world: World) -> None:
    world.paid(at(11, 3), "5", line_id=CLAIMS_LINE_ID)
    world.paid(at(11, 3), "7", line_id=SERVICE_LINE_ID)
    world.paid(at(11, 3), "9")

    def amounts(**wanted: str) -> list[str]:
        return [row["amount"] for row in read(world.finance.costs_file(NOVEMBER, wanted))]

    for _ in range(2):  # the second time the month is closed
        assert amounts() == ["5", "7", "9"]
        assert amounts(business_unit="Sample Retail") == ["7"]
        assert amounts(cost_centre="CC-0000") == ["5"]
        assert amounts(cost_centre="") == ["7", "9"]
        assert amounts(business_unit="", cost_centre="") == ["9"]
        assert amounts(business_unit="Nobody") == []
        if world.finance.open(NOVEMBER).cannot_close is None:
            world.finance.close(NOVEMBER)


def test_free_costs_and_costs_without_a_price_are_not_the_same(world: World) -> None:
    world.paid(at(11, 3), None, activity=Activity.SERVING)
    world.trained(at(11, 3), "run-1")
    world.paid(at(11, 3), None, activity=Activity.EVALUATION)
    world.paid(at(11, 3), "2", activity=Activity.EVALUATION)
    world.paid(at(11, 3), "3", activity=Activity.EVALUATION, currency="EUR")
    found = {(row["kind_of_work"], row["currency"]): row for row in world.rows(NOVEMBER)}
    unknown, free = found["answering requests", ""], found["training", ""]
    assert (unknown["amount"], unknown["costs_without_price"]) == ("", "1")
    assert (free["amount"], free["costs_without_price"]) == ("0", "0")
    euro, dollar = found["evaluation", "EUR"], found["evaluation", "USD"]
    # the one without a price is counted once, beside the first currency
    assert (euro["costs"], euro["costs_without_price"]) == ("2", "1")
    assert (dollar["costs"], dollar["costs_without_price"]) == ("1", "0")


def test_a_name_that_looks_like_a_formula_stays_text(world: World) -> None:
    project = world.projects.projects[CLAIMS_PROJECT_ID]
    world.projects.projects[CLAIMS_PROJECT_ID] = replace(
        project, name='=HYPERLINK("http://sample.invalid")', business_unit="-1+1"
    )
    world.paid(at(11, 3), "5", line_id=CLAIMS_LINE_ID)
    (row,) = world.rows(NOVEMBER)
    assert row["project"].startswith("'=")
    assert row["business_unit"] == "'-1+1"
    assert len(read(world.finance.costs_file(NOVEMBER, {"business_unit": "-1+1"}))) == 1


# a closed month


def test_a_closed_month_gives_the_same_file_every_time(world: World) -> None:
    """Whatever happens afterwards, the files stay the same, byte for byte."""
    assert world.versions is not None
    first = world.paid(at(11, 3), "5", line_id=CLAIMS_LINE_ID)
    world.paid(at(11, 4), None, line_id=CLAIMS_LINE_ID)
    world.trained(at(11, 5), "run-1")
    went_live(world, "v1", at(11, 6))
    assert world.open(NOVEMBER).report.closed_at is None
    world.finance.close(NOVEMBER)
    costs, lines = world.finance.costs_file(NOVEMBER, {}), world.finance.lines_file(NOVEMBER)
    report = world.open(NOVEMBER).report
    assert report.closed_at == world.now

    # everything that could change it
    world.now = at(12, 20)
    world.cost.correct(first, Money.from_decimal("4", "USD"), "Sample reason")
    world.paid(at(11, 30), "100", line_id=CLAIMS_LINE_ID)
    world.finance.set_code(CodeKind.BUSINESS_UNIT, "Sample Insurance", "NEW")
    world.finance.set_rule(CostCountingRule(line_counts_when=LineCountsWhen.LIVE_ON_LAST_DAY))
    project = world.projects.projects[CLAIMS_PROJECT_ID]
    world.projects.projects[CLAIMS_PROJECT_ID] = replace(project, name="Another name")
    CostOfALine(world.cost).delete_line(CLAIMS_LINE_ID)
    del world.projects.lines[CLAIMS_LINE_ID]
    world.versions = None

    assert world.finance.costs_file(NOVEMBER, {}).encode() == costs.encode()
    assert world.finance.lines_file(NOVEMBER).encode() == lines.encode()
    assert world.open(NOVEMBER).report == report
    # the activity log has the digests, so anybody can tell a file that was changed by hand
    (entry,) = [it for it in world.audit.entries if it.action == "cost.month_closed"]
    assert entry.details["costs_file_sha256"] == digest(costs)
    assert entry.details["lines_file_sha256"] == digest(lines)


def test_the_database_refuses_to_change_a_closed_month(world: World) -> None:
    world.paid(at(11, 3))
    world.finance.close(NOVEMBER)
    for statement in ("UPDATE cost_months SET costs_file = ''", "DELETE FROM cost_months"):
        with pytest.raises(DBAPIError, match="a closed month never changes"), db.session() as open_:
            open_.execute(text(statement))
    assert len(world.rows(NOVEMBER)) == 1


def test_a_correction_after_closing_goes_into_the_next_month(world: World) -> None:
    first = world.paid(at(11, 3), "5", line_id=CLAIMS_LINE_ID)
    no_price = world.paid(at(11, 4), None, line_id=CLAIMS_LINE_ID)
    world.finance.close(NOVEMBER)
    correction = world.cost.correct(first, Money.from_decimal("4.5", "USD"), "Sample reason")
    price = world.cost.correct(no_price, Money.from_decimal("0.25", "USD"), "Sample reason")
    world.paid(at(11, 30), "2", line_id=CLAIMS_LINE_ID)  # a bill that came late
    world.paid(at(12, 1), "10", line_id=CLAIMS_LINE_ID)

    late, new = world.rows(DECEMBER)
    assert (late["month"], late["original_month"]) == ("2026-12", "2026-11")
    assert (late["amount"], late["costs"], late["corrections"]) == ("1.75", "1", "2")
    assert (new["original_month"], new["amount"]) == ("2026-12", "10")

    # the app names each of them, with the cost that it corrects
    page = world.finance.late_entries(DECEMBER, None, 2)
    assert [(it.id, it.corrects) for it in page.items] == [
        (correction.id, first),
        (price.id, no_price),
    ]
    rest = world.finance.late_entries(DECEMBER, page.next_cursor, 2)
    assert len(rest.items) == 1
    assert rest.next_cursor is None
    assert not world.finance.late_entries(NOVEMBER, None, 50).items

    (november,) = world.open(NOVEMBER).comparison
    assert (november.ledger, november.moved_on, november.file) == (
        Decimal("6.75"),
        Decimal("1.75"),
        Decimal(5),
    )
    (december,) = world.open(DECEMBER).comparison
    assert (december.ledger, december.added_late, december.file) == (
        Decimal(10),
        Decimal("1.75"),
        Decimal("11.75"),
    )
    assert november.is_equal
    assert december.is_equal


def test_a_cost_from_before_the_first_closed_month_is_not_lost(world: World) -> None:
    world.paid(at(11, 3), "1")
    world.finance.close(NOVEMBER)
    world.paid(at(9, 3), "3")
    assert [it.month for it in world.finance.months()] == [DECEMBER, NOVEMBER]
    (row,) = world.rows(DECEMBER)
    assert (row["original_month"], row["amount"]) == ("2026-09", "3")


def test_late_costs_wait_for_the_first_open_month(world: World) -> None:
    """While November is open too, December does not take what belongs to November's file."""
    world.paid(at(10, 3), "1")
    world.finance.close(OCTOBER)
    world.paid(at(10, 4), "2")
    world.paid(at(11, 4), "4")
    world.paid(at(12, 4), "8")
    assert [row["amount"] for row in world.rows(NOVEMBER)] == ["2", "4"]
    assert [row["amount"] for row in world.rows(DECEMBER)] == ["8"]
    world.finance.close(NOVEMBER)
    world.paid(at(10, 5), "16")
    assert [row["amount"] for row in world.rows(DECEMBER)] == ["16", "8"]


def refused(world: World, month: Month) -> str:
    shown = world.open(month).cannot_close
    with pytest.raises(CostError) as error:
        world.finance.close(month)
    assert shown is not None
    assert shown.detail == error.value.detail
    assert error.value.status == 409
    return str(error.value.code)


def test_months_are_closed_in_order_and_once(world: World) -> None:
    world.paid(at(10, 3))
    assert refused(world, NOVEMBER) == "cost.earlier_month_open"
    assert refused(world, DECEMBER) == "cost.month_not_over"
    assert refused(world, Month(2026, 9)) == "cost.month_before_first"
    world.finance.close(OCTOBER)
    assert refused(world, OCTOBER) == "cost.month_closed"
    world.now = NOVEMBER.end - timedelta(microseconds=1)
    assert refused(world, NOVEMBER) == "cost.month_not_over"
    world.now = NOVEMBER.end
    world.finance.close(NOVEMBER)  # a month without any cost can be closed too
    assert world.rows(NOVEMBER) == []
    assert [(str(it.month), it.closed_at is not None) for it in world.finance.months()] == [
        ("2026-12", False),
        ("2026-11", True),
        ("2026-10", True),
    ]


def test_an_empty_ledger_has_the_present_month(world: World) -> None:
    (month,) = world.finance.months()
    assert (month.month, month.summary.entries) == (DECEMBER, 0)
    assert world.open(DECEMBER).comparison == []


def test_the_list_and_the_month_say_the_same(world: World) -> None:
    world.paid(at(11, 3), "5", line_id=CLAIMS_LINE_ID)
    went_live(world, "v1", at(11, 6))
    world.trained(at(11, 7), "run-2")
    world.finance.set_rule(CostCountingRule(count_experiments=True))
    for _ in range(2):
        listed = next(it for it in world.finance.months() if it.month == NOVEMBER)
        assert listed.summary == world.open(NOVEMBER).report.summary
        assert (listed.summary.counted_lines, listed.summary.counted_experiments) == (1, 1)
        if listed.cannot_close is None:
            world.finance.close(NOVEMBER)


def test_closing_beside_new_costs_loses_nothing(world: World) -> None:
    """While one thread closes the month, others add costs to it. Each is in one file only."""

    def add(number: int) -> None:
        world.paid(at(11, 3), str(number))

    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(add, 2**n) for n in range(20)]
        futures.insert(10, pool.submit(world.finance.close, NOVEMBER))
        for future in futures:
            future.result()
        # in case the month was closed before the first cost was there
    both = [*world.rows(NOVEMBER), *world.rows(DECEMBER)]
    assert added_up(both) == {"USD": Decimal(2**20 - 1)}


def test_closing_waits_for_a_cost_that_is_being_saved(world: World) -> None:
    """On PostgreSQL a later cost can be saved first. The earlier one has a lower number, so a month
    that did not wait for it would say that it holds it, and its file would not."""
    if db.current().engine.dialect.name != "postgresql":
        pytest.skip("not run: needs PostgreSQL. SQLite saves one cost after the other")
    started, go_on = threading.Event(), threading.Event()

    def slow() -> None:
        with db.session():
            world.paid(at(11, 3), "1")
            started.set()
            go_on.wait(10)

    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(slow)
        assert started.wait(10)
        world.paid(at(11, 3), "2")
        closing = pool.submit(world.finance.close, NOVEMBER)
        time.sleep(0.5)
        assert not closing.done()
        go_on.set()
        saving.result()
        closing.result()
    assert added_up(world.rows(NOVEMBER)) == {"USD": Decimal(3)}


# the codes and the rule


def test_a_code_that_a_spreadsheet_would_run_is_refused(world: World) -> None:
    for code in ("=1+1", "+49", "-5", "@x", "a\nb", "x" * 101):
        with pytest.raises(CostError, match="cannot be a code"):
            world.finance.set_code(CodeKind.COST_CENTRE, "CC-0000", code)
    with pytest.raises(CostError, match="not a kind of work"):
        world.finance.set_code(CodeKind.ACTIVITY, "lunch", "1")
    assert not world.audit.entries


def test_the_codes_are_logged_and_can_be_taken_away(world: World) -> None:
    def codes() -> dict[tuple[CodeKind, str], str]:
        return {(kind, value): code for kind, value, code in world.finance.codes()}

    known = codes()
    assert (CodeKind.BUSINESS_UNIT, "Sample Insurance") in known
    assert (CodeKind.COST_CENTRE, "") in known
    assert len([1 for kind, _ in known if kind is CodeKind.ACTIVITY]) == len(Activity)
    assert not any(known.values())
    centre = (CodeKind.COST_CENTRE, "CC-0000")
    world.finance.set_code(*centre, " 4711 ")
    world.finance.set_code(*centre, "4711")  # the same again changes nothing
    assert codes()[centre] == "4711"
    world.finance.set_code(*centre, "")
    assert codes()[centre] == ""
    assert [it.details for it in world.audit.entries] == [
        {"old_code": None, "new_code": "4711"},
        {"old_code": "4711", "new_code": None},
    ]


def test_the_rule_is_a_setting(world: World) -> None:
    """The price model is not decided yet, so nothing about it is fixed in code."""
    went_live(world, "v1", at(11, 6), until=at(11, 7))

    def counted() -> int:
        return world.open(NOVEMBER).report.summary.counted_lines

    assert counted() == 1
    world.finance.set_rule(CostCountingRule(at_least_days=5))
    assert counted() == 0
    world.finance.set_rule(CostCountingRule(line_counts_when=LineCountsWhen.LIVE_ON_LAST_DAY))
    assert counted() == 0
    world.finance.set_rule(CostCountingRule())
    assert counted() == 1
    assert world.finance.rule() == CostCountingRule()
    changes = [it for it in world.audit.entries if it.action == "cost.counting_rule_changed"]
    assert len(changes) == 3
    assert changes[0].details["old_at_least_days"] == 1
    assert changes[0].details["new_at_least_days"] == 5


# what was live


def change(version_id: str, line_id: str, before: str, after: str, when: datetime) -> events.Event:
    data = StatusChange(
        version_id=version_id,
        line_id=line_id,
        before=VersionStatus(before),
        after=VersionStatus(after),
        traffic_before=0,
        traffic_after=100,
        actor=LOCAL_USER,
        reason="Sample reason",
        at=when,
    )
    return events.Event(1, TOPIC_STATUS_CHANGED, dict(data.as_dict()), when)


def went_live(world: World, name: str, when: datetime, until: datetime | None = None) -> str:
    """A made-up version of the claims line that is live from then on."""
    assert world.versions is not None
    number = int(name[1:])
    version_id = f"version-{number}"
    sample = FakeRegistry().get(LIVE_VERSION_ID)
    status = VersionStatus.LIVE if until is None else VersionStatus.RETIRED
    world.versions.versions[version_id] = replace(
        sample,
        id=version_id,
        line_id=CLAIMS_LINE_ID,
        number=number,
        run_id=f"run-{number}",
        status=status,
        status_changed_at=until or when,
    )
    world.finance.live.on_events([change(version_id, CLAIMS_LINE_ID, "candidate", "live", when)])
    if until is not None:
        world.finance.live.on_events([change(version_id, CLAIMS_LINE_ID, "live", "retired", until)])
    return version_id


def test_every_line_says_why_it_counts_or_not(world: World) -> None:
    went_live(world, "v1", at(11, 6), until=at(11, 20))
    found = {it.line.id: it for it in world.open(NOVEMBER).report.lines}
    # lines that were made in December are not in the list of November
    assert set(found) == {CLAIMS_LINE_ID}
    assert found[CLAIMS_LINE_ID].reason == (
        "It was live on 15 days of November 2026, with v1. The rule asks for at least 1 day."
    )
    december = {it.line.id: it for it in world.open(DECEMBER).report.lines}
    assert set(december) == {CLAIMS_LINE_ID, FRAUD_LINE_ID, SERVICE_LINE_ID, ARCHIVED_LINE_ID}
    assert not any(it.counts for it in december.values())
    assert all(it.reason for it in december.values())

    rows = read(world.finance.lines_file(NOVEMBER))
    assert [(row["kind"], row["counts"], row["days_live"]) for row in rows] == [
        ("model line", "yes", "15")
    ]


def test_retrains_and_experiments_are_listed_and_not_counted(world: World) -> None:
    for day, run in enumerate(("run-1", "run-2", "run-3"), 1):
        world.trained(at(11, day), run)
        world.trained(at(11, day, 18), run)  # goes on after a pause, and is one run
    went_live(world, "v1", at(11, 6), until=at(11, 20))
    went_live(world, "v3", at(11, 20))
    runs = world.open(NOVEMBER).report.runs
    assert [(run.job_id, run.kind, run.version, run.counts) for run in runs] == [
        ("run-1", RunKind.FIRST_MODEL, "v1", False),
        ("run-2", RunKind.EXPERIMENT, None, False),
        ("run-3", RunKind.RETRAIN, "v3", False),
    ]
    rows = read(world.finance.lines_file(NOVEMBER))
    assert [(row["kind"], row["counts"], row["run_id"]) for row in rows[1:]] == [
        ("first model", "no", "run-1"),
        ("experiment", "no", "run-2"),
        ("retrain", "no", "run-3"),
    ]
    assert all(row["reason"] for row in rows)


@pytest.mark.parametrize("original_is_gone", [False, True])
def test_a_build_with_fewer_bits_belongs_to_the_training_of_its_original(
    world: World, original_is_gone: bool
) -> None:
    assert world.versions is not None
    world.trained(at(11, 1), "run-1")
    went_live(world, "v1", at(12, 6))  # after the month, so only the build was live in it
    original = world.versions.versions["version-1"]
    build = replace(
        original,
        id="version-2",
        number=2,
        run_id="version-1-llama-cpp-4",
        origin=VersionOrigin.BUILD,
        parent_version_id=original.id,
    )
    world.versions.versions[build.id] = build
    if original_is_gone:
        del world.versions.versions[original.id]
    world.finance.live.on_events([change(build.id, CLAIMS_LINE_ID, "candidate", "live", at(11, 6))])
    report = world.open(NOVEMBER).report
    assert [line.versions for line in report.lines] == [["v2"]]
    [run] = report.runs
    expected = (RunKind.EXPERIMENT, None) if original_is_gone else (RunKind.FIRST_MODEL, "v2")
    assert (run.job_id, run.kind, run.version) == ("run-1", *expected)


def test_a_run_over_the_end_of_a_month_is_in_the_first_month_only(world: World) -> None:
    world.trained(at(11, 30), "run-1")
    world.trained(at(12, 1), "run-1")
    assert [run.job_id for run in world.open(NOVEMBER).report.runs] == ["run-1"]
    assert world.open(DECEMBER).report.runs == []


def test_the_same_change_twice_is_one_live_time(world: World) -> None:
    version_id = went_live(world, "v1", at(11, 6), until=at(11, 7))
    again = change(version_id, CLAIMS_LINE_ID, "candidate", "live", at(11, 6))
    traffic = change(version_id, CLAIMS_LINE_ID, "live", "live", at(11, 8))
    world.finance.live.on_events([again, traffic])
    (line,) = world.open(NOVEMBER).report.lines
    assert line.days_live == 2


def test_one_bad_change_does_not_hold_up_the_others(world: World) -> None:
    assert world.versions is not None
    unknown = change("nobody", CLAIMS_LINE_ID, "candidate", "live", at(11, 6))
    went_live(world, "v1", at(11, 6))
    world.finance.live.on_events([unknown])
    broken = events.Event(1, TOPIC_STATUS_CHANGED, {}, at(11, 6))
    version = replace(world.versions.get("version-1"), id="version-2", number=2, run_id="run-2")
    world.versions.versions["version-2"] = version
    good = change("version-2", CLAIMS_LINE_ID, "candidate", "live", at(11, 7))
    world.finance.live.on_events([unknown, broken, good])
    (line,) = world.open(NOVEMBER).report.lines
    assert line.versions == ["v1", "v2"]


def test_it_catches_up_with_the_registry_after_a_crash(world: World) -> None:
    """A version went live and another stopped while nobody listened."""
    assert world.versions is not None
    old = went_live(world, "v1", at(11, 6))
    world.versions.versions[old] = replace(
        world.versions.get(old),
        status=VersionStatus.ROLLBACK_TARGET,
        status_changed_at=at(11, 10),
    )
    world.versions.versions["version-2"] = replace(
        world.versions.get(old),
        id="version-2",
        number=2,
        run_id="run-2",
        status=VersionStatus.LIVE,
        status_changed_at=at(11, 10),
    )
    for _ in range(2):
        world.finance.live.catch_up()
        (line,) = world.open(NOVEMBER).report.lines
        assert (line.versions, line.days_live) == (["v1", "v2"], 25)
    # a version that is gone is not live for ever
    world.versions.versions.clear()
    world.finance.live.catch_up()
    later = Month.of(utc_now()).next().next()
    world.now = later.start + timedelta(days=1)
    assert not any(line.days_live for line in world.open(later).report.lines)


def test_the_live_time_of_a_deleted_line_ends(world: World) -> None:
    went_live(world, "v1", at(11, 6))
    world.finance.live.end_line(CLAIMS_LINE_ID, at(11, 8))
    del world.projects.lines[CLAIMS_LINE_ID]
    world.paid(at(11, 7), "3", line_id=CLAIMS_LINE_ID)
    report = world.open(NOVEMBER).report
    (line,) = report.lines
    assert (line.days_live, line.deleted, line.counts) == (3, True, True)
    # its costs are shown with the name that it had
    assert report.charges[0].line is not None
    assert report.charges[0].line.label == "Sample: Claims triage"


def test_it_says_when_nobody_could_tell_what_was_live(world: World) -> None:
    assert world.open(DECEMBER).report.live_times_known
    world.versions = None
    assert not world.open(DECEMBER).report.live_times_known
    world.finance.live.catch_up()  # does nothing, and raises nothing


def test_the_engine_listens_to_the_registry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the running engine: a stand-in for the registry is never written down, a real one is."""
    cost = registry.get(Cost)
    assert isinstance(cost, CostService)
    assert not cost.finance.live.known
    versions = FakeRegistry()
    monkeypatch.setattr(cost.finance.live, "_versions", lambda: versions)
    monkeypatch.setattr(cost.finance.live, "_projects", FakeProjects())
    sample = versions.get(ROLLBACK_VERSION_ID)
    now = utc_now()
    data = change(sample.id, sample.line_id, "canary", "live", now).data
    events.publish(TOPIC_STATUS_CHANGED, data)
    month = str(Month.of(now))
    for _ in range(100):
        lines = client.get(f"{URL}/months/{month}").json()["report"]["lines"]
        if any(line["days_live"] for line in lines):
            break
        time.sleep(0.05)  # the event comes from another thread
    assert [line["versions"] for line in lines if line["days_live"]] == [[sample.name]]


# the routes


def test_the_routes(client: TestClient) -> None:
    cost = registry.get(Cost)
    now = utc_now()
    cost.record(
        CostEntry(
            key="sample-1",
            occurred_at=now - timedelta(days=40),
            scope=CostScope(activity=Activity.SERVING, line_id=CLAIMS_LINE_ID),
            source=CostSource(SourceKind.REQUEST, "sample-1"),
            measured_amount=Money.from_decimal("5", "USD"),
        )
    )
    months = client.get(f"{URL}/months").json()["items"]
    first = months[-1]
    assert first["cannot_close"] is None
    assert months[0]["cannot_close"]["next_step"].startswith("Close it on ")
    assert first["summary"]["exact_amounts"] == [{"exact": "5", "currency": "USD"}]
    code = {"kind": "business_unit", "value": "Sample Insurance", "code": "BU-7"}
    assert client.post(f"{URL}/codes", json=code).status_code == 204
    assert code in client.get(f"{URL}/codes").json()["items"]

    address = f"{URL}/months/{first['month']}"
    closed = client.post(f"{address}/close")
    assert closed.status_code == 200
    assert closed.json()["report"]["closed_at"]
    assert closed.json()["comparison"][0]["is_equal"]
    again = client.post(f"{address}/close")
    assert (again.status_code, again.json()["code"]) == (409, "cost.month_closed")

    file = client.get(f"{address}/costs.csv")
    assert file.headers["content-type"] == "text/csv; charset=utf-8"
    assert digest(file.text) == closed.json()["costs_file_sha256"]
    assert file.content == client.get(f"{address}/costs.csv").content
    (row,) = read(file.text)
    assert (row["business_unit_code"], row["amount"]) == ("BU-7", "5")
    empty = client.get(f"{address}/costs.csv", params={"cost_centre": ""})
    assert read(empty.text) == []
    assert client.get(f"{address}/lines.csv").text.startswith("month,kind,counts,reason,")

    entry = client.get(f"{URL}/entries").json()["items"][0]
    body = {"amount": "4", "currency": "USD", "reason": "Sample reason"}
    client.post(f"{URL}/entries/{entry['id']}/corrections", json=body)
    following = str(Month.read(first["month"]).next())
    (late,) = client.get(f"{URL}/months/{following}/late-costs").json()["items"]
    assert (late["corrects"], late["exact_amount"]) == (entry["id"], "-1 USD")

    rule = client.get(f"{URL}/counting-rule").json()
    assert rule["rule"]["at_least_days"] == 1
    changed = client.post(f"{URL}/counting-rule", json={**rule["rule"], "at_least_days": 3})
    assert "at least 3 days" in changed.json()["text"]
    wrong = client.post(f"{URL}/counting-rule", json={**rule["rule"], "at_least_days": 0})
    assert wrong.status_code == 422
    assert client.get(f"{URL}/months/soon").json()["code"] == "cost.month_not_clear"
