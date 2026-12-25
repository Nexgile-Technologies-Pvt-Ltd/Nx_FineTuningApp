"""The routes of the ledger and the budgets, with the real price book."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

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
from nx_engine.contracts.pricing import Pricing, TokenUsage
from nx_engine.core import registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

URL = "/api/v1/cost"
OPUS = "claude-opus-5-6"


def used(key: str, tokens_in: int = 1_000_000) -> CostEntry:
    return CostEntry(
        key=key,
        occurred_at=utc_now(),
        scope=CostScope(activity=Activity.SERVING, line_id=CLAIMS_LINE_ID, agent_id="agent-1"),
        source=CostSource(SourceKind.REQUEST, key),
        item=OPUS,
        path="direct:anthropic",
        usage=TokenUsage(tokens_in, 0),
    )


@pytest.fixture
def cost(client: TestClient) -> Cost:
    return registry.get(Cost)


def test_totals_name_their_owners_and_show_what_has_no_price(
    client: TestClient, cost: Cost
) -> None:
    cost.record(used("r1"))
    cost.record(replace(used("r2"), item="a-model-without-a-price"))
    totals = client.get(f"{URL}/totals", params={"group_by": "line"}).json()
    (row,) = totals["rows"]
    assert row["key"] == CLAIMS_LINE_ID
    assert row["label"] != CLAIMS_LINE_ID
    assert row["amounts"] == [{"amount_micros": "4000000", "currency": "USD"}]
    assert (row["entries"], row["open_entries"], row["input_tokens"]) == (2, 1, "2000000")
    assert totals["total"]["amounts"] == row["amounts"]

    (entry,) = client.get(f"{URL}/entries", params={"open_only": True}).json()["items"]
    assert (entry["source_id"], entry["amount"], entry["price_id"]) == ("r2", None, None)
    assert client.get(f"{URL}/entries/{entry['id']}").json()["amount_now"] is None


def test_an_entry_opens_its_request_and_its_price(client: TestClient, cost: Cost) -> None:
    saved = cost.record(used("r1", 1)).entry
    entry = client.get(f"{URL}/entries/{saved.id}").json()["entry"]
    assert (entry["source_kind"], entry["source_id"]) == ("request", "r1")
    price = client.get(f"/api/v1/pricing/prices/{entry['price_id']}").json()["price"]
    assert price["item"] == OPUS
    assert registry.get(Pricing).get(entry["price_id"]) is not None
    assert entry["amount"]["amount_micros"] == "4"
    assert entry["exact_amount"] == "0.000004 USD"
    assert entry["project"]["id"] == CLAIMS_PROJECT_ID
    missing = client.get(f"{URL}/entries/{new_id()}")
    assert (missing.status_code, missing.json()["code"]) == (404, "cost.entry_not_found")


def test_a_correction_adds_an_entry(client: TestClient, cost: Cost) -> None:
    saved = cost.record(used("r1")).entry
    url = f"{URL}/entries/{saved.id}"
    before = utc_now()
    body = {"amount": "3.5", "currency": "USD", "reason": "The bill says so"}
    added = client.post(f"{url}/corrections", json=body)
    assert added.status_code == 201
    assert added.json()["amount"]["amount_micros"] == "-500000"
    details = client.get(url).json()
    assert details["corrections"] == [added.json()]
    assert details["entry"]["exact_amount"] == "4 USD"
    assert (details["exact_now"], details["amount_now"]["amount_micros"]) == ("3.5 USD", "3500000")
    now = client.get(f"{URL}/totals").json()["total"]
    old = client.get(f"{URL}/totals", params={"known_at": before.isoformat()}).json()["total"]
    assert now["amounts"][0]["amount_micros"] == "3500000"
    assert old["amounts"][0]["amount_micros"] == "4000000"
    no_reason = client.post(f"{url}/corrections", json={**body, "reason": " "})
    assert no_reason.status_code == 422


def test_what_is_not_assigned_can_be_listed(client: TestClient, cost: Cost) -> None:
    lone = CostScope(activity=Activity.GENERATION)
    cost.record(replace(used("r1"), scope=lone))
    cost.record(used("r2"))
    rows = client.get(f"{URL}/totals", params={"group_by": "project"}).json()["rows"]
    assert [row["label"] for row in rows if row["key"] is None] == ["Not assigned"]
    (entry,) = client.get(f"{URL}/entries", params={"project_id": ""}).json()["items"]
    assert entry["source_id"] == "r1"
    later = (utc_now() + timedelta(hours=1)).isoformat()
    assert client.get(f"{URL}/entries", params={"start": later}).json()["items"] == []


def test_budgets_are_set_changed_and_removed(client: TestClient, cost: Cost) -> None:
    cost.record(used("r1"))
    body = {
        "name": "Claims",
        "scope": "project",
        "scope_id": CLAIMS_PROJECT_ID,
        "limit": "5",
        "currency": "USD",
    }
    saved = client.post(f"{URL}/budgets", json=body).json()
    assert saved["spent"]["amount_micros"] == "4000000"
    assert (saved["percent_used"], saved["left"]["amount_micros"]) == (80.0, "1000000")
    assert saved["scope_label"] != CLAIMS_PROJECT_ID

    raised = {**body, "limit": "50"}
    refused = client.post(f"{URL}/budgets", json=raised)
    assert (refused.status_code, refused.json()["code"]) == (422, "cost.budget_raise_needs_reason")
    assert client.post(f"{URL}/budgets", json={**raised, "reason": "Winter"}).status_code == 200
    (listed,) = client.get(f"{URL}/budgets").json()["items"]
    assert (listed["id"], listed["limit"]["amount_micros"]) == (saved["id"], "50000000")

    remove = f"{URL}/budgets/{saved['id']}/remove"
    assert client.post(remove, json={"reason": ""}).status_code == 422
    assert client.post(remove, json={"reason": "Wrong project"}).status_code == 204
    assert client.get(f"{URL}/budgets").json()["items"] == []
    assert client.post(remove, json={"reason": "Again"}).status_code == 404
    # a new budget counts what was spent before
    assert client.post(f"{URL}/budgets", json=body).json()["percent_used"] == 80.0


def test_owners_with_costs_can_be_chosen(client: TestClient, cost: Cost) -> None:
    cost.record(used("r1"))
    projects = client.get(f"{URL}/owners", params={"scope": "project"}).json()["items"]
    agents = client.get(f"{URL}/owners", params={"scope": "agent"}).json()["items"]
    assert [owner["id"] for owner in projects] == [CLAIMS_PROJECT_ID]
    assert agents == [{"id": "agent-1", "label": "agent-1"}]
