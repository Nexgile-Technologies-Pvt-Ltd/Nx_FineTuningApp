"""The routes of a removal, on a whole engine whose documents and models are made up."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import Security
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from . import keepers, test_api_refresh
from .library import Library
from .test_api_refresh import until

URL = "/api/v1/monitoring/removals"
library = test_api_refresh.library


@pytest.fixture
def settings(settings: Settings) -> Settings:
    make: Callable[[Settings], Settings] = test_api_refresh.settings.__wrapped__  # type: ignore[attr-defined]
    return make(settings)


def wait(client: TestClient, id: str, *states: str) -> Any:
    found: dict[str, Any] = {}

    def is_there() -> bool:
        found.update(client.get(f"{URL}/{id}").json())
        return found["about"]["state"] in states

    until(is_there)
    return found


def test_from_a_withdrawn_document_to_the_report(client: TestClient, library: Library) -> None:
    security = modules.get(Security)
    keepers.register(security, library.sources, library.datasets, library.registry)
    request = {
        "project_id": CLAIMS_PROJECT_ID,
        "document_ids": [library.id_of(5)],
        "title": "Request <12>",
        "request": "By letter.",
    }
    started = client.post(f"{URL}/documents", json=request)
    assert started.status_code == 201, started.text
    id = started.json()["about"]["id"]
    plan = wait(client, id, "to_decide")
    assert [it["id"] for it in client.get(URL).json()] == [id]
    assert client.get(URL, params={"project_id": new_id()}).json() == []
    [line] = plan["lines"]
    assert (line["line_id"], line["can_replace"], line["choice"]) == (CLAIMS_LINE_ID, True, None)
    no_report = client.get(f"{URL}/{id}/report")
    assert (no_report.status_code, no_report.json()["code"]) == (
        422,
        "monitoring.removal_not_valid",
    )

    choice = {"line_id": CLAIMS_LINE_ID, "choice": "take_out"}
    decision = {"lines": [], "searched_at": plan["searched_at"], "reason": "It was withdrawn."}
    refused = client.post(f"{URL}/{id}/decide", json=decision)
    assert refused.status_code == 422
    assert "Nobody has decided about" in refused.json()["detail"]
    decided = client.post(f"{URL}/{id}/decide", json={**decision, "lines": [choice]})
    assert decided.status_code == 200, decided.text
    until(lambda: bool(client.get("/api/v1/monitoring/alerts").json()))
    alerts = client.get("/api/v1/monitoring/alerts").json()
    assert client.get(f"{URL}/{id}").json()["has_rest"]
    assert [(it["kind"], it["removal_id"]) for it in alerts] == [("removal_waits", id)]
    library.cut()
    client.post(f"{URL}/{id}/try-again")
    done = wait(client, id, "done")
    assert done["report"]["is_clean"]
    page = client.get(f"{URL}/{id}/report")
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert "Removal “Request &lt;12&gt;”" in page.text
    assert "Sample guide 5.pdf" in page.text
    assert "Backups" in page.text


def test_a_person_and_an_accepted_risk(client: TestClient, library: Library) -> None:
    library.change(7, p2="Anna Müller signed it.")
    request = {"project_id": CLAIMS_PROJECT_ID, "names": ["Anna Müller"], "title": "Request 13"}
    id = client.post(f"{URL}/person", json=request).json()["about"]["id"]
    assert "Müller" not in str(wait(client, id, "to_confirm"))
    found = client.get(f"{URL}/{id}/spellings").json()
    assert [it["spelling"]["text"] for it in found["suggested"]] == ["Anna Müller"]
    assert found["suggested"][0]["is_likely"]
    documents = [it["id"] for it in found["documents"]]
    assert documents == [library.id_of(7)]
    client.post(
        f"{URL}/{id}/confirm", json={"spellings": ["Anna Müller"], "document_ids": documents}
    )
    wait(client, id, "to_decide")
    client.post(f"{URL}/{id}/search-again")
    wait(client, id, "to_decide")
    late = client.post(f"{URL}/{id}/accept-risk", json={"until": "2020-01-01", "reason": "Yes."})
    assert late.status_code == 422
    soon = {"until": "2027-03-01T00:00:00Z", "reason": "The contract ends then."}
    accepted = client.post(f"{URL}/{id}/accept-risk", json=soon).json()
    assert (accepted["about"]["state"], accepted["decided_by"]) == ("accepted", "Local user")
    assert "until" in str(accepted["report"]["stays"][0])
    again = client.post(f"{URL}/{id}/cancel", json={})
    assert (again.status_code, again.json()["code"]) == (409, "monitoring.removal_state")


def test_nothing_is_there(client: TestClient) -> None:
    for path in ("", "/spellings", "/report"):
        missing = client.get(f"{URL}/{new_id()}{path}")
        assert (missing.status_code, missing.json()["code"]) == (
            404,
            "monitoring.removal_not_found",
        )
