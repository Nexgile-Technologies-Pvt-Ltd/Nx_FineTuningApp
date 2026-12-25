"""The routes of the concept map, as the screen uses them."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import registry
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.modules.curation.concepts.files import LARGEST
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT
from .test_api_chunks import HERE
from .test_api_privacy import ok
from .test_classification import catalogue, llm
from .test_concept_map import confirm_all, documents, draft, look, reader

__all__ = ["catalogue", "documents", "llm", "reader"]

URL = "/api/v1/curation/map"

OWL = """<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
  xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#" xmlns:owl="http://www.w3.org/2002/07/owl#">
  <owl:Ontology rdf:about="https://terms.example.com/map">
    <owl:imports rdf:resource="https://terms.example.com/another-map.owl"/>
  </owl:Ontology>
  <owl:Class rdf:about="https://terms.example.com/claim"><rdfs:label>claim</rdfs:label></owl:Class>
  <owl:Class rdf:about="https://terms.example.com/dental">
    <rdfs:label>dental claim</rdfs:label>
    <rdfs:subClassOf rdf:resource="https://terms.example.com/claim"/>
  </owl:Class>
</rdf:RDF>"""


def file(name: str, text: str, **more: Any) -> dict[str, Any]:
    return {**HERE, "name": name, "data": base64.b64encode(text.encode()).decode(), **more}


def listed(client: TestClient, **filter: Any) -> list[dict[str, Any]]:
    return ok(client.get(f"{URL}/entries", params={**HERE, **filter}))["items"]  # type: ignore[no-any-return]


def test_the_overview_says_what_a_draft_would_do(
    client: TestClient, service: CurationService, documents: dict[str, str]
) -> None:
    found = ok(client.get(URL, params=HERE))
    assert found["settings"] == {"model_id": OPEN_TEACHER_ID, "passages": 200}
    assert found["plan"] == {"chunks": 4, "passages": 4, "documents": 3, "questions": 8}
    assert (found["counts"], found["draft_run"], found["not_looked"]) == ([], None, 0)
    settings = {"model_id": OPEN_TEACHER_ID, "passages": 2}
    assert client.put(f"{URL}/settings", json={**HERE, "settings": settings}).status_code == 204
    assert ok(client.get(URL, params=HERE))["plan"]["questions"] == 4

    refused = client.post(
        f"{URL}/drafts", json={**HERE, "settings": {**settings, "model_id": None}}
    )
    assert (refused.status_code, refused.json()["code"]) == (422, "curation.no_map_model")
    run = client.post(f"{URL}/drafts", json={**HERE, "settings": settings})
    assert run.status_code == 202
    assert (run.json()["kind"], run.json()["project_id"]) == ("map_draft", PROJECT)
    busy = client.post(f"{URL}/drafts", json={**HERE, "settings": settings})
    assert (busy.status_code, busy.json()["code"]) == (409, "curation.run_busy")
    # A file would change what the draft works with.
    busy = client.post(f"{URL}/imports", json=file("a.csv", "id,term\n1,claim"))
    assert (busy.status_code, busy.json()["code"]) == (409, "curation.run_busy")


def test_a_draft_without_chunks_is_refused(client: TestClient, service: CurationService) -> None:
    settings = {"model_id": None, "passages": 200}
    service.map_runs.plan(PROJECT)
    refused = client.post(f"{URL}/drafts", json={**HERE, "settings": settings})
    assert refused.status_code == 422 and refused.json()["next_step"]


def test_entries_are_reviewed_with_their_passages(
    client: TestClient, service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    [term] = listed(client, text="dental", kind="term")
    assert (term["text"], term["state"], term["origin"], term["chunks"]) == (
        "dental claim",
        "draft",
        "model",
        1,
    )
    here = ok(client.get(f"{URL}/entries/{term['id']}", params=HERE))
    [passage] = here["passages"]
    assert passage["document_name"] == "Claims.pdf" and not passage["gone"]
    assert passage["quote"] == "A dental claim is a claim for the work of a dentist."
    chunk = ok(client.get(f"/api/v1/curation/chunks/items/{passage['chunk_id']}"))
    assert passage["quote"] in chunk["chunk"]["text"]
    [link] = here["links"]
    assert (link["term"]["text"], link["link_kind"], link["target"]["text"]) == (
        "dental claim",
        "is_a",
        "claim",
    )
    body = {**HERE, "entry_ids": [term["id"], link["id"]], "state": "confirmed"}
    assert ok(client.post(f"{URL}/decisions", json=body)) == {"changed": 2, "in_loop": 0}
    counts = ok(client.get(URL, params=HERE))["counts"]
    assert {"kind": "link", "state": "confirmed", "count": 1} in counts
    everything: dict[str, Any] = {**HERE, "filter": {"states": ["draft"]}, "state": "rejected"}
    assert ok(client.post(f"{URL}/decisions/all", json=everything))["changed"] == 8
    assert listed(client, state="draft") == []
    assert len(listed(client, state=["confirmed", "rejected"])) == 10
    missing = client.get(f"{URL}/entries/none", params=HERE)
    assert missing.status_code in (404, 422)


def test_a_person_builds_a_map_by_hand(client: TestClient, service: CurationService) -> None:
    def add(path: str, **body: Any) -> str:
        done = client.post(f"{URL}/{path}", json={**HERE, **body})
        assert done.status_code == 201, done.text
        return str(done.json()["id"])

    claim, desk = add("terms", text="claim", definition="A request"), add("terms", text="desk")
    name = add(f"terms/{desk}/names", text="front desk")
    link = add("links", source_id=claim, kind="part_of", target_id=desk)
    circle = {**HERE, "source_id": desk, "kind": "part_of", "target_id": claim}
    refused = client.post(f"{URL}/links", json=circle)
    assert (refused.status_code, refused.json()["code"]) == (409, "curation.map_loop")
    change = client.put(f"{URL}/entries/{link}", json={**HERE, "turn": True})
    assert change.status_code == 204
    details = ok(client.get(f"{URL}/entries/{desk}", params=HERE))
    assert [it["id"] for it in details["names"]] == [name]
    assert details["links"][0]["term"]["text"] == "desk"
    assert ok(client.get(f"{URL}/loops", params=HERE)) == []
    done = client.post(f"{URL}/terms/{claim}/merge", json={**HERE, "into_id": desk})
    assert done.status_code == 204
    assert [it["text"] for it in listed(client, kind="synonym")] in (
        ["claim", "front desk"],
        ["front desk", "claim"],
    )


def test_a_file_is_shown_before_it_is_taken(
    client: TestClient, service: CurationService, documents: dict[str, str]
) -> None:
    found = ok(client.post(f"{URL}/imports/preview", json=file("map.owl", OWL)))
    assert (found["terms"], found["links"], found["already_there"]) == (2, 1, 0)
    # Another file is named there. The app says so, and does not open it.
    assert found["refers_to"] == ["https://terms.example.com/another-map.owl"]
    assert found["table"] is None
    assert found["examples"][0]["identifier"].startswith("https://terms.example.com/")
    assert listed(client) == []

    table = "Nr;Begriff;Anmerkung\n1;claim;x\n2;rider;y"
    found = ok(client.post(f"{URL}/imports/preview", json=file("g.csv", table)))
    assert found["table"]["headers"] == ["Nr", "Begriff", "Anmerkung"]
    assert (found["table"]["columns"]["term"], found["terms"]) == (1, 2)
    assert found["left_out"] == [{"what": "Column “Anmerkung”", "count": 2}]
    columns = {**found["table"]["columns"], "definition": 2}
    found = ok(client.post(f"{URL}/imports/preview", json=file("g.csv", table, columns=columns)))
    assert found["left_out"] == [] and found["examples"][0]["definition"] == "x"

    done = client.post(f"{URL}/imports", json=file("map.owl", OWL))
    assert done.status_code == 202
    assert (done.json()["new"], done.json()["run"]["kind"]) == (3, "map_look")
    assert {it["state"] for it in listed(client)} == {"draft"}
    assert ok(client.get(URL, params=HERE))["not_looked"] == 3


@pytest.mark.parametrize(
    ("name", "text", "code"),
    [
        ("empty.csv", " ", "curation.map_file_not_usable"),
        ("broken.owl", "<rdf:RDF", "curation.map_file_not_usable"),
        ("no-terms.csv", "a,b\n1,2", "curation.map_file_not_usable"),
    ],
)
def test_a_file_that_cannot_be_read_says_what_to_do(
    client: TestClient, service: CurationService, name: str, text: str, code: str
) -> None:
    refused = client.post(f"{URL}/imports", json=file(name, text))
    assert (refused.status_code, refused.json()["code"]) == (422, code)
    assert refused.json()["next_step"]


def test_data_that_is_no_base64_or_too_large_is_refused(
    client: TestClient, service: CurationService
) -> None:
    body = {**HERE, "name": "a.csv", "data": "***"}
    assert client.post(f"{URL}/imports/preview", json=body).status_code == 422
    body["data"] = "A" * (LARGEST * 4 // 3 + 8)
    assert client.post(f"{URL}/imports/preview", json=body).status_code in (413, 422)


@pytest.mark.parametrize(
    ("to", "begins", "ending"),
    [
        ("csv", b"\xef\xbb\xbf", ".csv"),
        ("skos_turtle", b"@prefix", ".ttl"),
        ("skos_xml", b"<?xml", ".rdf"),
        ("owl_xml", b"<?xml", ".owl"),
    ],
)
def test_the_map_is_exported(
    client: TestClient,
    service: CurationService,
    documents: dict[str, str],
    to: str,
    begins: bytes,
    ending: str,
) -> None:
    draft(service)
    confirm_all(service)
    look(service)
    answer = client.get(f"{URL}/export", params={**HERE, "format": to})
    assert answer.status_code == 200 and answer.content.startswith(begins)
    assert answer.headers["content-disposition"].endswith(f'{ending}"')
    assert b"dental claim" in answer.content
    [entry] = (
        registry.get(Security)
        .audit.search(AuditFilter(action="curation.map_exported"), limit=5)
        .entries
    )
    assert entry.details["format"] == to
