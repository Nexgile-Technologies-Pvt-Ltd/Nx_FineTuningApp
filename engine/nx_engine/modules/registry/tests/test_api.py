"""The routes, on a real workspace whose tables come from the migrations."""

from __future__ import annotations

import base64
import csv
import json
import threading
import zipfile
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO, StringIO
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.curation import ChunkFilter, Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation, GateStatus
from nx_engine.contracts.registry import (
    Direction,
    FileChangedError,
    LoadPurpose,
    NewVersion,
    NodeKind,
    Registry,
    Trace,
    TraceNode,
    Version,
    VersionStatus,
)
from nx_engine.contracts.training import RUN_FINISHED, ResultFile, Run, RunState, Training
from nx_engine.core import artifacts, events, host
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_new_version
from nx_engine.fakes.training import Scenario
from nx_engine.modules.registry import service as service_module
from nx_engine.modules.registry.packs import check_archive
from nx_engine.modules.registry.service import RegistryService
from nx_engine.modules.registry.views import trace_csv

from .test_exports import safetensors
from .test_runs import SampleRuns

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
        content = f"{new.run_id}, {file.name}".encode().ljust(64)
        if file.name.endswith(".safetensors"):
            content = safetensors(content)
        elif file.name.endswith(".json"):
            content = json.dumps({"r": 16, "made_for": new.run_id}).encode()
        digest = artifacts.put(BytesIO(content), "weights")
        files.append(replace(file, digest=digest, size_bytes=len(content)))
    return replace(new, files=files)


class StoredRuns(SampleRuns):
    """Puts the files of a run into the workspace, as the real ``training`` does."""

    def __init__(self) -> None:
        super().__init__()
        self.states: dict[str, RunState] = {}

    def get_run(self, run_id: str) -> Run:
        run = super().get_run(run_id)
        return run.model_copy(update={"state": self.states.get(run_id, run.state)})

    def result_files(self, run_id: str) -> Sequence[ResultFile]:
        stored = []
        for file in super().result_files(run_id):
            digest = artifacts.put(BytesIO(f"{run_id} {file.name}".encode()), "weights")
            stored.append(file.model_copy(update={"digest": f"sha256:{digest}"}))
        return stored


def pass_the_gate(version_id: str) -> None:
    evaluation = modules.get(Evaluation)
    assert isinstance(evaluation, FakeEvaluation)
    evaluation.set_gate(version_id, GateStatus.PASSED)
    service = modules.get(Registry)
    assert isinstance(service, RegistryService)
    gate = service.ask_release(version_id)
    service.gates.decide(gate.id, seen=gate.request.digest, approve=True, reason="It is better.")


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


def test_the_version_that_a_run_made_is_found(client: TestClient, service: RegistryService) -> None:
    first, _ = [service.register(sample_new_version(new_id())) for _ in range(2)]
    found = client.get(V, params={"run_id": first.run_id}).json()["items"]
    assert [v["id"] for v in found] == [first.id]
    assert client.get(V, params={"run_id": new_id()}).json()["items"] == []


def test_lines_with_a_version_are_offered_as_a_filter(client: TestClient, version: Version) -> None:
    assert client.get("/api/v1/registry/lines").json() == [
        {"id": version.line_id, "name": "Sample: Claims triage"}
    ]


def test_the_filter_offers_only_lines_of_the_open_project(
    client: TestClient, version: Version
) -> None:
    lines = "/api/v1/registry/lines"
    assert len(client.get(lines, params={"project_id": version.project_id}).json()) == 1
    assert client.get(lines, params={"project_id": new_id()}).json() == []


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


def test_a_live_version_is_held_back_and_let_answer_again(
    client: TestClient, service: RegistryService, version: Version
) -> None:
    pass_the_gate(version.id)
    service.set_status(version.id, VersionStatus.LIVE, reason="Released.")
    hold = {"is_held": True, "reason": "It names wrong amounts."}
    held = client.post(f"{V}/{version.id}/hold", json=hold).json()
    assert held["held"]["reason"] == "It names wrong amounts."
    assert held["held"]["by"]
    assert (held["status"], held["can_serve"]) == ("live", False)
    assert "It names wrong amounts." in held["serve_reasons"][0]
    [row] = [it for it in client.get(V).json()["items"] if it["id"] == version.id]
    assert row["held"] == held["held"]
    assert client.post(f"{V}/{version.id}/hold", json=hold | {"reason": ""}).status_code == 422
    free = client.post(f"{V}/{version.id}/hold", json={"is_held": False, "reason": "Repaired."})
    assert (free.json()["held"], free.json()["can_serve"]) == (None, True)


