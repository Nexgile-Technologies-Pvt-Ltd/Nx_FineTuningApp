"""The routes of a refresh, on a whole engine whose documents and trainings are made up."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.registry import Registry
from nx_engine.contracts.sources import Sources
from nx_engine.contracts.training import RunState, Training
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.fakes.training import sample_spec

from .library import Library

URL = "/api/v1/monitoring"
LINE = f"{URL}/lines/{CLAIMS_LINE_ID}"
RULES = {"is_automatic": True, "wait_hours": 6, "days_between": 3, "keep_percent": 30}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    more = {"training", "datasets", "curation", "sources"}
    return replace(settings, disable_modules=settings.disable_modules | more)


@pytest.fixture
def library(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Library:
    """One guide has changed since the live version was trained."""
    registry: Any = modules.get(Registry)
    run = modules.get(Training).launch(
        sample_spec(), project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID
    )
    live = registry.versions[LIVE_VERSION_ID]
    library = Library(registry)
    registry.versions[LIVE_VERSION_ID] = replace(live, run_id=run.id)
    real = modules.get

    def get(contract: Any) -> Any:
        mine = {"Sources": library.sources, "Datasets": library.datasets}
        return {**mine, "Curation": library.curation}.get(contract.__name__) or real(contract)

    monkeypatch.setattr(modules, "get", get)
    assert modules.get(Sources) is library.sources
    library.change(3, p4="The limit is 40 days now.")
    library.cut()
    library.add_rows(3, 4)
    return library


def until(condition: Callable[[], bool]) -> None:
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end, "it did not happen in 20 seconds"
        time.sleep(0.02)


def test_a_refresh_from_the_plan_to_its_end(client: TestClient, library: Library) -> None:
    plan = client.get(f"{LINE}/refresh/plan").json()
    assert plan["problem"] is None, plan
    assert [it["name"] for it in plan["documents"]] == ["Sample guide 3.pdf"]
    assert (plan["rows_total"], plan["rows_out"], plan["rows_new"]) == (110, 1, 1)
    answer = client.post(f"{LINE}/refreshes", json={"reason": "The new guide is out."})
    assert answer.status_code == 201, answer.text
    refresh = answer.json()
    assert (refresh["trigger"], refresh["started_by"]) == ("person", "Local user")
    path = f"{URL}/refreshes/{refresh['id']}"
    until(lambda: client.get(path).json()["run_id"] is not None)
    now = client.get(path).json()
    assert (now["state"], now["step"]) == ("running", "training")
    assert now["notes"][0]["text"] == "Local user started it: The new guide is out."
    current = client.get(f"{LINE}/refresh").json()["current"]
    assert (current["id"], current["run_id"]) == (now["id"], now["run_id"])
    assert client.post(f"{LINE}/refreshes", json={}).status_code == 409
    assert client.post(f"{path}/go-on").json()["code"] == "monitoring.refresh_not_possible"
    stopped = client.post(f"{path}/cancel", json={"reason": "Not today."}).json()
    assert (stopped["state"], stopped["reason"]) == (
        "cancelled",
        "Local user stopped it. Not today.",
    )
    assert modules.get(Training).get_run(now["run_id"]).state is RunState.CANCELLED
    [listed] = client.get(f"{LINE}/refreshes").json()
    assert (listed["id"], listed["notes"]) == (refresh["id"], [])


def test_the_rules(client: TestClient) -> None:
    now = client.get(f"{LINE}/refresh").json()["rules"]
    assert (now["is_automatic"], now["goes_live_alone"], now["keep_percent"]) == (False, False, 20)
    changed = client.put(f"{LINE}/refresh/rules", json=RULES).json()["rules"]
    assert changed == now | RULES
    refused = client.put(f"{LINE}/refresh/rules", json=RULES | {"keep_percent": 0})
    assert (refused.status_code, refused.json()["code"]) == (
        422,
        "monitoring.refresh_rules_not_valid",
    )
    alone = f"{LINE}/refresh/goes-live-alone"
    assert client.put(alone, json={"is_on": True, "reason": ""}).status_code == 422
    on = client.put(alone, json={"is_on": True, "reason": "The tests cover all."}).json()["rules"]
    assert (on["goes_live_alone"], on["alone_reason"]) == (True, "The tests cover all.")
    assert on["alone_allowed_by"] == "Local user"
    assert on["wait_hours"] == 6
    off = client.put(alone, json={"is_on": False, "reason": "Look first."}).json()["rules"]
    assert (off["goes_live_alone"], off["alone_allowed_by"]) == (False, None)


def test_a_line_that_has_nothing_to_refresh(client: TestClient) -> None:
    other = f"{URL}/lines/{FRAUD_LINE_ID}"
    assert client.get(f"{other}/refresh/plan").json()["problem"] == "No version is live."
    refused = client.post(f"{other}/refreshes", json={})
    assert (refused.status_code, refused.json()["code"]) == (
        409,
        "monitoring.refresh_not_possible",
    )
    assert refused.json()["next_step"]


def test_what_does_not_exist(client: TestClient) -> None:
    for path in ("refresh", "refresh/plan", "refreshes"):
        assert client.get(f"{URL}/lines/{new_id()}/{path}").status_code == 404, path
    assert client.get(f"{URL}/refreshes/{new_id()}").status_code == 404
    assert client.post(f"{URL}/refreshes/{new_id()}/go-on").status_code == 404
    assert client.post(f"{URL}/refreshes/{new_id()}/cancel", json={}).status_code == 404
