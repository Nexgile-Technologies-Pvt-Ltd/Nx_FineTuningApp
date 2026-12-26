"""The routes for copies at other places, with the real jobs. The place is the small stand-in for
a cluster, whose pods run the real programs of the app."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.registry import FileRole, Version
from nx_engine.contracts.serving import PlaceKind
from nx_engine.core import jobs
from nx_engine.fakes.registry import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID

from .little_cluster import LittleCluster
from .support import eventually, weights
from .test_chats import BASE, Desk, at_the_desk
from .test_outside import MODEL, TOKENIZER

API = "https://cluster.example:6443"
SETTINGS = {
    "kind": "kubernetes",
    "api": API,
    "namespace": "models",
    "region": "own-data-centre",
}
BODY = {"name": "Our cluster", "settings": SETTINGS, "secret": "made-up-token"}
UNKNOWN = "01900000-0000-7000-8000-0000000000ff"


class Office(Desk):
    def set_up(self, cluster: LittleCluster) -> None:
        self.cluster = self.compute.clusters[API] = cluster
        (self.base.folder / "config.json").write_text(json.dumps(MODEL))
        (self.base.folder / "tokenizer_config.json").write_text(json.dumps(TOKENIZER))
        self.catalogue.put_local_files(BASE, self.base.folder)

    def released(self, says: str = "I am tuned") -> Version:
        version = self.version(says)
        self.versions.allow(version.id)
        return version

    def add_place(self) -> Any:
        return self.call("POST", "/places", 201, json=BODY)

    def job(self, job_id: str) -> jobs.Job:
        eventually(lambda: jobs.get(job_id).state not in jobs.ACTIVE, 60)
        return jobs.get(job_id)

    def copies(self, query: str = "") -> Any:
        return self.call("GET", f"/outside{query}")["items"]

    def send(self, version: Version, place: Any) -> Any:
        """And wait until it answers there."""
        body = {"place_id": place["id"], "cost_is_fine": True}
        copy_id = self.call("POST", f"/versions/{version.id}/outside", 202, json=body)["copy_id"]
        [copy] = [it for it in self.copies() if it["id"] == copy_id]
        assert copy["state"] == "sending" and copy["job_id"]
        assert self.job(copy["job_id"]).state is jobs.JobState.SUCCEEDED, self.job(copy["job_id"])
        [copy] = [it for it in self.copies() if it["id"] == copy_id]
        return copy

    def work(self, copy: Any, action: str) -> jobs.Job:
        return self.job(self.call("POST", f"/outside/{copy['id']}/{action}", 202)["job_id"])


@pytest.fixture
def office(client: TestClient, tmp_path: Path) -> Iterator[Office]:
    cluster = LittleCluster(tmp_path / "cluster")
    for desk in at_the_desk(client, tmp_path):
        desk.__class__ = Office
        assert isinstance(desk, Office)
        desk.set_up(cluster)
        yield desk
    cluster.end()


def test_a_place_from_the_first_look_to_its_end(office: Office) -> None:
    needs = office.call("POST", "/places/needs", json=SETTINGS)
    assert {(it["host"], it["port"]) for it in needs["addresses"]} == {("cluster.example", 6443)}
    [document] = needs["documents"]
    assert "kind: RoleBinding" in document["text"] and "namespace: models" in document["text"]

    place = office.add_place()
    assert "made-up-token" not in json.dumps(place)
    assert (place["kind"], place["copies"]) == (PlaceKind.KUBERNETES, 0)
    assert office.call("GET", "/places")["items"] == [
        {key: place[key] for key in ("id", "name", "kind", "region", "gpu", "copies")}
    ]
    path = f"/places/{place['id']}"
    assert office.call("GET", path) == place
    assert office.call("POST", f"{path}/try") == {"missing_rights": []}
    office.cluster.denied = {"create pods"}
    assert office.call("POST", f"{path}/try") == {"missing_rights": ["create pods"]}

    changed = office.call("PUT", path, json=BODY | {"name": "New name", "secret": None})
    assert changed["name"] == "New name"
    office.call("DELETE", path, 204)
    office.call("GET", path, 404)
    office.call("POST", "/places", 422, json=BODY | {"settings": {**SETTINGS, "api": "http://x"}})


def test_a_copy_from_the_forecast_to_its_end(office: Office) -> None:
    version, place = office.released(), office.add_place()
    path = f"/versions/{version.id}"
    forecast = office.call("GET", f"{path}/places/{place['id']}")
    assert forecast["can_send"] and forecast["size_bytes"] > 0
    assert forecast["hourly_micros"] is None and forecast["price_unknown_because"]
    refused = office.call("POST", f"{path}/outside", 409, json={"place_id": place["id"]})
    assert refused["code"] == "serving.cost_unknown"

    copy = office.send(version, place)
    assert (copy["state"], copy["answers"], copy["job_id"]) == ("ready", True, None)
    assert (copy["line_id"], copy["project_id"]) == (SAMPLE_LINE_ID, SAMPLE_PROJECT_ID)
    assert not copy["cost_is_known"]
    assert len(copy["digest"]) == 64 and {len(it["sha256"]) for it in copy["files"]} == {64}
    assert any(it.startswith("deployment: ") for it in copy["things"])
    [listed] = office.service.outside_copies(line_id=SAMPLE_LINE_ID)
    answer = httpx.post(
        f"{listed.endpoint.base_url}/chat/completions",
        json={"messages": [{"role": "user", "content": "Who are you?"}]},
        headers={"Authorization": f"Bearer {listed.endpoint.api_key}"},
        trust_env=False,
    )
    assert answer.json()["choices"][0]["message"]["content"] == "I am tuned"
    shown = office.call("GET", f"/lines/{SAMPLE_LINE_ID}/figures")
    assert shown["versions"] == []  # Nobody asked it on this computer.
    [there] = shown["copies"]
    assert (there["copy_id"], there["version_id"]) == (copy["id"], version.id)
    assert (there["place_name"], there["region"]) == (place["name"], place["region"])
    assert not there["is_live"] and there["gpu_use_percent"] is None
    assert office.copies(f"?version_id={version.id}&project_id={SAMPLE_PROJECT_ID}") == [copy]
    assert office.copies(f"?version_id={UNKNOWN}") == []
    office.call("DELETE", f"/places/{place['id']}", 409)  # A copy is there.

    # Somebody changes it there. The check finds it, and it does not answer any more.
    [folder] = office.cluster.folder.glob("disk-*")
    [weights_there] = (folder / "nx-adapter").glob("*.safetensors")
    weights_there.write_bytes(weights("I am evil"))
    assert office.work(copy, "check").state is jobs.JobState.SUCCEEDED
    [copy] = office.copies()
    assert not copy["answers"] and copy["closed_because"] and len(copy["differences"]) == 1
    assert office.service.outside_copies()[0].endpoint.state == "stopped"

    # One permission is gone. The app says what it had to leave.
    office.cluster.denied = {"delete secrets"}
    office.work(copy, "remove")
    [copy] = office.copies()
    assert copy["state"] == "left" and "secret" in copy["left"][0]
    office.call("DELETE", f"/outside/{copy['id']}", 204)
    [copy] = office.copies()
    assert copy["state"] == "removed" and copy["left"]
    actions = office.security.audit.actions()
    for action in ("place_added", "outside_sent", "outside_checked", "outside_removed"):
        assert f"serving.{action}" in actions
    office.call("DELETE", f"/places/{place['id']}", 204)


def test_a_cancelled_job_can_go_on_later(office: Office) -> None:
    version, place = office.released(), office.add_place()
    office.cluster.has_no_room = True
    body = {"place_id": place["id"], "cost_is_fine": True}
    office.call("POST", f"/versions/{version.id}/outside", 202, json=body)
    [copy] = office.copies()

    def waits() -> bool:
        return "Insufficient" in (jobs.get(copy["job_id"]).note or "")

    eventually(waits, 30)
    jobs.cancel(copy["job_id"])
    assert office.job(copy["job_id"]).state is jobs.JobState.CANCELLED
    eventually(lambda: office.copies()[0]["state"] == "failed", 30)
    [copy] = office.copies()
    assert copy["job_id"] is None and not copy["answers"]

    office.cluster.has_no_room = False
    assert office.work(copy, "again").state is jobs.JobState.SUCCEEDED
    assert office.copies()[0]["answers"]


def test_what_cannot_be_sent_is_refused(office: Office) -> None:
    version, place = office.version(), office.add_place()
    path = f"/versions/{version.id}"
    forecast = office.call("GET", f"{path}/places/{place['id']}")
    assert not forecast["can_send"]
    assert all(it["problem"] and it["next_step"] for it in forecast["findings"])
    body = {"place_id": place["id"], "cost_is_fine": True}
    office.call("POST", f"{path}/outside", 409, json=body)
    office.call("POST", f"{path}/outside", 404, json=body | {"place_id": UNKNOWN})
    office.call("POST", f"/versions/{UNKNOWN}/outside", 404, json=body)
    for method, action in (("POST", "/check"), ("POST", "/remove"), ("DELETE", "")):
        office.call(method, f"/outside/{UNKNOWN}{action}", 404)
    office.call("POST", f"/outside/{UNKNOWN}/other", 422)
    assert office.copies() == []


def test_a_type_that_the_place_does_not_support(office: Office) -> None:
    config = json.dumps(MODEL | {"architectures": ["MadeUpForCausalLM"]}).encode()
    files = (
        office.file("model.safetensors", weights("Whole"), FileRole.WEIGHTS),
        office.file("config.json", config, FileRole.CONFIG),
    )
    version, place = office.register("whole", files), office.add_place()
    office.versions.allow(version.id)
    forecast = office.call("GET", f"/versions/{version.id}/places/{place['id']}")
    [finding] = forecast["findings"]
    assert not forecast["can_send"] and finding["stops"]
    assert "MadeUpForCausalLM" in finding["problem"]
    assert finding["link"].startswith("https://")
