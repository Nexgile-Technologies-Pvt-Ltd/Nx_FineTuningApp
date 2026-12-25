"""The routes for categories and sorting, as a screen uses them."""

from __future__ import annotations

from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.llm import Llm
from nx_engine.core import registry
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .test_api_privacy import URL, ok
from .test_classification import COMPLAINT, LUNCH, TRAVEL, reply

HERE = {"project_id": PROJECT}


def test_from_an_empty_list_to_a_hit_rate(
    client: TestClient, service: CurationService, add: AddDocument
) -> None:
    catalogue = FakeCatalogue()
    registry.current().provide(Catalogue, catalogue)
    registry.current().provide(Llm, FakeLlm(catalogue=catalogue, answer=reply))
    travel = add("a.pdf", "Mr Paul Muster went on a trip. The hotel was paid.")
    lunch, complaint = add("b.pdf", LUNCH), add("c.pdf", COMPLAINT)

    start = ok(client.get(f"{URL}/categories", params=HERE))
    assert (start["categories"], start["run"]) == ([], None)
    assert start["settings"] == {"model_id": None, "limit": 0.7}
    text = "Travel: Trips for work\nComplaints\nContracts"
    added = ok(client.post(f"{URL}/categories/import", json={**HERE, "text": text}), 201)
    ids = {item["name"]: item["id"] for item in added}

    models = ok(client.get(f"{URL}/classification/models", params=HERE))
    assert {model["id"]: model["allowed"] for model in models}[OPEN_TEACHER_ID]
    settings = {"model_id": OPEN_TEACHER_ID, "limit": 0.7}
    ok(client.put(f"{URL}/classification/settings", json={**HERE, "settings": settings}))

    # A person sorts a sample first, and sees no answer of the app.
    labels = ok(client.post(f"{URL}/labels", json={**HERE, "count": 3}), 201)
    assert "first" not in labels[0]
    for label in labels:
        name = "Travel" if label["document_id"] == travel.id else "Complaints"
        body = {"category_id": ids[name]}
        assert ok(client.put(f"{URL}/labels/{label['id']}", json=body))["labelled_at"]

    run = ok(client.post(f"{URL}/classification/runs", json=HERE), 202)
    service.runs.wait(run["id"])
    assert ok(client.get(f"{URL}/runs/{run['id']}"))["state"] == "succeeded"

    report = ok(client.get(f"{URL}/labels/quality", params=HERE))
    assert (report["labelled"], report["all"]["right"], report["all"]["total"]) == (3, 2, 3)
    assert report["all"]["low"] < report["all"]["share"] < report["all"]["high"]
    rates = {row["name"]: row for row in report["categories"]}
    assert rates["Complaints"]["belongs_here"]["total"] == 2
    assert rates["Complaints"]["app_said_so"] == {
        **{"right": 1, "total": 1, "share": 1.0},
        **{key: rates["Complaints"]["app_said_so"][key] for key in ("low", "high")},
    }

    details = ok(client.get(f"{URL}/assignments/{travel.id}"))
    assert details["assignment"]["first"]["name"] == "Travel"
    assert "went on a trip" in details["evidence"] and "Muster" not in details["evidence"]
    preview = ok(client.get(f"{URL}/documents/{travel.id}/preview"))
    assert preview["is_whole"] and "Muster" not in preview["text"]

    # Taking the decision back brings the answer of the model back.
    ok(
        client.post(
            f"{URL}/assignments",
            json={**HERE, "document_ids": [lunch.id, complaint.id], "category_id": None},
        )
    )
    waiting = ok(client.get(f"{URL}/assignments", params={**HERE, "status": "review"}))["items"]
    assert [item["document_id"] for item in waiting] == [lunch.id]
    assert waiting[0]["review_reason_title"] == "No category fits"
    overview = ok(client.get(f"{URL}/categories", params=HERE))
    assert overview["review"][0] | {"documents": 1} == overview["review"][0]
    assert overview["decided_by"] == {"hand": 1, "model": 1}
    assert overview["run"]["state"] == "succeeded"


def test_the_list_can_be_changed(
    client: TestClient, service: CurationService, add: AddDocument
) -> None:
    document = add("a.pdf", TRAVEL)
    new = [{"name": "Travel"}, {"name": "Complaints"}, {"name": "Contracts"}]
    added = ok(client.post(f"{URL}/categories", json={**HERE, "categories": new}), 201)
    travel, complaints, contracts = (item["id"] for item in added)
    everything = {**HERE, "document_ids": [document.id], "category_id": travel}
    assert ok(client.post(f"{URL}/assignments", json=everything)) == {"documents": 1}

    body = {"name": "Trips", "description": "For work"}
    changed = ok(client.patch(f"{URL}/categories/{travel}", json=body))
    assert (changed["name"], changed["documents"]) == ("Trips", 1)
    taken = client.patch(f"{URL}/categories/{travel}", json={"name": "contracts"})
    assert (taken.status_code, taken.json()["code"]) == (409, "curation.category_conflict")

    rules = [{"folder": "Finance", "category_id": travel}]
    assert ok(client.put(f"{URL}/categories/folder-rules", json={**HERE, "rules": rules})) == rules
    merged = ok(client.post(f"{URL}/categories/{contracts}/merge", json={"from_ids": [travel]}))
    assert merged["documents"] == 1
    overview = ok(client.get(f"{URL}/categories", params=HERE))
    assert overview["folder_rules"] == [{"folder": "Finance", "category_id": contracts}]

    into = {"into": [{"name": "Leases"}, {"name": "Orders"}]}
    assert len(ok(client.post(f"{URL}/categories/{contracts}/split", json=into), 201)) == 2
    assert client.delete(f"{URL}/categories/{complaints}").status_code == 204
    gone = client.delete(f"{URL}/categories/{complaints}")
    assert (gone.status_code, gone.json()["code"]) == (404, "curation.category_not_found")
    overview = ok(client.get(f"{URL}/categories", params=HERE))
    assert [item["name"] for item in overview["categories"]] == ["Leases", "Orders"]
    assert overview["review"] == [
        {"reason": "category_split", "title": "Its category was split", "documents": 1}
    ]


def test_suggestions(client: TestClient, service: CurationService, add: AddDocument) -> None:
    add("a.pdf", TRAVEL)
    assert ok(client.get(f"{URL}/categories/suggestions", params=HERE)) == {
        "from_folders": [],
        "from_model": [],
    }
    run = ok(client.post(f"{URL}/categories/suggestions", json=HERE), 202)
    service.runs.wait(run["id"])
    failed = ok(client.get(f"{URL}/runs/{run['id']}"))
    assert failed["state"] == "failed" and "No model is chosen" in failed["error"]