def test_a_version_that_becomes_a_candidate_again_needs_only_a_new_release(
    service: RegistryService, version: Version
) -> None:
    pass_the_gate(version.id)
    service.set_status(version.id, VersionStatus.LIVE, reason="Released.")
    service.hold_back(version.id, reason="Slow.")
    # As serving does it when it goes back to the version before.
    service.set_status(version.id, VersionStatus.CANDIDATE, reason="Stopped.")
    assert service.get(version.id).held is None
    assert not service.can_serve(version.id).allowed


def test_a_version_that_did_not_pass_its_tests_says_so(
    client: TestClient, version: Version
) -> None:
    body = client.get(f"{V}/{version.id}").json()
    assert body["can_serve"] is False
    assert body["serve_reasons"]


def test_a_lost_file_marks_the_version_as_damaged(client: TestClient, version: Version) -> None:
    lost = version.files[0].digest
    next(host.workspace().artifacts.rglob(lost)).unlink()
    body = client.post(f"{V}/{version.id}/check").json()
    assert body["health"] == "damaged"
    assert version.files[0].name in body["health_reason"]
    assert body["can_serve"] is False


def test_the_files_of_a_version_are_kept(client: TestClient, version: Version) -> None:
    for file in version.files:
        [use] = artifacts.users(file.digest)
        assert (use.label, use.file_name) == ("Sample: Claims triage, v1", file.name)
        with pytest.raises(artifacts.FileInUseError, match="Claims triage, v1"):
            artifacts.delete(file.digest)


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
    adapter = next(host.workspace().artifacts.rglob(version.files[0].digest))
    content = bytearray(adapter.read_bytes())
    content[0] ^= 1
    adapter.write_bytes(content)
    with pytest.raises(FileChangedError, match=r"adapter_model\.safetensors is changed"):
        service.check_load(version.id, purpose, base_digest=version.base.digest)
    assert client.get(f"{V}/{version.id}").json()["health"] == "damaged"


def test_a_cancelled_run_becomes_a_version_by_hand(client: TestClient) -> None:
    runs = StoredRuns()
    modules.current().provide(Training, runs)
    run_id = runs.finish(Scenario.HEALTHY)
    runs.states[run_id] = RunState.CANCELLED
    path = f"/api/v1/registry/runs/{run_id}/version"
    assert client.post(path, json={"reason": " "}).status_code == 422
    body = client.post(path, json={"reason": "The loss was already flat."}).json()
    assert (body["origin"], body["status"]) == ("failed_run", "candidate")
    assert body["note"] == "The loss was already flat."
    assert (body["health"], body["signature"]["state"]) == ("ok", "signed")
    assert client.post(path, json={"reason": "Once more."}).json()["id"] == body["id"]


def test_the_end_of_a_run_that_arrives_twice_makes_one_candidate(client: TestClient) -> None:
    runs = StoredRuns()
    modules.current().provide(Training, runs)
    heard = threading.Event()

    def listen(group: Sequence[events.Event]) -> None:
        service_module._runs_finished(group)
        if group[-1].data.get("last"):
            heard.set()

    stop = events.subscribe(RUN_FINISHED, listen)
    run_id = runs.finish(Scenario.HEALTHY)
    events.publish(RUN_FINISHED, {"run_id": "unknown"})
    events.publish(RUN_FINISHED, {"run_id": run_id})
    events.publish(RUN_FINISHED, {"run_id": run_id, "last": True})
    assert heard.wait(10)
    stop()
    [body] = client.get(V).json()["items"]
    assert (body["status"], body["origin"]) == ("candidate", "run")


# Export

UPLOAD = "/api/v1/registry/imports"


