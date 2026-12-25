"""The routes and the files of net savings. Every number and name here is made up."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.cost import Activity, Cost
from nx_engine.contracts.router import Result
from nx_engine.core import registry
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID, SERVICE_LINE_ID

from .savings_world import SavingsWorld, read_month

URL = "/api/v1/cost"


@pytest.fixture
def world(client: TestClient) -> SavingsWorld:
    """The made-up month, behind the real routes."""
    made = SavingsWorld()
    registry.current().provide(Cost, made.cost)
    return made


@pytest.fixture
def december(world: SavingsWorld) -> SavingsWorld:
    world.play(read_month())
    return world


def micros(amount: dict[str, str]) -> int:
    return int(amount["amount_micros"])


def test_the_month_and_one_line_say_the_same(client: TestClient, december: SavingsWorld) -> None:
    month = client.get(f"{URL}/savings/2026-12").json()
    assert (month["label"], month["is_over"], month["spread_months"]) == ("December 2026", True, 12)
    assert [it["line"]["id"] for it in month["lines"]] == [FRAUD_LINE_ID, CLAIMS_LINE_ID]
    fraud, claims = month["lines"]
    assert (micros(fraud["net"]), micros(claims["net"])) == (-199_950_000, 329_900_000)
    assert micros(month["sums"][0]["net"]) == 129_950_000
    assert "spread over 12 months" in " ".join(it["text"] for it in month["method"])

    opened = client.get(f"{URL}/savings/2026-12/lines/{CLAIMS_LINE_ID}").json()
    assert opened["saving"] == claims
    assert opened["baseline"]["cached_input_per_million"]["amount_micros"] == "500000"
    # each amount of the statement can be opened, and its rows add up to it
    of_day = {
        "idle_gpus": "idle_gpus",
        "failed_answers": "failed_answers",
        "lost_cache": "lost_cache",
    }
    amounts = {it["kind"]: micros(it["amount"]) for it in claims["deductions"]}
    for kind, column in of_day.items():
        assert sum(micros(day[column]) for day in opened["days"]) == amounts[kind]
    assert sum(micros(day["old_cost"]) for day in opened["days"]) == micros(claims["old_cost"])
    assert sum(micros(d["answers_cost"]) for d in opened["days"]) == micros(claims["answers_cost"])
    for kind in ("training", "examples", "evaluation"):
        parts = [micros(it["part"]) for it in opened["made"] if it["kind"] == kind]
        assert sum(parts) == amounts[kind]


def test_the_costs_behind_a_deduction_are_in_the_ledger(
    client: TestClient, december: SavingsWorld
) -> None:
    chosen = {
        "line_id": CLAIMS_LINE_ID,
        "activity": "serving",
        "start": "2026-12-01T00:00:00Z",
        "end": "2027-01-01T00:00:00Z",
        "idle": "true",
        "limit": "200",
    }
    entries = client.get(f"{URL}/entries", params=chosen).json()["items"]
    assert len(entries) == 62 and all(it["idle"] for it in entries)
    assert sum(micros(it["amount"]) for it in entries) == 124_000_000


def test_the_failed_requests_come_from_the_log(client: TestClient, december: SavingsWorld) -> None:
    url = f"{URL}/savings/2026-12/lines/{CLAIMS_LINE_ID}/failed"
    first = client.get(url, params={"limit": 20}).json()
    second = client.get(url, params={"limit": 20, "cursor": first["next_cursor"]}).json()
    found = first["items"] + second["items"]
    assert (len(found), second["next_cursor"]) == (31, None)
    assert {it["result"] for it in found} == {Result.INTERRUPTED.value}


def test_the_table_adds_up_when_a_stranger_reads_it(
    client: TestClient, december: SavingsWorld
) -> None:
    december.pay(SERVICE_LINE_ID, Activity.TRAINING, december.at(3), "5")
    answer = client.get(f"{URL}/savings/2026-12/savings.csv")
    assert answer.headers["content-type"] == "text/csv; charset=utf-8"
    rows = list(csv.DictReader(io.StringIO(answer.text, newline="")))
    for line in (CLAIMS_LINE_ID, FRAUD_LINE_ID):
        of_line = [it for it in rows if it["model_line_id"] == line]
        net = next(Decimal(it["amount"]) for it in of_line if it["item"] == "Net saving")
        parts = [it for it in of_line if it["item"] not in ("Gross saving", "Net saving")]
        assert sum(Decimal(it["amount"]) for it in parts if it["amount"]) == net
    fraud_cache = next(
        it for it in rows if it["item"] == "Lost prompt cache" and it["model_line_id"] == line
    )
    assert fraud_cache["amount"] == "" and fraud_cache["note"].startswith("not available.")
    [service] = [it for it in rows if it["model_line_id"] == SERVICE_LINE_ID]
    assert service["amount"] == "" and service["note"].startswith("no baseline.")


def test_the_page_has_the_method_first_and_runs_nothing(
    client: TestClient, december: SavingsWorld
) -> None:
    line = december.projects.get_line(CLAIMS_LINE_ID)
    december.projects.lines[line.id] = replace(line, name="<script>alert(1)</script>")
    answer = client.get(f"{URL}/savings/2026-12/page")
    assert answer.headers["content-type"] == "text/html; charset=utf-8"
    page = answer.text
    assert "<script" not in page and "http" not in page.replace("http-equiv", "")
    first = page.index("How this is calculated")
    assert first < page.index("All model lines") < page.index("What making the model cost")
    assert "break-before:page" in page
    words = re.sub(r"<[^>]+>", " ", page)
    for expected in ("329.90 USD", "-199.95 USD", "129.95 USD", "Not available", "October 2026"):
        assert expected in words
    assert "&lt;script&gt;alert(1)" in page


def test_a_month_that_runs_says_so_on_the_page(client: TestClient, world: SavingsWorld) -> None:
    world.now = world.at(20)
    page = client.get(f"{URL}/savings/2026-12/page").text
    assert "This month is not over" in page
    assert "No model line had costs or requests in this month." in page


def test_the_spread_can_be_changed(client: TestClient, december: SavingsWorld) -> None:
    assert client.get(f"{URL}/spread").json() == {"months": 12}
    assert client.post(f"{URL}/spread", json={"months": 6}).json() == {"months": 6}
    assert client.post(f"{URL}/spread", json={"months": 0}).status_code == 422
    month = client.get(f"{URL}/savings/2026-12").json()
    claims = next(it for it in month["lines"] if it["line"]["id"] == CLAIMS_LINE_ID)
    assert micros(claims["deductions"][0]["amount"]) == 10_000_000
    assert "over 6 months" in claims["deductions"][0]["detail"]


@pytest.mark.parametrize(
    ("month", "code"), [("2027-02", "cost.month_not_begun"), ("12-2026", "cost.month_not_clear")]
)
def test_a_month_that_makes_no_sense_is_refused(
    client: TestClient, world: SavingsWorld, month: str, code: str
) -> None:
    for path in ("", "/page", "/savings.csv", f"/lines/{CLAIMS_LINE_ID}"):
        answer = client.get(f"{URL}/savings/{month}{path}")
        assert (answer.status_code, answer.json()["code"]) == (422, code)


def test_the_app_never_works_out_a_saving_from_a_stand_in(client: TestClient) -> None:
    """Without the router and without a baseline there is a reason, and no number."""
    answer = client.get(f"{URL}/savings/2026-12/lines/{CLAIMS_LINE_ID}").json()
    assert answer["saving"]["net"] is None
    assert answer["saving"]["state"] in ("no_baseline", "traffic_unknown")
