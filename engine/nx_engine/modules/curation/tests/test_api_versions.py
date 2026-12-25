"""The routes for old versions, as a screen uses them."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.curation import DatasetUse
from nx_engine.contracts.sources import DocumentState
from nx_engine.core import jobs
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .test_api_privacy import ok
from .test_chunks import chunks_of, cut_all, sort_all
from .test_duplicates import words

URL = "/api/v1/curation/versions"
HERE = {"project_id": PROJECT}
OWNER = {"owner_name": "SAMPLE Olga Owner"}


@pytest.fixture(autouse=True)
def the_day(service: CurationService) -> None:
    service.old_versions.today = lambda: date(2026, 12, 25)


def test_from_the_look_to_the_way_back(
    client: TestClient, service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    old = add("Rules Germany v1.pdf", "Effective from 1 January 2024.", words(1, 40)).id
    new = add("Rules Germany v2.pdf", "Effective from 03/06/2025.", words(2, 40)).id
    sort_all(service, [old, new])
    cut_all(service)
    used = [chunk.id for chunk in chunks_of(service, old)]
    service.record_use(DatasetUse("01900000-0000-7000-8000-0000000000d1", "Rules v1", tuple(used)))

    start = ok(client.get(URL, params=HERE))
    assert (start["report"], start["run"], start["not_read"]) == (None, None, 2)
    run = ok(client.post(f"{URL}/runs", json=HERE), 202)
    jobs.wait(run["id"])
    overview = ok(client.get(URL, params=HERE))
    assert (overview["report"]["documents"], overview["not_read"]) == (2, 0)
    assert (overview["to_confirm"], overview["to_answer"]) == (0, 1)

    # The app asks, and the person answers.
    (family,) = ok(client.get(f"{URL}/families", params=HERE))["items"]
    first, second = family["documents"]
    assert (first["state"], second["state"]) == ("in_force", "ask")
    assert second["questions"][0]["question"] == "date_unclear"
    assert second["facts"]["date_quotes"] == ["Effective from 03/06/2025"]
    assert second["facts"]["areas"] == ["Germany"]
    facts = {**HERE, "effective_from": "2025-06-03"}
    assert client.put(f"{URL}/documents/{new}/facts", json=facts).status_code == 204

    (family,) = ok(client.get(f"{URL}/families", params=HERE))["items"]
    first, second = family["documents"]
    assert (family["to_confirm"], family["title"]) == (1, "Rules Germany v2.pdf")
    assert (first["state"], first["successor_name"]) == ("replaced", "Rules Germany v2.pdf")
    assert second["facts"]["date_said_by"] == "person"
    assert first["datasets"][0]["chunks"] == len(used)

    # The owner confirms what was shown, and nothing else.
    body = {**HERE, **OWNER, "successor_id": new, "retired_from": "2025-06-04"}
    refused = client.post(f"{URL}/documents/{old}/retire", json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "curation.versions_shown_are_old")
    body["retired_from"] = "2025-06-03"
    assert client.post(f"{URL}/documents/{old}/retire", json=body).status_code == 204
    overview = ok(client.get(URL, params=HERE))
    assert (overview["to_confirm"], overview["retired"]) == (0, 1)
    assert overview["datasets"] == [
        {
            "dataset_version_id": "01900000-0000-7000-8000-0000000000d1",
            "name": "Rules v1",
            "documents": ["Rules Germany v1.pdf"],
            "chunks": len(used),
        }
    ]
    assert ok(client.get(f"{URL}/families", params=HERE))["items"] == []
    (family,) = ok(client.get(f"{URL}/families", params={**HERE, "show": "retired"}))["items"]
    first = family["documents"][0]
    (decision,) = first["history"]
    assert (decision["owner_name"], decision["kind"]) == (OWNER["owner_name"], "retired")
    assert decision["successor_facts"]["effective_from"] == "2025-06-03"
    assert (first["successor_is_gone"], first["changed_since"]) == (False, False)
    chunks = ok(client.get("/api/v1/curation/chunks", params=HERE))
    assert "Replaced by a newer version" in str(chunks)

    # The new one disappears, and the old one comes back.
    sources.set_state(new, DocumentState.DELETED)
    (family,) = ok(client.get(f"{URL}/families", params={**HERE, "show": "all"}))["items"]
    (first,) = family["documents"]
    assert first["successor_is_gone"]
    assert first["successor_name"] == "Rules Germany v2.pdf"
    body = {**HERE, **OWNER, "reason": "Old cases"}
    assert client.post(f"{URL}/documents/{old}/bring-back", json=body).status_code == 204
    assert ok(client.get(URL, params=HERE))["retired"] == 0


def test_keep_link_and_pages(
    client: TestClient, service: CurationService, add: AddDocument
) -> None:
    for name in ("Alpha rules", "Beta rules", "Gamma rules"):
        add(f"{name} v1.pdf", "Effective from 1 January 2024.", words(1, 20))
        add(f"{name} v2.pdf", "Effective from 1 January 2025.", words(2, 20))
    one, two = add("Trips.pdf", words(3, 20)).id, add("Travel.pdf", words(4, 20)).id
    jobs.wait(ok(client.post(f"{URL}/runs", json=HERE), 202)["id"])
    assert (
        client.post(f"{URL}/links", json={**HERE, "one_id": one, "two_id": two}).status_code == 204
    )

    seen = []
    cursor = None
    while True:
        params = {**HERE, "limit": "1"} | ({"cursor": cursor} if cursor else {})
        page = ok(client.get(f"{URL}/families", params=params))
        (family,) = page["items"]
        seen.append(family["title"])
        if family["title"].startswith("Beta"):
            # A decision in the middle of the list does not lose the place.
            ids = [row["document_id"] for row in family["documents"]]
            kept = {**HERE, **OWNER, "document_ids": ids}
            assert client.post(f"{URL}/keep", json=kept).status_code == 204
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == ["Alpha rules v2.pdf", "Beta rules v2.pdf", "Gamma rules v2.pdf", "Travel.pdf"]
    overview = ok(client.get(URL, params=HERE))
    assert (overview["families"], overview["to_confirm"], overview["to_answer"]) == (4, 2, 2)
    refused = client.get(f"{URL}/families", params={**HERE, "cursor": "nonsense"})
    assert (refused.status_code, refused.json()["code"]) == (422, "core.bad_cursor")