def test_an_export_leaves_and_comes_back_through_the_api(
    client: TestClient, version: Version
) -> None:
    choice = client.get(f"{V}/{version.id}/export").json()
    assert [part["name"] for part in choice["model"]] == [f.name for f in version.files]
    assert choice["base"]["reason"] is not None
    made = client.post(f"{V}/{version.id}/export", json={})
    assert made.status_code == 201
    export = made.json()
    assert export["is_signed"] is True
    assert client.get(f"/api/v1/registry/exports/{export['id']}").json() == export
    answer = client.get(f"/api/v1/registry/exports/{export['id']}/file")
    assert answer.headers["content-type"] == "application/zip"
    assert export["file_name"] in answer.headers["content-disposition"]
    with zipfile.ZipFile(BytesIO(answer.content)) as archive:
        assert set(archive.namelist()) == {f["path"] for f in export["files"]} | {"export.json"}
    received = client.post(UPLOAD, files={"file": ("export.zip", answer.content)})
    assert received.status_code == 201, received.text
    body = received.json()
    assert (body["line_name"], body["number"]) == ("Sample: Claims triage", 1)
    assert body["key_state"] == "active"
    request = {"line_id": version.line_id, "note": "Back again."}
    done = client.post(f"{UPLOAD}/{body['id']}", json=request)
    assert done.status_code == 200, done.text
    assert done.json()["needs_decision"] is False
    assert [it["name"] for it in done.json()["datasets"]] == ["Sample: Claims questions, version 1"]
    back = client.get(f"{V}/{done.json()['version_id']}").json()
    assert (back["origin"], back["note"], back["status"]) == ("import", "Back again.", "candidate")
    assert {f["name"]: f["digest"] for f in back["files"]} == {
        f.name: f.digest for f in version.files
    }
    assert client.get(f"{UPLOAD}/{body['id']}").status_code == 404
    again = client.post(UPLOAD, files={"file": ("export.zip", answer.content)}).json()["id"]
    assert client.delete(f"{UPLOAD}/{again}").status_code == 204
    assert client.get(f"{UPLOAD}/{again}").status_code == 404


def test_a_file_that_is_no_export_is_refused_and_not_kept(client: TestClient) -> None:
    answer = client.post(UPLOAD, files={"file": ("photo.zip", b"not a zip file" * 1000)})
    assert (answer.status_code, answer.json()["code"]) == (422, "registry.not_an_export")
    assert list((host.workspace().temp / "imports").iterdir()) == []
    answer = client.post(UPLOAD, content=b"x", headers={"content-type": "application/zip"})
    assert answer.status_code == 422
    head = {"content-type": "multipart/form-data; boundary=b"}
    cut = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.zip"\r\n\r\nPK'
    answer = client.post(UPLOAD, content=cut, headers=head)
    assert "incomplete" in answer.json()["detail"]


# Lineage

TRACE = "/api/v1/registry/trace"


def test_from_a_version_to_the_text_of_one_passage(client: TestClient, version: Version) -> None:
    query = {"id": version.id, "direction": "backward", "only": "document", "limit": "5"}
    trace = client.get(TRACE, params=query).json()
    assert trace["root"]["label"] == "Sample: Claims triage, v1"
    assert {"kind": "document", "count": 12} in trace["groups"]
    assert (len(trace["nodes"]), trace["next_cursor"]) == (5, "5")
    assert trace["nodes"][0]["rows"] == 10
    curation = modules.get(Curation)
    assert isinstance(curation, FakeCuration)
    chunk = curation.list_chunks(ChunkFilter(project_id="sample-project")).items[0]
    passage = client.get(f"{TRACE}/passages/{chunk.id}").json()
    assert (passage["text"], passage["document_name"]) == (chunk.text, chunk.document_name)


def test_the_name_of_a_folder_can_be_in_the_address(client: TestClient, version: Version) -> None:
    back = {"id": version.id, "direction": "backward", "only": ["folder"]}
    [folder] = client.get(TRACE, params=back).json()["nodes"]
    forward = {"id": folder["id"], "kind": "folder", "direction": "forward", "only": ["version"]}
    assert [n["id"] for n in client.get(TRACE, params=forward).json()["nodes"]] == [version.id]


def test_an_object_without_links_is_a_clear_error(client: TestClient) -> None:
    answer = client.get(TRACE, params={"id": "nope", "direction": "forward"})
    assert (answer.status_code, answer.json()["code"]) == (404, "registry.trace_not_found")


