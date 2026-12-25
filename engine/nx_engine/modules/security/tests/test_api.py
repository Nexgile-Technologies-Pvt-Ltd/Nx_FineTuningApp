"""The routes and the parts put together, on a real workspace."""

from __future__ import annotations

import csv
import io
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import (
    Audit,
    AuditResult,
    Egress,
    EgressPurpose,
    EgressRefusedError,
    Secrets,
    Security,
)
from nx_engine.core import db, registry, web
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.modules.security.service import SecurityService, create, for_workspace

API = "/api/v1/security"
MARKER = "marker-9c1e-do-not-find-me"


@pytest.fixture(autouse=True)
def _store_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")


@pytest.fixture
def security(client: TestClient) -> SecurityService:
    return for_workspace()


def actions(client: TestClient, **query: str) -> list[str]:
    return [
        entry["action"] for entry in client.get(f"{API}/activity", params=query).json()["items"]
    ]


# -- the parts belong together ---------------------------------------------------------------- #


def test_the_registry_gives_the_real_module(workspace: db.Database) -> None:
    security = registry.get(Security)
    assert isinstance(security, SecurityService)
    assert isinstance(security, Security)
    assert security is create() is create()
    assert create(Audit) is security.audit
    assert create(Secrets) is security.secrets
    assert create(Egress) is security.egress


def test_two_workspaces_do_not_share_secrets(tmp_path: Path) -> None:
    ids = []
    for name in ("one", "two"):
        settings = Settings(data_dir=tmp_path / name, enable_modules=frozenset({"security"}))
        with TestClient(create_app(settings)):
            ids.append(for_workspace().workspace_id)
        with TestClient(create_app(settings)):
            assert for_workspace().workspace_id == ids[-1]  # and it stays the same
    assert ids[0] != ids[1]


# -- activity log ---------------------------------------------------------------------------------- #


def test_search_the_activity_log(client: TestClient, security: SecurityService) -> None:
    for number in range(5):
        security.audit.record("projects.renamed", "project", f"p-{number}", {"note": "Größe"})
    security.audit.record("projects.deleted", "project", "p-0", result=AuditResult.FAILED)
    first = client.get(f"{API}/activity", params={"text": "größe", "limit": 3}).json()
    assert [entry["object_id"] for entry in first["items"]] == ["p-4", "p-3", "p-2"]
    second = client.get(
        f"{API}/activity", params={"text": "größe", "cursor": first["next_cursor"]}
    ).json()
    assert [entry["object_id"] for entry in second["items"]] == ["p-1", "p-0"]
    assert second["next_cursor"] is None
    assert actions(client, result="failed") == ["projects.deleted"]
    entry = first["items"][0]
    assert entry["actor"] == "Local user"
    assert entry["details"] == {"note": "Größe"}
    assert entry["at"].endswith("Z")
    assert client.get(f"{API}/activity", params={"cursor": "x"}).status_code == 422


def test_check_the_activity_log(client: TestClient, security: SecurityService) -> None:
    entry = security.audit.record("projects.created", "project", "p")
    check = client.get(f"{API}/activity/check").json()
    assert check["intact"] is True
    assert check["last_entry"] == {"number": entry.number, "digest": entry.digest}
    earlier = {"number": str(entry.number), "digest": "f" * 64}
    check = client.get(f"{API}/activity/check", params=earlier).json()
    assert check["intact"] is False
    assert check["first_damaged"] == entry.number


def test_export_the_activity_log(client: TestClient, security: SecurityService) -> None:
    security.audit.record("projects.renamed", "project", "=1+1", {"note": "Größe; “x”"})
    answer = client.get(f"{API}/activity/export", params={"format": "csv"})
    assert answer.headers["content-disposition"] == 'attachment; filename="activity-log.csv"'
    assert answer.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig"))))
    assert rows[0]["object_id"] == "'=1+1"  # a spreadsheet must not run it
    assert json.loads(rows[0]["details"]) == {"note": "Größe; “x”"}

    answer = client.get(f"{API}/activity/export", params={"format": "jsonl"})
    first, *entries = [json.loads(line) for line in answer.text.splitlines()]
    assert [entry["number"] for entry in entries] == list(range(1, len(entries) + 1))
    assert first["last_entry"] == {
        "number": entries[-1]["number"],
        "digest": entries[-1]["digest"],
    }
    assert entries[-1]["action"] == "security.activity_exported"
    assert security.audit.verify(security.audit.head()).intact


# -- secrets ------------------------------------------------------------------------------------------ #


def test_no_route_gives_a_secret_back(client: TestClient, security: SecurityService) -> None:
    name = "sources/s-1/client_secret"
    security.secrets.put(name, "old value", label="Client secret of “Claims”")
    answer = client.put(f"{API}/secrets", json={"name": name, "value": MARKER})
    assert answer.status_code == 200
    assert security.secrets.get(name).reveal() == MARKER
    listed = client.get(f"{API}/secrets")
    assert listed.json()["secrets"][0]["label"] == "Client secret of “Claims”"
    assert listed.json()["secrets"][0]["state"] == "saved"
    for text in (answer.text, listed.text, client.get(f"{API}/activity").text):
        assert MARKER not in text
    assert client.delete(f"{API}/secrets", params={"name": name}).status_code == 204
    assert client.get(f"{API}/secrets").json()["secrets"] == []
    assert "security.secret_deleted" in actions(client)


