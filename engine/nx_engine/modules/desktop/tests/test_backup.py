"""What the engine adds to a backup. The rest is in `apps/desktop/src/main/backup/`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.desktop import Desktop
from nx_engine.contracts.security import Security
from nx_engine.core import host
from nx_engine.fakes.desktop import FakeDesktop

IS_READY = hasattr(host.Host, "back_up") and hasattr(Security, "key_for_backup")
needs_both = pytest.mark.skipif(not IS_READY, reason="waits for #1 and #20, see service.py")


@needs_both
def test_a_copy_that_opens_elsewhere(client: TestClient) -> None:
    answer = client.post("/api/v1/desktop/backup-copy")
    assert answer.status_code == 200, answer.text
    copy = answer.json()
    workspace = host.workspace()
    assert (copy["folder"], copy["name"]) == (str(workspace.folder), workspace.name)
    database = Path(copy["database"])
    assert database.parent == workspace.backups
    assert not database.read_bytes().startswith(
        b"SQLite format 3"
    )  # it is encrypted like the original
    # Whoever restores the file needs a key that fits this copy, and nobody has seen it before.
    made, own = json.loads(copy["key_file"]), json.loads(copy["own_key_file"])
    assert made["key_id"] == own["key_id"]
    assert made["recovery"] is not None
    assert copy["recovery_key"] not in copy["key_file"]


@needs_both
def test_both_are_in_the_activity_log(client: TestClient) -> None:
    client.post("/api/v1/desktop/backup-copy")
    body = {"made_at": "2026-03-01T10:00:00Z", "app": "1.2.3"}
    assert client.post("/api/v1/desktop/backup-restored", json=body).status_code == 204
    entries = client.get("/api/v1/security/activity").json()["items"]
    found = {entry["action"]: entry["details"] for entry in entries}
    assert "desktop.backup_started" in found
    assert found["desktop.backup_restored"]["app_version"] == "1.2.3"


def test_the_app_knows_whether_it_can_make_one(client: TestClient) -> None:
    assert client.get("/api/v1/desktop/backup-ready").json() == {"ready": IS_READY}


@pytest.mark.skipif(IS_READY, reason="backups work, so `can_back_up` can go away")
def test_without_the_two_parts_it_says_so(client: TestClient) -> None:
    answer = client.post("/api/v1/desktop/backup-copy")
    assert answer.status_code == 503, answer.text
    assert answer.json()["code"] == "desktop.backup_not_ready"
    entries = client.get("/api/v1/security/activity").json()["items"]
    assert "desktop.backup_started" not in {entry["action"] for entry in entries}


def test_the_stand_in_fits() -> None:
    fake = FakeDesktop()
    assert isinstance(fake, Desktop)
    assert fake.copy_for_backup().database.exists()
