"""The routes, through HTTP, on a real workspace."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from nx_engine.core import artifacts, db, jobs
from nx_engine.core.models import FileRow
from nx_engine.modules.sources.tests import samples

BASE = "/api/v1/sources"
PROJECT = "01900000-0000-7000-8000-0000000000aa"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    place = tmp_path / "Shared földer"
    place.mkdir()
    (place / "report.pdf").write_bytes(samples.pdf(["One.", "Two."]))
    (place / "note.txt").write_text("Made-up note.")
    (place / "empty.txt").touch()
    return place


def wait_for(client: TestClient, source_id: str, state: str, count: int) -> dict[str, Any]:
    for _ in range(200):
        source = client.get(f"{BASE}/connections/{source_id}").json()
        if source["documents_by_state"].get(state) == count and source["last_sync"]["finished_at"]:
            return dict(source)
        time.sleep(0.02)
    raise AssertionError(source)


def connect(client: TestClient, folder: Path) -> str:
    body = {
        "project_id": PROJECT,
        "name": "Shared",
        "kind": "local_folder",
        "settings": {"folder": str(folder)},
    }
    answer = client.post(f"{BASE}/connections", json=body)
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def test_connect_sync_and_look(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    assert client.post(f"{BASE}/connections/{source_id}/check").json() == {"works": True}
    assert client.post(f"{BASE}/connections/{source_id}/syncs").status_code == 202
    source = wait_for(client, source_id, "ready", 1)
    assert source["last_sync"]["counts"]["added"] == 2

    sync_id = source["last_sync"]["id"]
    entries = client.get(f"{BASE}/syncs/{sync_id}/entries", params={"kind": "skipped"}).json()
    assert [(e["path"], e["code"]) for e in entries["items"]] == [("empty.txt", "empty")]

    listed = client.get(f"{BASE}/documents", params={"project_id": PROJECT}).json()["items"]
    by_name = {doc["name"]: doc for doc in listed}
    assert set(by_name) == {"report.pdf", "note.txt", "empty.txt"}
    note = client.get(f"{BASE}/documents/{by_name['note.txt']['id']}/text").json()
    assert note["text"] == "Made-up note."
    picture = client.get(
        f"{BASE}/documents/{by_name['report.pdf']['id']}/pages/2/image", params={"width": 300}
    )
    assert picture.headers["content-type"] == "image/png"
    assert picture.content.startswith(b"\x89PNG")
    no_picture = client.get(f"{BASE}/documents/{by_name['note.txt']['id']}/pages/1/image")
    assert no_picture.status_code == 204

    first = client.get(f"{BASE}/documents", params={"limit": 2}).json()
    rest = client.get(f"{BASE}/documents", params={"cursor": first["next_cursor"]}).json()
    assert len(first["items"]) + len(rest["items"]) == 3


def test_upload_in_parts(client: TestClient) -> None:
    batch = client.post(f"{BASE}/uploads", json={"project_id": PROJECT}).json()
    place = f"{BASE}/uploads/{batch['source_id']}/{batch['batch_id']}"

    def parts() -> Any:
        for _ in range(100):
            yield b"0123456789" * 1000

    answer = client.put(f"{place}/file", params={"path": "Böx/big.txt"}, content=parts())
    assert answer.status_code == 204, answer.text
    assert client.post(f"{place}/finish").status_code == 202
    wait_for(client, batch["source_id"], "ready", 1)
    [document] = client.get(f"{BASE}/documents").json()["items"]
    assert (document["path"], document["size_bytes"]) == ("Böx/big.txt", 1_000_000)


def test_upload_as_a_form(client: TestClient) -> None:
    batch = client.post(f"{BASE}/uploads", json={"project_id": PROJECT}).json()
    place = f"{BASE}/uploads/{batch['source_id']}/{batch['batch_id']}"
    # The same name twice, because the files came from two folders.
    files = [("files", ("note.txt", b"First.")), ("files", ("note.txt", b"Second."))]
    answer = client.post(f"{place}/files", files=files)
    assert (answer.status_code, answer.json()) == (200, {"stored": 2}), answer.text
    client.post(f"{place}/files", files=files[:1])  # sent again after a lost answer
    client.post(f"{place}/finish")
    wait_for(client, batch["source_id"], "ready", 2)
    listed = client.get(f"{BASE}/documents").json()["items"]
    assert {doc["path"]: doc["size_bytes"] for doc in listed} == {
        "note.txt": 6,
        "note (2).txt": 7,
    }
    broken = client.post(f"{place}/files", content=b"no form")
    assert (broken.status_code, broken.json()["code"]) == (400, "sources.upload_not_readable")


def test_a_team_server_keeps_every_file_with_its_project(client: TestClient, folder: Path) -> None:
    """NFR-4. A request and a thread of this module have to say the project by themselves."""
    store = artifacts._here()
    artifacts.open_store(store.store, store.incoming, is_separate=True)
    source_id = connect(client, folder)
    client.post(f"{BASE}/connections/{source_id}/preview")
    client.post(f"{BASE}/connections/{source_id}/syncs")
    wait_for(client, source_id, "ready", 1)
    batch = client.post(f"{BASE}/uploads", json={"project_id": PROJECT}).json()
    where = f"{BASE}/uploads/{batch['source_id']}/{batch['batch_id']}/file"
    client.put(where, params={"path": "up.txt"}, content=b"Uploaded, and made up.")
    [note] = client.get(f"{BASE}/documents", params={"state": "ready"}).json()["items"]
    one = f"{BASE}/documents/{note['id']}"
    passage = client.get(f"{one}/text").json()["passages"][0]["id"]
    text_id = client.get(f"{one}/review").json()["text_id"]
    answer = client.post(
        f"{one}/correct",
        json={"text_id": text_id, "texts": [{"passage_id": passage, "text": "Better."}]},
    )
    assert answer.status_code < 300, answer.text
    with db.read_session() as session:
        rows = session.execute(select(FileRow.kind, FileRow.project_id)).all()
    assert {place for _, place in rows} == {PROJECT}
    assert {kind for kind, _ in rows} >= {"documents", "document_text"}


def test_errors_say_what_to_do(client: TestClient, folder: Path) -> None:
    missing = client.get(f"{BASE}/documents/01900000-0000-7000-8000-000000000001")
    assert missing.status_code == 404
    assert missing.json()["code"] == "sources.document_not_found"
    source_id = connect(client, folder / "not there")
    lost = client.post(f"{BASE}/connections/{source_id}/check")
    assert lost.status_code == 409
    assert lost.json()["code"] == "sources.folder_not_found"
    assert lost.json()["next_step"]


def test_change_and_remove(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    place = f"{BASE}/connections/{source_id}"
    changed = client.patch(place, json={"rules": {"include": ["*.pdf"]}}).json()
    assert changed["rules"]["include"] == ["*.pdf"]
    assert changed["name"] == "Shared"
    assert client.delete(place).status_code == 204
    assert client.get(place).status_code == 404
    listed = client.get(f"{BASE}/connections", params={"project_id": PROJECT}).json()
    assert listed["items"] == []


def test_kinds_describe_their_settings(client: TestClient) -> None:
    kinds = {kind["kind"]: kind for kind in client.get(f"{BASE}/kinds").json()}
    assert "folder" in kinds["local_folder"]["settings_schema"]["properties"]
    assert kinds["uploads"]["can_sync"] is False


def test_a_failed_sync_is_a_failed_job_with_the_same_words(
    client: TestClient, folder: Path
) -> None:
    source_id = connect(client, folder)
    for file in folder.iterdir():
        file.unlink()
    folder.rmdir()
    job_id = client.post(f"{BASE}/connections/{source_id}/syncs").json()["job_id"]
    job = jobs.wait(job_id)
    assert job.state == jobs.JobState.FAILED
    assert job.title == "Sync “Shared”"
    report = client.get(f"{BASE}/connections/{source_id}").json()["last_sync"]
    assert (job.reason, job.next_step) == (report["error"], report["error_next_step"])


def test_look_choose_and_schedule(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    place = f"{BASE}/connections/{source_id}"
    assert client.get(f"{place}/preview").json() is None
    refused = client.post(f"{place}/preview/count", json={})
    assert (refused.status_code, refused.json()["code"]) == (409, "sources.no_preview")

    started = client.post(f"{place}/preview")
    assert (started.status_code, started.json()["state"]) == (202, "running")
    jobs.wait(started.json()["job_id"])
    seen = client.get(f"{place}/preview").json()
    assert (seen["state"], seen["found"], seen["count"]["files"]) == ("finished", 3, 3)
    assert (seen["count"]["scans"], seen["count"]["pdfs_opened"]) == (0, 1)
    assert [(t["label"], t["files"]) for t in seen["count"]["types"]] == [
        ("Plain text", 1),
        ("PDF", 1),
    ]
    [skipped] = seen["count"]["skipped"]
    assert (skipped["code"], skipped["files"]) == ("empty", 1)
    fewer = client.post(f"{place}/preview/count", json={"include": ["*.pdf"]}).json()
    assert (fewer["files"], fewer["left_out"]) == (1, 2)
    assert client.get(place).json()["rules"]["include"] == [], "counting saves nothing"

    client.post(f"{place}/syncs")
    source = wait_for(client, source_id, "ready", 1)
    assert source["last_sync"]["counts"]["found"] == seen["count"]["files"]

    rules = {"include": ["*.pdf"], "exclude": [], "media_types": []}
    asked = client.patch(place, json={"rules": rules})
    assert (asked.status_code, asked.json()["code"]) == (409, "sources.known_files_outside_rules")
    changed = client.patch(place, json={"rules": rules, "known_files": "exclude"}).json()
    assert changed["documents_by_state"]["excluded"] == 2

    daily = {"every": "day", "at": "03:15"}
    changed = client.patch(place, json={"schedule": daily}).json()
    assert changed["schedule"] == {"every": "day", "at": "03:15", "weekday": 0}
    assert changed["next_sync_at"]
    wrong = client.patch(place, json={"schedule": {"every": "day", "at": "25:00"}})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "sources.schedule_not_valid")


def test_the_question_about_missing_files(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    place = f"{BASE}/connections/{source_id}"
    jobs.wait(client.post(f"{place}/syncs").json()["job_id"])
    for file in folder.iterdir():
        file.unlink()
    job = jobs.wait(client.post(f"{place}/syncs").json()["job_id"])
    assert job.state == "failed"
    question = client.get(place).json()["question"]
    assert (question["kind"], question["gone"], question["known"]) == ("vanished", 2, 2)
    answer = {"accept_gone": question["gone"]}
    jobs.wait(client.post(f"{place}/syncs", json=answer).json()["job_id"])
    after = client.get(place).json()
    assert after["question"] is None
    assert after["documents_by_state"] == {"deleted": 3}


def test_the_guide_names_each_permission_and_why(client: TestClient) -> None:
    kinds = {kind["kind"]: kind for kind in client.get("/api/v1/sources/kinds").json()}
    assert (kinds["sharepoint"]["is_local"], kinds["sharepoint"]["secrets"]) == (
        False,
        ["client_secret"],
    )
    guide = client.get("/api/v1/sources/kinds/sharepoint/guide").json()["text"]
    for part in ("`Sites.Selected`", "| Permission | Needed | Why |", '"roles": ["read"]'):
        assert part in guide
    assert client.get("/api/v1/sources/kinds/local_folder/guide").status_code == 422
    assert client.get("/api/v1/sources/kinds/..%2Fmodule/guide").status_code in {404, 422}


def test_a_source_names_its_addresses_and_waits_for_a_yes(client: TestClient) -> None:
    body = {
        "project_id": PROJECT,
        "name": "Claims",
        "kind": "sharepoint",
        "settings": {
            "site": "https://contoso.sharepoint.com/sites/Claims",
            "tenant": "contoso.onmicrosoft.com",
            "client_id": "0a1b2c3d-0000-4000-8000-00000000000c",
            "sign_in": "user",
        },
    }
    source = client.post("/api/v1/sources/connections", json=body).json()
    assert [address["is_allowed"] for address in source["addresses"]] == [False] * 3
    here = f"/api/v1/sources/connections/{source['id']}"
    refused = client.get(f"{here}/places")
    assert (refused.status_code, refused.json()["code"]) == (409, "sources.address_refused")
    assert client.get(f"{here}/sign-in").json()["state"] == "not_signed_in"
    assert client.post(f"{here}/sign-in").json()["code"] == "sources.address_refused"

    names = [address["name"] for address in source["addresses"]]
    allowed = client.patch(here, json={"allow_addresses": names}).json()
    assert [address["is_allowed"] for address in allowed["addresses"]] == [True] * 3


def test_hold_back_look_and_decide(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    client.post(f"{BASE}/connections/{source_id}/syncs")
    source = wait_for(client, source_id, "ready", 1)
    assert source["held"] == 0
    assert source["last_sync"]["activity"]["is_first"]
    holding = f"{BASE}/connections/{source_id}/holding"
    now = client.get(holding).json()
    assert (now["is_first"], now["limit_now"], now["volume_limit"]) == (False, 20, None)
    assert [known["label"] for known in now["types"]] == ["PDF", "Plain text"]
    assert not now["is_checking_people"], "a folder does not say who changed a file"
    changed = client.patch(holding, json={"volume_limit": 1, "check_rewrites": False}).json()
    assert (changed["limit_now"], changed["check_rewrites"]) == (1, False)
    assert changed["check_volume"] is True
    assert client.patch(holding, json={"volume_limit": None}).json()["limit_now"] == 20
    assert client.patch(holding, json={"volume_limit": -1}).status_code == 422

    (folder / "table.csv").write_text("a,b\n1,2\n")
    (folder / "table 2.csv").write_text("a,b\n3,4\n")
    client.post(f"{BASE}/connections/{source_id}/syncs")
    source = wait_for(client, source_id, "held", 2)
    assert (source["held"], source["last_sync"]["counts"]["held"]) == (2, 2)
    seen = client.get(f"{BASE}/held", params={"project_id": PROJECT}).json()
    [batch] = seen["batches"]
    assert (seen["waiting"], batch["waiting"], batch["source_name"]) == (2, 2, "Shared")
    assert batch["reasons"] == [{"code": "new_type", "title": "A new type of file", "count": 2}]
    assert batch["types"] == [{"label": "CSV", "count": 2, "is_known": False}]
    assert batch["people"] == [{"name": None, "count": 2, "is_approved": False}]
    assert batch["activity"]["brought"] == 2
    listed = client.get(f"{BASE}/held/documents", params={"project_id": PROJECT}).json()["items"]
    one, two = listed
    assert one["reasons"][0]["message"] == "This source had no files of the type CSV before."
    assert client.get(f"{BASE}/documents/{one['document_id']}/text").status_code == 409
    original = client.get(f"{BASE}/documents/{two['document_id']}/original")
    assert original.content in (b"a,b\n1,2\n", b"a,b\n3,4\n")
    assert "attachment" in original.headers["content-disposition"]

    decision = {
        "project_id": PROJECT,
        "sync_id": batch["sync_id"],
        "action": "reject",
        "reason": "Not ours",
        "as_of": seen["as_of"],
    }
    answer = client.post(f"{BASE}/held/decisions", json={**decision, "held_ids": [one["id"]]})
    assert answer.json() == {"done": 1, "not_done": 0, "job_id": None}
    released = client.post(
        f"{BASE}/held/decisions",
        json={**decision, "action": "release", "reason": "Ours", "approve_types": True},
    )
    assert released.json()["done"] == 1
    # Without the add-on for reading, a table waits for a person to type its text.
    wait_for(client, source_id, "needs_review", 2)
    query = {"project_id": PROJECT, "decided": "true"}
    decided = client.get(f"{BASE}/held/documents", params=query).json()["items"]
    assert [(row["state"], row["can_decide"]) for row in decided] == [
        ("released", False),
        ("rejected", True),
    ]
    assert decided[0]["decision_reason"] == "Ours"
    assert len(client.get(holding).json()["types"]) == 3
    assert client.get(f"{BASE}/held", params={"project_id": PROJECT}).json()["waiting"] == 0


def test_enter_and_read_who_may_see_the_documents(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    client.post(f"{BASE}/connections/{source_id}/syncs")
    wait_for(client, source_id, "ready", 1)
    way = f"{BASE}/connections/{source_id}/access"
    before = client.get(way).json()
    assert (before["source_tells"], before["needs_an_answer"], before["unknown"]) == (
        False,
        True,
        2,
    )
    assert before["reasons"] == [
        {"message": "Nobody has said yet who may see the documents of this source.", "count": 2}
    ]
    refused = client.put(way, json={"audience": "chosen", "people": ["Ana"]})
    assert refused.status_code == 422
    assert refused.json()["code"] == "sources.sharing_not_valid"

    client.put(way, json={"audience": "company"})
    names = [f"person{number}@company.example" for number in range(120)]
    after = client.put(way, json={"audience": "chosen", "people": names, "groups": ["Claims"]})
    assert after.status_code == 200, after.text
    [everybody] = after.json()["lists"]
    [gate] = everybody["gates"]
    assert (everybody["count"], everybody["is_by_hand"], gate["count"]) == (2, True, 121)
    assert (len(gate["grants"]), gate["grants"][0]["grantee"]["name"]) == (100, "Claims")

    listed = client.get(f"{BASE}/access/narrowed", params={"project_id": PROJECT}).json()["items"]
    assert [(it["name"], it["lost"]) for it in listed] == [
        ("note.txt", ["Everybody in the company"]),
        ("report.pdf", ["Everybody in the company"]),
    ]
    document = client.get(f"{BASE}/documents/{listed[0]['document_id']}/access").json()
    assert (document["state"], document["narrowed_at"]) == ("by_hand", listed[0]["at"])

    people = client.get(f"{BASE}/connections/{source_id}/identities", params={"limit": 200}).json()
    assert len(people["items"]) == 121
    group = next(it["grantee"] for it in people["items"] if it["grantee"]["kind"] == "group")
    matched = client.post(f"{BASE}/identities/{group['id']}/match", json={"login": "claims-ad"})
    assert matched.json()["grantee"]["login"] == "claims-ad"
    assert matched.json()["matched_by"]
    nobody = f"{BASE}/identities/01900000-0000-7000-8000-00000000abcd/match"
    assert client.post(nobody, json={}).status_code == 404


def test_connect_and_say_at_once_who_may_see_the_documents(
    client: TestClient, folder: Path
) -> None:
    kinds = {it["kind"]: it["tells_access"] for it in client.get(f"{BASE}/kinds").json()}
    assert (kinds["local_folder"], kinds["sharepoint"]) == (False, True)
    body = {
        "project_id": PROJECT,
        "name": "Shared",
        "kind": "local_folder",
        "settings": {"folder": str(folder)},
        "sharing": {"audience": "chosen"},
    }
    assert client.post(f"{BASE}/connections", json=body).status_code == 422
    assert client.get(f"{BASE}/connections", params={"project_id": PROJECT}).json()["items"] == []
    body["sharing"] = {"audience": "chosen", "groups": ["Claims"]}
    source = client.post(f"{BASE}/connections", json=body).json()
    assert source["needs_audience"] is False
    way = f"{BASE}/connections/{source['id']}"
    assert client.get(f"{way}/access").json()["groups"] == ["Claims"]
    assert client.put(f"{way}/access", json={"audience": "not_said"}).status_code == 200
    assert client.get(way).json()["needs_audience"] is True


def test_deal_with_documents_that_fewer_people_may_see(client: TestClient, folder: Path) -> None:
    source_id = connect(client, folder)
    client.put(f"{BASE}/connections/{source_id}/access", json={"audience": "company"})
    client.post(f"{BASE}/connections/{source_id}/syncs")
    wait_for(client, source_id, "ready", 1)
    client.put(f"{BASE}/connections/{source_id}/access", json={"audience": "project"})
    listed = client.get(f"{BASE}/access/narrowed", params={"project_id": PROJECT}).json()["items"]
    body = {
        "project_id": PROJECT,
        "document_ids": [it["document_id"] for it in listed],
        "reason": "Trained again",
        "as_of": max(it["at"] for it in listed),
    }
    answer = client.post(f"{BASE}/access/narrowed/settle", json=body)
    assert answer.json() == {"done": 2, "not_done": 0}
    assert client.post(f"{BASE}/access/narrowed/settle", json=body).json()["not_done"] == 2