def test_only_a_secret_on_the_list_can_be_entered_again(client: TestClient) -> None:
    answer = client.put(f"{API}/secrets", json={"name": "sources/x/token", "value": MARKER})
    assert answer.status_code == 404
    assert answer.json()["code"] == "security.secret_not_found"
    wrong = client.put(f"{API}/secrets", json={"name": 7, "value": MARKER})
    assert wrong.status_code == 422
    assert MARKER not in wrong.text


def test_errors_and_logs_hide_a_secret_that_was_used(
    client: TestClient, security: SecurityService, caplog: pytest.LogCaptureFixture
) -> None:
    security.secrets.put("sources/s-1/token", MARKER)
    logging.getLogger("some.library").warning("401 for %s", MARKER)
    assert "401 for •••" in caplog.text

    answer = web.problem(400, "x", "security.x", f"401 for {MARKER}", "Go on.")
    assert MARKER not in bytes(answer.body).decode()


# -- outgoing connections ---------------------------------------------------------------------------------- #


def test_allow_an_address_and_take_it_back(client: TestClient, security: SecurityService) -> None:
    body = {"purpose": "source_sync", "host": "Contoso.SharePoint.com", "note": "Claims"}
    rule = client.post(f"{API}/allowed-addresses", json=body).json()
    assert (rule["host"], rule["port"]) == ("contoso.sharepoint.com", 443)
    assert client.get(f"{API}/allowed-addresses").json() == [rule]
    assert client.delete(f"{API}/allowed-addresses/{rule['id']}").status_code == 204
    assert client.get(f"{API}/allowed-addresses").json() == []
    assert actions(client)[:2] == ["security.address_taken_back", "security.address_allowed"]
    with pytest.raises(EgressRefusedError):
        security.egress.check("https://contoso.sharepoint.com/", EgressPurpose.SOURCE_SYNC)
    (refused,) = client.get(f"{API}/connections").json()["items"]
    assert (refused["state"], refused["refusal"]) == ("refused", "not_allowed")
    (destination,) = client.get(f"{API}/destinations").json()
    assert (destination["host"], destination["refused"]) == ("contoso.sharepoint.com", 1)


def test_a_wrong_address_says_what_to_do(client: TestClient) -> None:
    body = {"purpose": "source_sync", "host": "https://user:pw@example.com/x"}
    answer = client.post(f"{API}/allowed-addresses", json=body)
    assert answer.status_code == 403
    assert answer.json()["next_step"]


def test_network_settings(client: TestClient) -> None:
    url = f"{API}/network-settings"
    assert client.get(url).json() == {"offline": False, "proxy": "system", "certificate_file": None}
    assert client.patch(url, json={"offline": True}).json()["offline"] is True
    assert client.patch(url, json={"proxy": "proxy.example.com:8080"}).json()["offline"] is True
    assert actions(client)[:2] == ["security.proxy_changed", "security.offline_mode_changed"]
    assert client.patch(url, json={"proxy": "http://user:pw@proxy:1"}).status_code == 400
    assert client.patch(url, json={"certificate_file": "/no/such/file"}).status_code == 400


# -- when the workspace opens ---------------------------------------------------------------------------------- #


@pytest.fixture
def opened(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", enable_modules=frozenset({"security"}))


def work(settings: Settings, entries: int) -> list[str]:
    with TestClient(create_app(settings)):
        audit = for_workspace().audit
        for number in range(entries):
            audit.record("projects.renamed", "project", str(number))
        return [entry.action for entry in audit.all()]


def test_a_restored_backup_is_noted_in_the_log(opened: Settings) -> None:
    file = opened.data_dir / "workspaces" / "default" / "workspace.db"
    assert "security.older_workspace_opened" not in work(opened, 3)
    backup = file.read_bytes()
    assert "security.older_workspace_opened" not in work(opened, 4)
    file.write_bytes(backup)
    found = work(opened, 0)
    assert found.count("security.older_workspace_opened") == 1
    assert work(opened, 1).count("security.older_workspace_opened") == 1  # only once
    with TestClient(create_app(opened)):
        audit = for_workspace().audit
        (entry,) = [e for e in audit.all() if e.action == "security.older_workspace_opened"]
        assert entry.details["last_entry_before"] == 7
        assert entry.details["last_entry_now"] == 3
        assert audit.verify().intact


def test_a_damaged_note_does_not_stop_the_start(opened: Settings) -> None:
    work(opened, 2)
    note = opened.data_dir / "workspaces" / "activity-log-last-seen.json"
    for content in ("", "[]", '{"x": 1}', "{"):
        note.write_text(content, encoding="utf-8")
        assert "security.older_workspace_opened" not in work(opened, 1)
    assert json.loads(note.read_text(encoding="utf-8"))
