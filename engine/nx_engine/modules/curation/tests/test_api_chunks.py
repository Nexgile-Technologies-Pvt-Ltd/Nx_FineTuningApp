"""The routes for chunks, as a screen uses them."""

from __future__ import annotations

from fastapi.testclient import TestClient

from nx_engine.contracts.curation import DatasetUse
from nx_engine.contracts.sources import DocumentState
from nx_engine.core import jobs
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .test_api_privacy import ok
from .test_chunks import heading, sort_all
from .test_duplicates import words

URL = "/api/v1/curation/chunks"
HERE = {"project_id": PROJECT}


def test_from_the_preview_to_a_chunk(
    client: TestClient, service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    guide = add("Guide.pdf", heading("Limits"), words(1, 150), "Ask Ms Anna Beispiel. ")
    plain = add("Plain.txt", words(2, 60))
    add("Waits.pdf", words(3, 60))
    category = sort_all(service, [guide.id, plain.id])

    start = ok(client.get(URL, params=HERE))
    assert (start["current"], start["to_cut"], start["chunks"]) == (None, 2, 0)
    assert start["left_out"] == [
        {"reason": "not_sorted", "title": "Without a category", "count": 1}
    ]
    settings = {**start["settings"], "size": 100, "overlap": 20, "smallest": None}

    preview = ok(client.post(f"{URL}/preview", json={**HERE, "settings": settings}))
    assert (preview["usable"], preview["shown_document_id"]) == (2, guide.id)
    assert [row["fell_back_to_window"] for row in preview["documents"]] == [False, True]
    assert preview["chunks"][1]["repeated_chars"] > 0
    assert ok(client.get(URL, params=HERE)) == start

    body = {**HERE, "settings": {**settings, "overlap": 100}}
    for route in ("preview", "runs"):
        refused = client.post(f"{URL}/{route}", json=body)
        assert (refused.status_code, refused.json()["code"]) == (
            422,
            "curation.chunk_settings_not_valid",
        )

    run = ok(client.post(f"{URL}/runs", json={**HERE, "settings": settings}), 202)
    assert jobs.wait(run["id"]).state == "succeeded"
    overview = ok(client.get(URL, params=HERE))
    assert (overview["documents"], overview["to_cut"], overview["no_headings"]) == (2, 0, 1)
    assert overview["settings"]["size"] == overview["current"]["settings"]["size"] == 100
    sizes = overview["current"]["sizes"]
    assert sizes["chunks"] == overview["chunks"] == preview["sizes"]["chunks"]

    first = ok(client.get(f"{URL}/items", params={**HERE, "limit": 1}))
    rest = ok(client.get(f"{URL}/items", params={**HERE, "cursor": first["next_cursor"]}))
    assert len(first["items"]) + len(rest["items"]) == overview["chunks"]
    bad = client.get(f"{URL}/items", params={**HERE, "cursor": "nonsense"})
    assert (bad.status_code, bad.json()["code"]) == (422, "curation.invalid_filter")
    flagged = ok(client.get(f"{URL}/items", params={**HERE, "flag": "no_headings"}))
    assert {row["document_id"] for row in flagged["items"]} == {plain.id}
    bar = next(bar for bar in reversed(sizes["bars"]) if bar["chunks"])
    between = {"first_size": bar["first"], "last_size": bar["last"]}
    of_size = ok(client.get(f"{URL}/items", params={**HERE, **between}))
    assert len(of_size["items"]) == bar["chunks"]
    of_category = ok(client.get(f"{URL}/items", params={**HERE, "category_id": category}))
    assert of_category["items"]

    chunk = next(row for row in rest["items"] if row["document_id"] == guide.id)
    details = ok(client.get(f"{URL}/items/{chunk['id']}"))
    assert details["chunk"] == chunk
    assert details["before"] and details["document_path"] == "Guide.pdf"
    assert "Beispiel" not in str(details)
    service.screening.decide(guide.id, release=False, seen=[])
    details = ok(client.get(f"{URL}/items/{chunk['id']}"))
    assert (details["held"], details["before"]) == (True, "")
    assert [row["reason"] for row in details["out_of_date"]] == ["document_withdrawn"]
    missing = client.get(f"{URL}/items/01900000-0000-7000-8000-00000000ffff")
    assert (missing.status_code, missing.json()["code"]) == (404, "curation.chunk_not_found")

    service.record_use(DatasetUse("version-1", "SAMPLE v1", (chunk["id"],)))
    (dataset,) = ok(client.get(f"{URL}/datasets", params=HERE))
    assert dataset["out_of_date"][0]["count"] == dataset["chunks"] == 1

    # A document goes away, and "bring up to date" keeps the settings.
    sources.set_state(plain.id, DocumentState.DELETED)
    run = ok(client.post(f"{URL}/runs/repeat", json=HERE), 202)
    jobs.wait(run["id"])
    overview = ok(client.get(URL, params=HERE))
    assert (overview["chunks"], overview["current"]["number"], overview["older"]) == (0, 1, [])