def test_a_trace_is_exported_as_csv_and_json(client: TestClient, version: Version) -> None:
    query = {"id": version.id, "direction": "backward"}
    data = client.get(f"{TRACE}/export", params={**query, "format": "json"}).json()
    assert (data["format"], data["root"]["id"]) == ("nx.trace/v1", version.id)
    assert len(data["nodes"]) == sum(data["groups"].values()) > 200
    text = client.get(f"{TRACE}/export", params={**query, "format": "csv"}).text
    lines = list(csv.DictReader(text.splitlines()))
    assert [(n["kind"], n["id"]) for n in lines[1:]] == [
        (n["kind"], n["id"]) for n in data["nodes"]
    ]


def test_a_document_name_never_becomes_a_formula() -> None:
    root = TraceNode(kind=NodeKind.DOCUMENT, id="d", label="=HYPERLINK(1).pdf")
    trace = Trace(root=root, direction=Direction.FORWARD, groups=(), nodes=(), edges=())
    assert "'=HYPERLINK(1).pdf" in "".join(trace_csv(trace, []))


def test_the_check_of_the_links_is_kept(client: TestClient, version: Version) -> None:
    assert client.get("/api/v1/registry/links").json() is None
    report = client.post("/api/v1/registry/links/check").json()
    # The sample version names another digest than the sample dataset has.
    assert (
        "is not the content that Sample: Claims triage, v1 was trained on"
        in report["gaps"][0]["reason"]
    )
    assert client.get("/api/v1/registry/links").json() == report


# Decisions

GATES = "/api/v1/registry/gates"


def test_a_version_is_released_with_a_reason(client: TestClient, version: Version) -> None:
    evaluation = modules.get(Evaluation)
    assert isinstance(evaluation, FakeEvaluation)
    evaluation.set_gate(version.id, GateStatus.PASSED)
    gate = client.post(f"{V}/{version.id}/release").json()
    assert (gate["kind"], gate["state"], gate["problems"]) == ("promotion", "open", [])
    assert gate["title"] == "Release Sample: Claims triage, v1"
    assert gate["project_name"].startswith("Sample")
    assert [g["id"] for g in client.get(GATES, params={"state": "open"}).json()["items"]] == [
        gate["id"]
    ]
    answer = {"seen": gate["seen"], "approve": True, "reason": "Better on household claims."}
    changed = client.post(f"{GATES}/{gate['id']}/decision", json={**answer, "seen": "old"})
    assert (changed.status_code, changed.json()["code"]) == (409, "registry.gate_changed")
    done = client.post(f"{GATES}/{gate['id']}/decision", json=answer).json()
    assert (done["state"], done["decision"]["same_person"]) == ("approved", True)
    body = client.get(f"{V}/{version.id}").json()
    assert body["can_serve"] is True
    assert [d["reason"] for d in body["decisions"]] == ["Better on household claims."]
    again = client.post(f"{V}/{version.id}/release")
    assert (again.status_code, again.json()["code"]) == (422, "registry.gate_refused")
    end = f"/api/v1/registry/decisions/{body['decisions'][0]['id']}/end"
    assert client.post(end, json={"reason": "Wrong limits."}).json()["is_valid"] is False
    assert client.get(f"{V}/{version.id}").json()["can_serve"] is False


def test_an_override_has_a_name_and_an_end(client: TestClient, version: Version) -> None:
    gate = client.post(f"{V}/{version.id}/release").json()
    assert gate["problems"]
    address = f"{GATES}/{gate['id']}/decision"
    answer = {"seen": gate["seen"], "approve": True, "reason": "The old one is broken."}
    assert client.post(address, json=answer).status_code == 422
    for override in (
        {"approver_name": "Dana Sample"},
        {"approver_name": "Dana Sample", "ends_at": "2099-01-01T00:00:00Z"},
        {"approver_name": "", "ends_at": gate["override_ends_before"]},
    ):
        assert client.post(address, json={**answer, "override": override}).status_code == 422
    ends_at = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    override = {"approver_name": "Dana Sample", "ends_at": ends_at}
    done = client.post(address, json={**answer, "override": override}).json()
    assert done["decision"]["override_by"] == "Dana Sample"
    assert client.get(f"{V}/{version.id}").json()["can_serve"] is True


def test_a_question_is_withdrawn(client: TestClient, version: Version) -> None:
    gate = client.post(f"{V}/{version.id}/release").json()
    done = client.post(f"{GATES}/{gate['id']}/withdraw", json={"reason": "Not now."}).json()
    assert done["state"] == "withdrawn"
    assert client.get(f"{GATES}/{new_id()}").status_code == 404


