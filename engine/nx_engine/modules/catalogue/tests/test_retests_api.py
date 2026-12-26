"""The routes for tests of new base models. The other modules are stand-ins with made-up data."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.registry import Registry
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.modules.catalogue.service import CatalogueService

RETESTS = "/api/v1/catalogue/retests"
CLAIMS = f"{RETESTS}/lines/{CLAIMS_LINE_ID}"
NEW = "ministral-3-3b"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The made-up test sets and the made-up computer, also when the real modules are switched on.
    What the computer of the test can train is not the question here."""
    return replace(settings, disable_modules=settings.disable_modules | {"compute", "evaluation"})


@pytest.fixture
def service(client: TestClient) -> Iterator[CatalogueService]:
    """Without its thread, so that a test decides when it goes on."""
    found = registry.get(Catalogue)
    assert isinstance(found, CatalogueService)
    found.retests.wake = lambda: None
    found.files.addresses.allow(found.files.addresses.get(None))
    yield found


def refused(answer: Any, status: int, code: str) -> dict[str, Any]:
    body: dict[str, Any] = answer.json()
    assert (answer.status_code, body["code"]) == (status, code), body
    assert body["next_step"]
    return body


def test_the_lines_with_a_live_version(client: TestClient, service: CatalogueService) -> None:
    page = client.get(f"{RETESTS}/lines").json()
    [claims] = [row for row in page["items"] if row["line_id"] == CLAIMS_LINE_ID]
    live = registry.get(Registry).live(CLAIMS_LINE_ID)
    assert live
    assert (claims["live_version_name"], claims["newest"]) == (live.name, None)
    assert page["without_live"] > 0
    assert page["missing"] == []


def test_the_page_of_a_line(client: TestClient, service: CatalogueService) -> None:
    page = client.get(CLAIMS).json()
    assert page["problem"] is None
    assert page["test_set_version"] == 2
    [offer] = [one for one in page["offers"] if one["model_id"] == NEW]
    assert (offer["runs_here"], offer["is_here"], offer["was_tested"]) == ("yes", False, False)
    assert page["left_out"] > 0, "for example a model whose conditions nobody confirmed"
    other = client.get(f"{RETESTS}/lines/{FRAUD_LINE_ID}").json()
    assert other["problem"] == (
        "No version of this model line answers real users, so there is nothing to compare."
    )
    assert other["next_step"] == "Release a version first."
    refused(client.get(f"{RETESTS}/lines/nobody"), 404, "projects.line_not_found")


def test_from_the_plan_to_the_cancel(client: TestClient, service: CatalogueService) -> None:
    plan = client.post(f"{CLAIMS}/plan", json={"model_ids": [NEW], "tune": True}).json()
    assert plan["models"][0]["model_name"] == "Ministral 3 3B"
    assert client.get(CLAIMS).json()["tests"] == []

    start = {"model_ids": [NEW], "tune": True, "seen_cost": plan["cost"]["high"]}
    test = client.post(f"{CLAIMS}/tests", json=start)
    assert test.status_code == 201, test.json()
    assert (test.json()["state"], test.json()["trigger"]) == ("running", "person")
    refused(client.post(f"{CLAIMS}/tests", json=start), 409, "catalogue.retest_not_possible")
    row = client.get(f"{RETESTS}/lines").json()["items"][0]
    assert row["newest"]["id"] == test.json()["id"]

    ended = client.post(f"{RETESTS}/tests/{test.json()['id']}/cancel").json()
    assert (ended["state"], ended["headline"]) == ("cancelled", "Somebody stopped this test.")
    refused(client.post(f"{RETESTS}/tests/nobody/cancel"), 404, "catalogue.retest_not_found")


def test_a_schedule(client: TestClient, service: CatalogueService) -> None:
    refused(
        client.put(f"{CLAIMS}/schedule", json={"every": "month", "starts_alone": True}),
        409,
        "catalogue.retest_not_possible",
    )
    wanted = {
        "every": "quarter",
        "starts_alone": True,
        "most_cost": {"amount_micros": "20000000", "currency": "USD"},
    }
    kept = client.put(f"{CLAIMS}/schedule", json=wanted).json()
    assert (kept["every"], kept["starts_alone"]) == ("quarter", True)
    assert kept["next_at"]
    assert client.get(CLAIMS).json()["schedule"] == kept
    off = client.put(f"{CLAIMS}/schedule", json={}).json()
    assert (off["every"], off["next_at"]) == (None, None)


def test_a_proposed_test_waits_for_a_yes(client: TestClient, service: CatalogueService) -> None:
    from nx_engine.modules.catalogue.retests.records import RetestState, RetestTrigger

    retests = service.retests
    plan = retests.plan(CLAIMS_LINE_ID, [NEW], tune=False)
    test = retests._new(plan, False, RetestTrigger.SCHEDULE, RetestState.ASKS)
    retests._begin(test)
    seen = client.get(CLAIMS).json()["tests"][0]
    assert (seen["state"], seen["trigger"]) == ("asks", "schedule")
    yes = client.post(f"{RETESTS}/tests/{test.id}/start", json={"seen_cost": None}).json()
    assert (yes["id"], yes["state"]) == (test.id, "running")
    refused(
        client.post(f"{RETESTS}/tests/{test.id}/start", json={}),
        409,
        "catalogue.retest_not_possible",
    )
