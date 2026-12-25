"""The routes for changing chunks by hand, as a screen uses them."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.sources import Line
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .test_api_chunks import HERE, URL
from .test_api_privacy import ok
from .test_chunks import chunks_of, cut_all, heading
from .test_edits import ONE, THREE, datasets, guide, pair

__all__ = ["datasets", "guide"]


def items(client: TestClient) -> list[dict[str, Any]]:
    return ok(client.get(f"{URL}/items", params=HERE))["items"]  # type: ignore[no-any-return]


def open_chunk(client: TestClient, chunk_id: str) -> dict[str, Any]:
    return ok(client.get(f"{URL}/items/{chunk_id}"))  # type: ignore[no-any-return]


def test_a_chunk_is_split_changed_joined_and_dropped(
    client: TestClient, service: CurationService, guide: str
) -> None:
    [limits, forms, contact] = items(client)
    details = open_chunk(client, limits["id"])
    assert (details["may_change"], details["by_hand"], details["now_instead"]) == (True, None, [])
    assert details["next_chunk"] == forms
    assert details["chunk"]["text"].endswith(details["own_text"])
    place = details["split_places"][-1]
    assert place["begins"] == "The team lead signs larger claims."

    body = {**HERE, "chunk_id": limits["id"], "at": place["at"]}
    [first, second] = ok(client.post(f"{URL}/edits/split", json=body))
    assert items(client) == [first, second, forms, contact]
    old = open_chunk(client, limits["id"])
    assert (old["may_change"], old["now_instead"]) == (False, [first, second])
    assert (old["split_places"], old["next_chunk"]) == ([], None)
    assert old["out_of_date"] == [
        {"reason": "edited_by_hand", "title": "Changed by hand", "count": 1}
    ]
    refused = client.post(f"{URL}/edits/split", json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "curation.chunk_not_in_use")

    body = {**HERE, "chunk_ids": [second["id"], forms["id"]]}
    [joined] = ok(client.post(f"{URL}/edits/join", json=body))
    assert (joined["first_page"], joined["last_page"]) == (1, 2)
    body = {**HERE, "chunk_id": joined["id"], "text": "The team lead signs. Always."}
    [typed] = ok(client.post(f"{URL}/edits/change", json=body))
    assert {row["flag"] for row in typed["flags"]} == {"edited_by_hand", "contains_added_text"}
    details = open_chunk(client, typed["id"])
    by_hand = details["by_hand"]
    assert (by_hand["kind"], by_hand["originals"]) == ("change", [limits, forms])
    assert "Always" in "".join(it["text"] for it in by_hand["segments"] if it["side"] == "two")
    assert "Send the form" in details["before"] + details["chunk"]["text"] + details["after"] + (
        "".join(it["text"] for it in by_hand["segments"] if it["side"] == "one")
    )

    body = {**HERE, "chunk_ids": [contact["id"]]}
    assert client.post(f"{URL}/edits/drop", json=body).status_code == 204
    assert items(client) == [first, typed]
    overview = ok(client.get(URL, params=HERE))
    assert (overview["changes_by_hand"], overview["changes_to_solve"]) == (4, 0)
    edits = ok(client.get(f"{URL}/edits", params=HERE))["items"]
    assert [row["kind"] for row in edits] == ["drop", "change", "join", "split"]
    assert (edits[0]["before"], edits[0]["after"]) == ([details_text(contact)], [])
    assert edits[1]["segments"] and edits[1]["now"] is None
    undone = client.post(f"{URL}/edits/{edits[2]['id']}/undo", json=HERE)
    assert (undone.status_code, undone.json()["code"]) == (409, "curation.later_change")
    for edit in edits:
        assert client.post(f"{URL}/edits/{edit['id']}/undo", json=HERE).status_code == 204
    assert items(client) == [limits, forms, contact]
    assert ok(client.get(f"{URL}/edits", params={**HERE, "state": "applied"}))["items"] == []


def details_text(chunk: dict[str, Any]) -> str:
    return str(chunk["text"][chunk["repeated_chars"] :])


def test_a_conflict_is_shown_against_the_new_text(
    client: TestClient, service: CurationService, add: AddDocument, guide: str
) -> None:
    [limits, forms, contact] = items(client)
    mine = details_text(limits).replace("at once", "within a week")
    ok(client.post(f"{URL}/edits/change", json={**HERE, "chunk_id": limits["id"], "text": mine}))
    client.post(f"{URL}/edits/join", json={**HERE, "chunk_ids": [forms["id"], contact["id"]]})
    changed = [heading("Limits"), Line(ONE.replace("500", "700")), heading("Contact"), Line(THREE)]
    add("Guide.pdf", *changed, document_id=guide)
    cut_all(service)
    assert ok(client.get(URL, params=HERE))["changes_to_solve"] == 2
    [join, change] = ok(client.get(f"{URL}/edits", params={**HERE, "state": "conflict"}))["items"]
    assert (join["fits_here"], change["fits_here"]) == (False, True)
    assert join["now"] is not None and join["against_now"] == []
    assert [(it["side"], it["text"]) for it in change["against_now"] if it["side"] != "both"] == [
        ("one", "700"),
        ("two", "500"),
        ("one", "at"),
        ("two", "within"),
        ("one", "once"),
        ("two", "a week"),
    ]
    body = {**HERE, "chunk_id": change["now"]["id"], "text": mine.replace("500", "700")}
    [solved] = ok(client.post(f"{URL}/edits/{change['id']}/use-here", json=body))
    assert details_text(solved).endswith(
        "700 euros are paid within a week. The team lead signs larger claims."
    )
    assert client.post(f"{URL}/edits/{join['id']}/undo", json=HERE).status_code == 204
    assert ok(client.get(URL, params=HERE))["changes_to_solve"] == 0


def test_pairs_to_look_at_again(
    client: TestClient, service: CurationService, datasets: FakeDatasets, guide: str
) -> None:
    [limits, forms, _] = chunks_of(service)
    draft = datasets.create_draft(project_id=PROJECT, name="SAMPLE Claims")
    datasets.add_rows(draft.id, [pair(limits, "What is the limit?", "500 euros.")])
    assert ok(client.get(f"{URL}/pairs", params=HERE)) == {"pairs": [], "more": False}
    [one] = open_chunk(client, limits.id)["pairs"]
    assert (one["question"], one["dataset_name"]) == ("What is the limit?", "SAMPLE Claims")
    client.post(f"{URL}/edits/drop", json={**HERE, "chunk_ids": [limits.id]})
    assert ok(client.get(f"{URL}/pairs", params=HERE))["pairs"] == [one]
    done = {**HERE, "row_id": one["row_id"], "chunk_id": limits.id}
    assert client.post(f"{URL}/pairs/still-right", json=done).status_code == 204
    assert ok(client.get(f"{URL}/pairs", params=HERE))["pairs"] == []
    assert open_chunk(client, forms.id)["pairs"] == []
