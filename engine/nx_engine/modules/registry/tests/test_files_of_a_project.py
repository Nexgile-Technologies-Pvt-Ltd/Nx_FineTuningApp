"""On a team server the files of a version lie with its project: in a folder of their own, under a
key of their own (NFR-4). The upload of an export never waits readable (E20.2)."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import replace
from io import BytesIO
from typing import BinaryIO

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.registry import Registry, Version
from nx_engine.core import artifacts, host
from nx_engine.core import registry as modules
from nx_engine.fakes.registry import SAMPLE_LINE_ID, SAMPLE_PROJECT_ID, sample_new_version
from nx_engine.modules.registry.service import RegistryService

from .test_api import UPLOAD, V, pass_the_gate, with_files
from .test_packs import PNG

OTHER_PROJECT_ID = "01900000-0000-7000-8000-000000000002"
OTHER_LINE_ID = "01900000-0000-7000-8000-000000000021"


class MadeUpCipher:
    """Turns every bit around, and puts the project and the name before it. A reader with another
    project or another name is refused, as with the real one."""

    class _Writer(BytesIO):
        def __init__(self, target: BinaryIO, mark: str) -> None:
            super().__init__()
            self._target, self._mark = target, mark

        def finish(self, name: str) -> None:
            self._target.write(_turned(f"{self._mark}|{name}|".encode() + self.getvalue()))

    def __init__(self, mark: str = "everybody") -> None:
        self._mark = mark

    def writer(self, target: BinaryIO) -> _Writer:
        return self._Writer(target, self._mark)

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        with source:
            content = _turned(source.read())
        start = f"{self._mark}|{name}|".encode()
        if not content.startswith(start):
            raise ValueError("This is not the file.")
        return BytesIO(content.removeprefix(start))

    def for_project(self, project_id: str) -> MadeUpCipher:
        return MadeUpCipher(project_id)


def _turned(data: bytes) -> bytes:
    return bytes(255 - byte for byte in data)


@pytest.fixture
def store(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> artifacts.FolderStore:
    """The files as on a team server."""
    workspace = host.workspace()
    store = artifacts.FolderStore(workspace.folder / "files of the server")
    artifacts.open_store(store, workspace.temp / "incoming", is_separate=True)
    monkeypatch.setattr(artifacts, "_cipher", MadeUpCipher())
    return store


@pytest.fixture
def service(store: artifacts.FolderStore) -> RegistryService:
    found = modules.get(Registry)
    assert isinstance(found, RegistryService)
    return found


def trained(service: RegistryService, line_id: str, project_id: str, run: str = "run-1") -> Version:
    """The job of a training stores the files for its project."""
    with artifacts.working_for(project_id):
        new = with_files(sample_new_version(run, line_id))
    return service.register(new)


def folders(store: artifacts.FolderStore) -> set[str]:
    return {artifacts.read_name(name)[1] for name, _ in store.listed()}


def exported(client: TestClient, version: Version) -> bytes:
    made = client.post(f"{V}/{version.id}/export", json={})
    assert made.status_code == 201, made.text
    sent = client.get(f"/api/v1/registry/exports/{made.json()['id']}/file")
    assert sent.status_code == 200
    return sent.content


def test_everything_that_the_registry_keeps_lies_with_the_project(
    client: TestClient, service: RegistryService, store: artifacts.FolderStore
) -> None:
    version = trained(service, SAMPLE_LINE_ID, SAMPLE_PROJECT_ID)
    chart = {
        "chart_id": "loss",
        "title": "Sample: loss",
        "finding": "It went down.",
        "png_base64": base64.b64encode(PNG).decode(),
        "table_csv": "Step,Loss\r\n1,2\r\n",
    }
    assert client.post(f"{V}/{version.id}/charts", json=chart).status_code == 201
    pass_the_gate(version.id)
    data = exported(client, version)
    assert folders(store) == {SAMPLE_PROJECT_ID}
    [pack] = client.get(f"{V}/{version.id}/evidence").json()["packs"]
    assert pack["state"] == "ok"
    assert client.get(f"/api/v1/registry/evidence/{pack['id']}/file").status_code == 200

    # The same files come in for another project, which gets files of its own.
    received = client.post(UPLOAD, files={"file": ("export.zip", data)}).json()
    request = {"line_id": OTHER_LINE_ID, "note": "From the other team.", "with_datasets": False}
    done = client.post(f"{UPLOAD}/{received['id']}", json=request)
    assert done.status_code == 200, done.text
    assert folders(store) == {SAMPLE_PROJECT_ID, OTHER_PROJECT_ID}
    back = service.check_files(done.json()["version_id"])
    assert (back.project_id, back.health) == (OTHER_PROJECT_ID, "ok")
    for file in back.files:
        name = artifacts.name_of(file.digest, OTHER_PROJECT_ID)
        assert store.path(name).read_bytes().startswith(_turned(OTHER_PROJECT_ID.encode()))


def test_what_happens_to_the_files_of_one_project_never_touches_another(
    service: RegistryService, store: artifacts.FolderStore
) -> None:
    ours = trained(service, SAMPLE_LINE_ID, SAMPLE_PROJECT_ID)
    theirs = trained(service, OTHER_LINE_ID, OTHER_PROJECT_ID, "run-2")
    same = theirs.files[0]
    with artifacts.open(same.digest, project_id=OTHER_PROJECT_ID) as file:
        artifacts.put(file, "weights", project_id=SAMPLE_PROJECT_ID)
    new = replace(sample_new_version("run-3", SAMPLE_LINE_ID), files=theirs.files[:1])
    twin = service.register(new)

    damaged = store.path(artifacts.name_of(same.digest, OTHER_PROJECT_ID))
    damaged.write_bytes(b"somebody wrote here")
    assert service.check_files(theirs.id).health == "damaged"
    assert service.check_files(twin.id).health == "ok"

    service.delete_files(theirs.id, reason="It is damaged.")
    assert not damaged.exists()
    assert store.path(artifacts.name_of(same.digest, SAMPLE_PROJECT_ID)).exists()
    assert service.check_files(twin.id).health == "ok"
    assert service.check_files(ours.id).health == "ok"


def test_an_upload_waits_encrypted_and_a_changed_one_is_refused(
    client: TestClient, service: RegistryService
) -> None:
    data = exported(client, trained(service, SAMPLE_LINE_ID, SAMPLE_PROJECT_ID))
    received = client.post(UPLOAD, files={"file": ("export.zip", data)})
    assert received.status_code == 201, received.text
    [waiting] = (host.workspace().temp / "imports").iterdir()
    assert b"export.json" in data
    assert b"export.json" not in waiting.read_bytes()
    assert received.json()["size_bytes"] == len(data)
    address = f"{UPLOAD}/{received.json()['id']}"
    assert client.get(address).status_code == 200

    waiting.write_bytes(data)  # in the place of the encrypted one
    refused = client.get(address)
    assert (refused.status_code, refused.json()["code"]) == (422, "registry.not_an_export")
    assert not waiting.exists()


def test_a_chart_that_goes_lets_go_of_its_picture(
    client: TestClient, service: RegistryService
) -> None:
    version = trained(service, SAMPLE_LINE_ID, SAMPLE_PROJECT_ID)
    chart = {"chart_id": "loss", "title": "Loss", "finding": "Down.", "table_csv": "a\r\n1\r\n"}
    chart["png_base64"] = base64.b64encode(PNG).decode()
    address = f"{V}/{version.id}/charts"
    first = client.post(address, json=chart).json()["id"]
    second = client.post(address, json=chart).json()["id"]
    assert first != second
    digest = hashlib.sha256(PNG).hexdigest()
    assert [it.object_id for it in artifacts.users(digest, project_id=SAMPLE_PROJECT_ID)] == [
        second
    ]
    assert client.delete(f"/api/v1/registry/charts/{second}").status_code == 204
    assert artifacts.users(digest, project_id=SAMPLE_PROJECT_ID) == ()