def test_each_project_says_which_gates_are_on(client: TestClient, version: Version) -> None:
    address = f"/api/v1/registry/projects/{version.project_id}/gates"
    settings = client.get(address).json()
    assert {s["kind"]: s["is_used"] for s in settings} == {
        "source": True,
        "teacher": True,
        "dataset": True,
        "promotion": True,
        "routing": True,
        "refresh": False,
    }
    assert all(s["is_on"] for s in settings)
    assert client.put(f"{address}/source", json={"is_on": False}).status_code == 422
    off = client.put(f"{address}/source", json={"is_on": False, "reason": "Only my files."})
    assert (off.json()["is_on"], off.json()["reason"]) == (False, "Only my files.")


# Evidence packs


EVIDENCE = "/api/v1/registry/evidence"


def test_the_evidence_of_a_release_is_saved_and_checked(
    client: TestClient, version: Version
) -> None:
    address = f"{V}/{version.id}/evidence"
    assert client.get(address).json() == {"packs": [], "charts": []}
    chart = {
        "chart_id": "training-loss",
        "title": "Does it still learn?",
        "finding": "The loss is at its lowest.",
        "png_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n sample").decode(),
        "table_csv": "Step,Loss\r\n1,0.4\r\n",
    }
    attached = client.post(f"{V}/{version.id}/charts", json=chart)
    assert attached.status_code == 201
    pass_the_gate(version.id)

    body = client.get(address).json()
    assert [it["title"] for it in body["charts"]] == ["Does it still learn?"]
    [pack] = body["packs"]
    assert (pack["state"], pack["notes"]) == ("ok", [])
    file = client.get(f"{EVIDENCE}/{pack['id']}/file")
    assert file.headers["content-type"] == "application/zip"
    assert pack["file_name"] in file.headers["content-disposition"]
    signed = check_archive(file.content)
    assert signed is not None and signed.fingerprint == pack["fingerprint"]
    with zipfile.ZipFile(BytesIO(file.content)) as archive:
        assert "Does it still learn?" in archive.read("evidence.html").decode()

    none = client.get(f"{EVIDENCE}/{pack['id']}/notes")
    assert (none.status_code, none.json()["code"]) == (404, "registry.evidence_not_found")
    decision = f"/api/v1/registry/decisions/{pack['decision_id']}/end"
    assert client.post(decision, json={"reason": "Wrong limits."}).status_code == 200
    notes = client.get(f"{EVIDENCE}/{pack['id']}/notes")
    assert check_archive(notes.content) is not None

    removed = client.delete(f"/api/v1/registry/charts/{attached.json()['id']}")
    assert removed.status_code == 204
    assert client.get(address).json()["charts"] == []


def test_the_check_page_is_a_file_to_save(client: TestClient) -> None:
    page = client.get(f"{EVIDENCE}/check-page")
    assert "check-evidence.html" in page.headers["content-disposition"]
    assert page.text.startswith("<!doctype html>")


def test_a_chart_that_is_no_picture_is_refused(client: TestClient, version: Version) -> None:
    chart = {"chart_id": "x", "title": "x", "finding": "x", "png_base64": "", "table_csv": ""}
    refused = client.post(f"{V}/{version.id}/charts", json=chart)
    assert (refused.status_code, refused.json()["code"]) == (422, "registry.invalid_version")


# Cards (REG-10)


CARDS = "/api/v1/registry"


def test_a_card_over_the_routes(client: TestClient, version: Version) -> None:
    path = f"{V}/{version.id}/card"
    card = client.get(path).json()
    assert card["released"] == [] and card["texts_from"] is None
    body = {"purpose": "Sample: sorts claims.", "risk_class": "High"}
    changed = client.put(path, json=body)
    assert changed.status_code == 200, changed.text
    assert changed.json()["texts"] == {**body, "limits": None, "owner": "Sample Owner"}
    fields = {
        it["key"]: it for section in changed.json()["now"]["sections"] for it in section["fields"]
    }
    assert (fields["limits"]["value"], fields["limits"]["by_person"]) == (None, True)
    # Nothing but the four texts can be sent, so no number on a card is typed.
    assert client.put(path, json={**body, "scores": []}).status_code == 422

    for ending, kind in (
        ("html", "text/html"),
        ("md", "text/markdown"),
        ("json", "application/json"),
    ):
        file = client.get(f"{path}/file", params={"format": ending})
        assert file.headers["content-type"].startswith(kind)
        assert "model-card-sample-claims-triage-v1-" in file.headers["content-disposition"]
        assert "Sample: sorts claims." in file.text
    assert client.get(f"{V}/{new_id()}/card").status_code == 404
    assert client.get(f"{path}/file", params={"decision_id": new_id()}).status_code == 404


