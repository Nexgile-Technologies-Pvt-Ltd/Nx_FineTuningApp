"""The routes for personal data and secrets, as a screen uses them."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from nx_engine.core import jobs
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument

URL = "/api/v1/curation"
LETTER = "Dear Ms Mara Beispiel 😀, please write to mara.beispiel@example.com about it."


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def check_all(client: TestClient, service: CurationService) -> None:
    run = ok(client.post(f"{URL}/privacy/checks", json={"project_id": PROJECT}), 202)
    jobs.wait(run["id"])
    assert ok(client.get(f"{URL}/runs/{run['id']}"))["state"] == "succeeded"


def test_from_rules_to_release(
    client: TestClient, service: CurationService, add: AddDocument
) -> None:
    document = add("Letter.pdf", LETTER)
    rules = ok(client.get(f"{URL}/privacy/rules", params={"project_id": PROJECT}))
    assert rules["number"] == 0
    assert {"type": "email", "title": "Email addresses"}.items() <= rules["types"][1].items()
    assert any(not place["covered"] for place in rules["coverage"])

    change = {**rules["rules"], "actions": {"email": "hold", "person": "stand_in"}}
    body = {"project_id": PROJECT, "based_on": 0, "rules": change}
    assert ok(client.put(f"{URL}/privacy/rules", json=body))["number"] == 1
    refused = client.put(f"{URL}/privacy/rules", json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "curation.rules_changed")

    check_all(client, service)
    summary = ok(client.get(f"{URL}/privacy/summary", params={"project_id": PROJECT}))
    assert (summary["checked"], summary["held"]) == (1, 1)
    assert summary["run"]["result"] == {"held": 1}

    query = {"project_id": PROJECT, "status": "held"}
    [held] = ok(client.get(f"{URL}/privacy/documents", params=query))["items"]
    assert held["hold_reason_titles"] == ["Email addresses"]
    shown = ok(client.get(f"{URL}/privacy/documents/{document.id}"))
    assert "".join(part["text"] for part in shown["segments"]) == LETTER
    found = {part["type"]: part["replacement"] for part in shown["segments"] if part["type"]}
    assert found == {"person": "[PERSON …]", "email": "[EMAIL]"}

    release = f"{URL}/privacy/documents/{document.id}/release"
    assert client.post(release, json={"hold_reasons": []}).status_code == 409
    released = ok(client.post(release, json={"hold_reasons": held["hold_reasons"]}))
    assert released["status"] == "released"
    kept = ok(client.post(f"{URL}/privacy/documents/{document.id}/hold"))
    assert kept["kept_out_by_a_person"]


def test_a_long_document_comes_in_parts(
    client: TestClient, service: CurationService, add: AddDocument
) -> None:
    text = f"{LETTER} " * 900
    document = add("Long.pdf", text)
    check_all(client, service)
    parts, start = [], 0
    while start is not None:
        part = ok(client.get(f"{URL}/privacy/documents/{document.id}", params={"start": start}))
        parts += [segment["text"] for segment in part["segments"]]
        start = part["next_start"]
    assert "".join(parts) == text
    assert parts.count("mara.beispiel@example.com") == 900


def test_list_by_type(client: TestClient, service: CurationService, add: AddDocument) -> None:
    add("A.pdf", LETTER)
    add("B.pdf", "Call +49 30 901820 about the damage.")
    check_all(client, service)
    query = {"project_id": PROJECT, "type": "phone"}
    [only] = ok(client.get(f"{URL}/privacy/documents", params=query))["items"]
    assert only["name"] == "B.pdf"


def test_try_a_pattern(client: TestClient) -> None:
    body = {
        "pattern": {"name": "customer", "pattern": "KD-[0-9]{4}"},
        "sample": "Customer KD-1234 asked for KD-9.",
    }
    result = ok(client.post(f"{URL}/privacy/rules/try", json=body))
    assert result["count"] == 1
    assert [part["text"] for part in result["segments"] if part["type"]] == ["KD-1234"]
    body["pattern"] = {"name": "customer", "pattern": "KD-["}
    refused = client.post(f"{URL}/privacy/rules/try", json=body)
    assert (refused.status_code, refused.json()["code"]) == (422, "curation.rule_not_valid")
    assert refused.json()["next_step"]


def test_sample_check(client: TestClient, add: AddDocument) -> None:
    query = {"project_id": PROJECT}
    assert ok(client.get(f"{URL}/privacy/measurements/latest", params=query)) is None
    add("A.pdf", LETTER)
    [sample] = ok(client.post(f"{URL}/privacy/samples", json={**query, "count": 5}), 201)
    shown = ok(client.get(f"{URL}/privacy/samples/{sample['id']}"))
    assert set(shown) == {"sample", "text", "marks"}  # not what the rules found
    text = shown["text"]
    start = text.index("mara.beispiel@")
    marks = [{"start": start, "end": start + len("mara.beispiel@example.com"), "type": "email"}]
    url = f"{URL}/privacy/samples/{sample['id']}/marks"
    assert ok(client.put(url, json={"marks": marks, "finished": True}))["mark_count"] == 1
    assert ok(client.get(f"{URL}/privacy/samples/{sample['id']}"))["marks"] == marks

    result = ok(client.post(f"{URL}/privacy/measurements", json=query), 201)
    rows = {row["type"]: row for row in result["results"] if row["language"] is None}
    assert rows["email"]["recall"] == 1.0
    assert rows["email"]["recall_low"] < 0.5  # one value proves little
    assert rows["phone"]["recall"] is None
    assert rows["person"]["false_hits"] == 1  # found, and not marked
    [comparison] = result["comparisons"]
    [false_hit] = comparison["false_hits"]
    assert text[false_hit["start"] : false_hit["end"]].endswith("Mara Beispiel")
    assert ok(client.get(f"{URL}/privacy/measurements/latest", params=query)) == result
    assert client.delete(f"{URL}/privacy/samples/{sample['id']}").status_code == 204
