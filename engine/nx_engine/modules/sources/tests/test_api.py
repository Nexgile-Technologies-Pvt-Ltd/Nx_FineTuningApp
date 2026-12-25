"""The routes, through HTTP, on a real workspace."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.core import jobs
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
