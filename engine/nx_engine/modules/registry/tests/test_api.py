"""The routes, on a real workspace whose tables come from the migrations."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation, GateStatus
from nx_engine.contracts.registry import (
    FileChangedError,
    LoadPurpose,
    NewVersion,
    Registry,
    Version,
    VersionStatus,
)
from nx_engine.core import db
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_new_version
from nx_engine.modules.registry.service import RegistryService, workspace_files

V = "/api/v1/registry/versions"
KEYS = "/api/v1/registry/keys"


@pytest.fixture
def service(client: TestClient) -> RegistryService:
    found = modules.get(Registry)
    assert isinstance(found, RegistryService)
    return found


@pytest.fixture
def version(service: RegistryService) -> Version:
    """A version whose files are really there."""
    return service.register(with_files(sample_new_version("run-1", SAMPLE_LINE_ID)))


def with_files(new: NewVersion) -> NewVersion:
    files = []
    for file in new.files:
        content = f"{new.run_id}, {file.name}".encode()
        digest = workspace_files().put(BytesIO(content), "weights")
        files.append(replace(file, digest=digest, size_bytes=len(content)))
    return replace(new, files=files)


def pass_the_gate(version_id: str) -> None:
    evaluation = modules.get(Evaluation)
    assert isinstance(evaluation, FakeEvaluation)
    evaluation.set_gate(version_id, GateStatus.PASSED)


def test_the_list_shows_each_version_with_the_name_of_its_line(
    client: TestClient, service: RegistryService
) -> None:
    made = [service.register(sample_new_version(f"run-{n}", SAMPLE_LINE_ID)) for n in range(3)]
    first = client.get(V, params={"limit": 2}).json()
    assert [v["id"] for v in first["items"]] == [made[2].id, made[1].id]
    assert first["items"][0]["line_name"] == "Sample: Claims triage"
    second = client.get(V, params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [v["id"] for v in second["items"]] == [made[0].id]
    assert second["next_cursor"] is None


def test_the_list_can_be_filtered(
    client: TestClient, service: RegistryService, version: Version
) -> None:
    service.set_status(version.id, VersionStatus.RETIRED, reason="Not needed.")
    assert client.get(V, params={"status": ["candidate"]}).json()["items"] == []
    assert len(client.get(V, params={"status": ["candidate", "retired"]}).json()["items"]) == 1
    assert client.get(V, params={"line_id": new_id()}).json()["items"] == []
    assert len(client.get(V, params={"project_id": version.project_id}).json()["items"]) == 1


def test_lines_with_a_version_are_offered_as_a_filter(client: TestClient, version: Version) -> None:
    assert client.get("/api/v1/registry/lines").json() == [
        {"id": version.line_id, "name": "Sample: Claims triage"}
    ]


def test_the_detail_has_base_method_datasets_owner_and_history(
    client: TestClient, version: Version
) -> None:
    body = client.get(f"{V}/{version.id}").json()
    assert body["base"]["revision"] == version.base.revision
    assert body["method"] == version.method
    assert body["datasets"][0]["dataset_version_id"] == version.datasets[0].dataset_version_id
    assert body["datasets"][0]["name"].startswith("Sample")
    assert body["owner_name"] == version.owner_name
    assert body["files"][0]["digest"] == version.files[0].digest
    assert body["signature"]["state"] == "signed"
    assert body["history"] == []


def test_an_unknown_version_is_a_clear_error(client: TestClient) -> None:
    answer = client.get(f"{V}/{new_id()}")
    assert answer.status_code == 404
    assert answer.json()["code"] == "registry.version_not_found"
    assert answer.json()["next_step"]


def test_a_version_is_retired_and_comes_back_as_a_candidate(
    client: TestClient, version: Version
) -> None:
    body = client.get(f"{V}/{version.id}").json()
    request = {"status": "retired", "reason": "Too slow.", "expected_revision": body["revision"]}
    retired = client.post(f"{V}/{version.id}/status", json=request).json()
    assert retired["status"] == "retired"
    assert [(c["before"], c["after"], c["reason"]) for c in retired["history"]] == [
        ("candidate", "retired", "Too slow.")
    ]
    assert {a["status"]: a["allowed"] for a in retired["actions"]} == {
        "candidate": True,
        "retired": False,
    }
    again = client.post(f"{V}/{version.id}/status", json=request)
    assert again.status_code == 409


def test_a_change_made_in_between_is_not_overwritten(
    client: TestClient, service: RegistryService, version: Version
) -> None:
    seen = version.revision
    service.set_status(version.id, VersionStatus.RETIRED, reason="First.")
    service.set_status(version.id, VersionStatus.CANDIDATE, reason="Second.")
    request = {"status": "retired", "reason": "Third.", "expected_revision": seen}
    answer = client.post(f"{V}/{version.id}/status", json=request)
    assert (answer.status_code, answer.json()["code"]) == (409, "registry.status_conflict")


@pytest.mark.parametrize("status", ["live", "canary", "shadow", "rollback_target"])
def test_no_route_gives_a_version_traffic(
    client: TestClient, version: Version, status: str
) -> None:
    request = {"status": status, "reason": "Go.", "expected_revision": version.revision}
    assert client.post(f"{V}/{version.id}/status", json=request).status_code == 422


def test_a_change_needs_a_reason(client: TestClient, version: Version) -> None:
    for reason in ("", "   "):
        request = {"status": "retired", "reason": reason, "expected_revision": version.revision}
        answer = client.post(f"{V}/{version.id}/status", json=request)
        assert answer.status_code in (409, 422)
    assert client.get(f"{V}/{version.id}").json()["status"] == "candidate"


def test_a_version_with_traffic_cannot_be_retired_or_reset_here(
    client: TestClient, service: RegistryService, version: Version
) -> None:
    pass_the_gate(version.id)
    service.set_status(version.id, VersionStatus.LIVE, reason="Released.")
    body = client.get(f"{V}/{version.id}").json()
    assert (body["status"], body["traffic_percent"], body["can_serve"]) == ("live", 100, True)
    assert [a["allowed"] for a in body["actions"]] == [False, False]
    for status in ("candidate", "retired"):
        request = {"status": status, "reason": "Away.", "expected_revision": body["revision"]}
        answer = client.post(f"{V}/{version.id}/status", json=request)
        assert answer.status_code == 409
        assert "traffic" in answer.json()["detail"]


def test_a_version_that_did_not_pass_its_tests_says_so(
    client: TestClient, version: Version
) -> None:
    body = client.get(f"{V}/{version.id}").json()
    assert body["can_serve"] is False
    assert body["serve_reasons"]


def test_a_lost_file_marks_the_version_as_damaged(client: TestClient, version: Version) -> None:
    lost = version.files[0].digest
    next(db.current().path.parent.rglob(lost)).unlink()
    body = client.post(f"{V}/{version.id}/check").json()
    assert body["health"] == "damaged"
    assert version.files[0].name in body["health_reason"]
    assert body["can_serve"] is False


def test_the_datasets_of_a_version_are_held(client: TestClient, version: Version) -> None:
    datasets = modules.get(Datasets)
    assert isinstance(datasets, FakeDatasets)
    uses = datasets.uses[version.datasets[0].dataset_version_id]
    assert ("model_version", version.id, version.name) in uses


def test_keys_are_listed_and_replaced(client: TestClient, version: Version) -> None:
    [first] = client.get(KEYS).json()
    assert (first["state"], first["is_own"], first["on_this_computer"]) == ("active", True, True)
    made = client.post(KEYS, json={"reason": "The old computer was sold."})
    assert made.status_code == 201
    states = {key["id"]: key["state"] for key in client.get(KEYS).json()}
    assert states == {first["id"]: "old", made.json()["id"]: "active"}
    answer = client.post(f"{KEYS}/{first['id']}/decision", json={"trust": False, "reason": "No."})
    assert (answer.status_code, answer.json()["code"]) == (409, "registry.cannot_sign")
    answer = client.post(f"{KEYS}/unknown/decision", json={"trust": True, "reason": "Yes."})
    assert (answer.status_code, answer.json()["code"]) == (404, "registry.key_not_found")


def test_own_versions_are_signed_and_not_accepted(client: TestClient, version: Version) -> None:
    signed = client.post(f"{V}/{version.id}/sign", json={"reason": "Checked by hand."})
    assert signed.json()["signature"]["reason"] == "Checked by hand."
    assert signed.json()["signature"]["signed_by"] == "this_workspace"
    refused = client.post(f"{V}/{version.id}/accept", json={"reason": "Fine."})
    assert refused.status_code == 409


@pytest.mark.parametrize("purpose", list(LoadPurpose))
def test_a_file_changed_on_the_disk_is_never_loaded(
    client: TestClient, service: RegistryService, version: Version, purpose: LoadPurpose
) -> None:
    pass_the_gate(version.id)
    permit = service.check_load(version.id, purpose, base_digest=version.base.digest)
    assert permit.files == version.files
    adapter = next(db.current().path.parent.rglob(version.files[0].digest))
    content = bytearray(adapter.read_bytes())
    content[0] ^= 1
    adapter.write_bytes(content)
    with pytest.raises(FileChangedError, match=r"adapter_model\.safetensors is changed"):
        service.check_load(version.id, purpose, base_digest=version.base.digest)
    assert client.get(f"{V}/{version.id}").json()["health"] == "damaged"
