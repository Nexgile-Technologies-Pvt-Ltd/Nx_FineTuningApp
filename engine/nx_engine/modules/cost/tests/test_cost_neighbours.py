"""The ledger beside the other real modules: prices that change, and lines that go. All made up."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.cost import (
    BUDGET_ALERT,
    Activity,
    Budget,
    BudgetScope,
    Cost,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    GroupBy,
    SourceKind,
)
from nx_engine.contracts.pricing import Money, TokenUsage
from nx_engine.core import events, registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now

PROJECTS = "/api/v1/projects"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "Nx Tést data", token="test-token", allow_fakes=True)


def post(client: TestClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    answer = client.post(path, json=body)
    assert answer.status_code < 300, answer.text
    return dict(answer.json())


@pytest.fixture
def line(client: TestClient) -> dict[str, Any]:
    owner = {"owner_name": "Sample Owner"}
    about = {"name": "Sample claims", "business_unit": "Sample unit", **owner}
    project = post(client, PROJECTS, about)
    task = {"name": "Sample letters", "task_description": "Made up", **owner}
    return post(client, f"{PROJECTS}/{project['id']}/lines", task)


def used(line_id: str, model: str = "claude-opus-5-6") -> CostEntry:
    return CostEntry(
        key=f"sample-{model}",
        occurred_at=utc_now(),
        scope=CostScope(activity=Activity.SERVING, line_id=line_id),
        source=CostSource(SourceKind.REQUEST, "sample"),
        item=model,
        path="direct:anthropic",
        usage=TokenUsage(1_000_000, 0),
    )


def soon(is_true: Callable[[], bool]) -> None:
    """Events go out from another thread, a tenth of a second later."""
    for _ in range(100):
        if is_true():
            return
        time.sleep(0.05)
    raise AssertionError("it did not happen within 5 seconds")


def test_a_price_that_becomes_known_fills_the_costs_that_waited_for_it(
    client: TestClient, line: dict[str, Any]
) -> None:
    cost = registry.get(Cost)
    entry = cost.record(used(line["id"], "sample-unpriced")).entry
    assert entry.is_open
    price = {
        "item": "sample-unpriced",
        "path": "direct:anthropic",
        "currency": "USD",
        "starts_on": "2026-01-01",
        "rates": [{"input": "3", "output": "5"}],
        "source_url": "https://example.com/prices",
        "read_on": "2026-01-01",
    }
    answer = client.post("/api/v1/pricing/prices", json=price)
    assert answer.status_code == 201, answer.text
    url = f"/api/v1/cost/entries/{entry.id}"
    soon(lambda: client.get(url).json()["amount_now"] is not None)
    assert client.get(url).json()["amount_now"]["amount_micros"] == "3000000"


def test_an_alert_of_a_budget_reaches_the_other_modules(line: dict[str, Any]) -> None:
    heard: list[events.Event] = []
    stop = events.subscribe(BUDGET_ALERT, heard.extend)
    cost = registry.get(Cost)
    limit = Money.from_decimal("5", "USD")
    budget = Budget(name="Sample", scope=BudgetScope.LINE, scope_id=line["id"], limit=limit)
    saved = cost.set_budget(budget)
    cost.record(used(line["id"]))  # 4 of 5 USD
    soon(lambda: len(heard) == 2)
    stop()
    owner = {"project_id": line["project_id"], "line_id": line["id"]}
    assert [one.data for one in heard] == [
        {"budget_id": saved.id, "percent": 50, **owner},
        {"budget_id": saved.id, "percent": 80, **owner},
    ]


def test_a_deleted_line_takes_its_budgets_along_and_leaves_its_costs(
    client: TestClient, line: dict[str, Any]
) -> None:
    cost = registry.get(Cost)
    limit = Money.from_decimal("50", "USD")
    for scope, owner in ((BudgetScope.LINE, "id"), (BudgetScope.PROJECT, "project_id")):
        cost.set_budget(Budget(name="Sample", scope=scope, scope_id=line[owner], limit=limit))
    cost.record(used(line["id"]))
    before = cost.totals(GroupBy.NOTHING, CostFilter(line_id=line["id"])).total

    path = f"{PROJECTS}/lines/{line['id']}"
    loss = client.get(f"{path}/loss").json()
    assert {"kind": "budgets", "count": 1} in [
        {"kind": one["kind"], "count": one["count"]} for one in loss["deleted"]
    ]
    [kept] = [one for one in loss["kept"] if one["kind"] == "costs in the ledger"]
    assert "totals of past months" in kept["kept_because"]

    gone = client.delete(path, params={"confirm_name": line["name"]})
    assert gone.status_code == 204, gone.text
    assert cost.budgets(BudgetScope.LINE, line["id"]) == ()
    assert len(cost.budgets(BudgetScope.PROJECT, line["project_id"])) == 1
    assert cost.totals(GroupBy.NOTHING, CostFilter(line_id=line["id"])).total == before
