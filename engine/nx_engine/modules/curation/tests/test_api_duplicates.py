"""The routes for copies, as a screen uses them."""

from __future__ import annotations

from fastapi.testclient import TestClient

from nx_engine.contracts.llm import Llm
from nx_engine.contracts.sources import DocumentState
from nx_engine.core import registry
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .test_api_privacy import ok
from .test_duplicates import NoEmbeddings, words

URL = "/api/v1/curation/duplicates"
HERE = {"project_id": PROJECT}


def test_from_the_preview_to_the_undo(
    client: TestClient, service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    registry.current().provide(Llm, NoEmbeddings())
    plan, copy = add("Plan.pdf", words(1)), add("Plan (copy).pdf", words(1))
    fee = add("Fee.pdf", words(2), "The fee is 500 euros for Mr Paul Muster.")
    old_fee = add("Fee old.pdf", words(2), "The fee is 5,000 euros for Mr Paul Muster.")

    start = ok(client.get(URL, params=HERE))
    assert (start["report"], start["run"], start["groups"]) == (None, None, 0)
    run = ok(client.post(f"{URL}/runs", json=HERE), 202)
    service.runs.wait(run["id"])

    overview = ok(client.get(URL, params=HERE))
    assert (overview["groups"], overview["suggested"], overview["look"]) == (2, 1, 1)
    assert overview["removed"] == 0
    assert overview["report"]["meaning_skipped"] and not overview["report"]["outdated"]
    groups = ok(client.get(f"{URL}/groups", params=HERE))["items"]
    first = next(group for group in groups if group["suggested"])
    assert first["kept_document_id"] == plan.id
    assert first["kept_text"] == "The names of the others say that they are copies"
    second = next(group for group in groups if group["look"])
    assert second["documents"][1]["look_text"] == "A number is different"
    assert second["weakest"]["likeness"] < 1

    params = {"one_id": fee.id, "two_id": old_fee.id}
    difference = ok(client.get(f"{URL}/difference", params=params))
    assert [s["text"] for s in difference["segments"] if s["matters"]] == ["500", "5,000"]
    assert "Muster" not in str(difference)

    # Confirm what was shown, and undo it.
    refused = client.post(f"{URL}/removals", json={**HERE, "state": "older"})
    assert (refused.status_code, refused.json()["code"]) == (409, "curation.shown_is_old")
    step = ok(client.post(f"{URL}/removals", json={**HERE, "state": overview["state"]}), 201)
    assert step["documents"] == 1
    assert ok(client.get(URL, params=HERE))["removed"] == 1
    steps = ok(client.get(f"{URL}/steps", params=HERE))
    assert [(row["id"], row["removed"]) for row in steps] == [(step["step_id"], 1)]

    sources.set_state(plan.id, DocumentState.DELETED)
    (lost,) = ok(client.get(f"{URL}/lost", params=HERE))
    assert (lost["suggested_id"], lost["suggested_name"]) == (copy.id, "Plan (copy).pdf")
    sources.set_state(plan.id, DocumentState.READY)
    ok(client.post(f"{URL}/undo", json={**HERE, "step_id": step["step_id"]}))
    assert ok(client.get(URL, params=HERE)) == {
        **overview,
        "run": ok(client.get(f"/api/v1/curation/runs/{run['id']}")),
    }

    # One group: another document stays, then all stay.
    assert client.post(f"{URL}/keep", json={**HERE, "document_id": old_fee.id}).status_code == 204
    group = ok(client.get(f"{URL}/groups/{second['id']}"))
    assert (group["kept_document_id"], group["kept_because"]) == (old_fee.id, "by_hand")
    body = {"kept_document_id": old_fee.id, "document_ids": [fee.id]}
    ok(client.post(f"{URL}/groups/{second['id']}/removals", json=body), 201)
    ok(client.post(f"{URL}/undo", json={**HERE, "group_id": second["id"]}))
    group = ok(client.post(f"{URL}/groups/{second['id']}/keep-all"))
    assert (group["look"], group["suggested"], group["removed"]) == (0, 0, 0)


def test_limits_and_template_parts(
    client: TestClient, service: CurationService, add: AddDocument
) -> None:
    registry.current().provide(Llm, NoEmbeddings())
    for number in range(5):
        add(f"{number}.pdf", words(9, 300), words(20 + number, 15))
    service.runs.wait(ok(client.post(f"{URL}/runs", json=HERE), 202)["id"])
    overview = ok(client.get(URL, params=HERE))
    assert [(e["limit"], e["copies"]) for e in overview["near_effects"]][-1] == (1.0, 0)
    limits = {**overview["limits"], "near": 1.0}
    assert ok(client.put(f"{URL}/limits", json={**HERE, "limits": limits})) == limits
    assert ok(client.get(URL, params=HERE))["groups"] == 0
    wrong = client.put(f"{URL}/limits", json={**HERE, "limits": {**limits, "near": 0.1}})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "curation.limit_not_valid")

    (part,) = ok(client.get(f"{URL}/template-parts", params=HERE))
    assert (part["documents"], part["ignored"]) == (5, False)
    body = {**HERE, "ignored_ids": [part["id"]], "add_text": "One line\nAnother line"}
    parts = ok(client.put(f"{URL}/template-parts", json=body))
    assert sorted(row["documents"] for row in parts if row["ignored"]) == [0, 0, 5]
    overview = ok(client.get(URL, params=HERE))
    assert overview["report"]["outdated"] and overview["ignored_template_parts"] == 3