def test_the_card_of_a_dataset_over_the_routes(client: TestClient, version: Version) -> None:
    dataset_id = version.datasets[0].dataset_version_id
    path = f"{CARDS}/datasets/{dataset_id}/card"
    assert client.get(path).status_code == 200
    body = {"purpose": "Sample: training.", "owner": "Dana Sample"}
    assert client.put(path, json=body).json()["texts"]["owner"] == "Dana Sample"
    file = client.get(f"{path}/file", params={"format": "md"})
    assert "dataset-card-" in file.headers["content-disposition"]
    assert "Sample: training." in file.text
    assert client.get(f"{CARDS}/datasets/{new_id()}/card").status_code == 404


def test_the_list_of_all_models_over_the_routes(client: TestClient, version: Version) -> None:
    empty = client.get(f"{CARDS}/inventory").json()
    assert (empty["rows"], empty["not_filled_in"]) == ([], 0)
    found = client.get(f"{CARDS}/inventory", params={"also_never_live": True}).json()
    assert [it["version_id"] for it in found["rows"]] == [version.id]
    assert found["not_filled_in"] == 1
    file = client.get(f"{CARDS}/inventory/file", params={"also_never_live": True})
    [line] = csv.DictReader(StringIO(file.content.decode("utf-8-sig")))
    assert (line["Status"], line["Owner"], line["Last test"]) == (
        "Candidate",
        "Sample Owner",
        "Never tested",
    )
    data = client.get(f"{CARDS}/inventory/file", params={"format": "json"}).json()
    assert (data["format"], data["models"]) == ("nx.model-inventory/v1", [])


def test_an_own_template_over_the_routes(client: TestClient, version: Version) -> None:
    def new(kind: str, name: str, content: bytes) -> dict[str, Any]:
        body = {
            "kind": kind,
            "file_name": name,
            "content_base64": base64.b64encode(content).decode(),
        }
        answer = client.post(f"{CARDS}/card-templates", json=body)
        assert answer.status_code == 201, answer.text
        made: dict[str, Any] = answer.json()
        return made

    model = new("model", "Karte.txt", b"{{ Zweck }}: {{ Risk class }}")
    assert model["places"] == [
        {"place": "Zweck", "field": None},
        {"place": "Risk class", "field": "risk_class"},
    ]
    path = f"{CARDS}/card-templates/{model['id']}"
    matched = client.put(path, json={"places": [{"place": "Zweck", "field": "model_name"}]})
    assert matched.status_code == 200, matched.text
    file = client.get(f"{V}/{version.id}/card/file", params={"template_id": model["id"]})
    assert file.text == "Sample: Claims triage: Not filled in"
    assert ".txt" in file.headers["content-disposition"]

    columns = new("inventory", "list.csv", b"Owner,Cost centre")
    query = {"template_id": columns["id"], "also_never_live": True}
    text = client.get(f"{CARDS}/inventory/file", params=query).content.decode("utf-8-sig")
    assert text.splitlines() == ["Owner,Cost centre", "Sample Owner,"]
    # A template of a card does not fit the list.
    query["template_id"] = model["id"]
    assert client.get(f"{CARDS}/inventory/file", params=query).status_code == 422

    listed = client.get(f"{CARDS}/card-templates", params={"kind": "model"}).json()
    assert [it["id"] for it in listed["templates"]] == [model["id"]]
    assert {"key": "purpose", "label": "Purpose"} in listed["fields"]
    assert client.delete(path).status_code == 204
    assert client.put(path, json={"places": []}).status_code == 404
    wrong = {"kind": "model", "file_name": "a.md", "content_base64": "%%%"}
    assert client.post(f"{CARDS}/card-templates", json=wrong).status_code == 422
