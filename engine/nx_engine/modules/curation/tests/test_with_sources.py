"""From uploaded files to chunks, with the real `sources` instead of its stand-in. All texts are made up."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.core import jobs, registry

PROJECT = "01900000-0000-7000-8000-0000000000c1"
HERE = {"project_id": PROJECT}
CURATION = "/api/v1/curation"
SOURCES = "/api/v1/sources"

# Plain text only: other files need the document reader, which is an add-on pack.
RULE = """Travel rule

This rule holds for every trip of the company, inside the country and abroad.

Book the train at least seven days before the trip. A seat in the first class needs a yes
from the head of the team, given in writing before the ticket is bought.

A hotel may cost up to one hundred euros a night. For a higher price, write down why no
other hotel was free, and add the offers that you compared.
"""
LETTER = (
    "Dear Ms. Mara Beispiel, thank you for your letter about the broken pump. You can reach us "
    "at service@example.com or on +49 30 5550 1234. We will send a new pump next week."
)
SECRET = "The old script used the key AKIAIOSFODNN7EXAMPLE to copy the files to the archive."  # not a secret: the example of the AWS documentation


@pytest.fixture
def api(client: TestClient) -> TestClient:
    if registry.current().source("sources") != "real":
        pytest.skip("not run: `sources` is switched off")
    return client


def ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def upload(api: TestClient, files: dict[str, str]) -> None:
    batch = ok(api.post(f"{SOURCES}/uploads", json=HERE), 201)
    place = f"{SOURCES}/uploads/{batch['source_id']}/{batch['batch_id']}"
    for path, text in files.items():
        ok(api.put(f"{place}/file", params={"path": path}, content=text.encode()), 204)
    assert jobs.wait(ok(api.post(f"{place}/finish"), 202)["job_id"]).state == "succeeded"
    for job in ok(api.get("/api/v1/core/jobs", params={"state": "active"}))["items"]:
        jobs.wait(job["id"])


def run(api: TestClient, path: str) -> dict[str, int]:
    job = jobs.wait(ok(api.post(f"{CURATION}{path}", json=HERE), 202)["id"])
    assert job.state == "succeeded", job.reason
    return dict(job.result)


def chunks(api: TestClient) -> list[dict[str, Any]]:
    return list(ok(api.get(f"{CURATION}/chunks/items", params=HERE))["items"])


def test_from_files_to_chunks(api: TestClient) -> None:
    upload(
        api,
        {
            "Travel/rule.txt": RULE,
            "Travel/Old/rule (1).txt": RULE,
            "Letters/pump.txt": LETTER,
            "Letters/script.txt": SECRET,
        },
    )
    assert run(api, "/privacy/checks") == {"nothing_found": 2, "redacted": 2}

    names = [{"name": name, "description": ""} for name in ("Travel", "Letters")]
    listed = ok(api.post(f"{CURATION}/categories", json={**HERE, "categories": names}), 201)
    rules = [{"folder": row["name"], "category_id": row["id"]} for row in listed]
    ok(api.put(f"{CURATION}/categories/folder-rules", json={**HERE, "rules": rules}))
    run(api, "/classification/runs")
    run(api, "/duplicates/runs")
    found = ok(api.get(f"{CURATION}/duplicates", params=HERE))
    assert found["suggested"] == 1, found
    ok(api.post(f"{CURATION}/duplicates/removals", json={**HERE, "state": found["state"]}), 201)
    assert run(api, "/chunks/runs/repeat") == {"cut": 3, "copy": 1, "chunks": 3}

    texts = {row["document_name"]: row for row in chunks(api)}
    assert set(texts) == {"rule.txt", "pump.txt", "script.txt"}
    text = texts["pump.txt"]["text"]
    assert "pump" in text and "Beispiel" not in text and "example.com" not in text
    assert "AKIA" not in texts["script.txt"]["text"]

    # A new version of a file makes its chunks out of date, and only its chunks.
    upload(api, {"Travel/rule.txt": RULE + "\nThe rule for hotels holds from next year on.\n"})
    overview = ok(api.get(f"{CURATION}/chunks", params=HERE))
    assert (overview["chunks"], overview["to_cut"]) == (2, 1)
    assert [row["reason"] for row in overview["out_of_date"]] == ["document_changed"]
    assert run(api, "/chunks/runs/repeat")["cut"] == 1
    assert "next year" in " ".join(row["text"] for row in chunks(api))

    # The originals go, and the same chunks stay in use, also after every step ran again.
    before = [row["id"] for row in chunks(api)]
    letter = next(row for row in chunks(api) if row["document_name"] == "pump.txt")["document_id"]
    assert run(api, "/privacy/originals/deletions") == {"deleted": 3, "changed": 0}
    gone = api.get(f"{SOURCES}/documents/{letter}/text")
    assert (gone.status_code, "Beispiel" in gone.text) == (409, False), gone.text
    for path in ("/privacy/checks", "/classification/runs", "/duplicates/runs"):
        run(api, path)
    assert run(api, "/chunks/runs/repeat") == {"kept": 3, "copy": 1, "chunks": 3}
    assert [row["id"] for row in chunks(api)] == before
