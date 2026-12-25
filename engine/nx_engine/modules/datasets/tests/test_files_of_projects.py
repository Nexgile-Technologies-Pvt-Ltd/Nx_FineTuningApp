"""On a team server, the files of each project lie apart (NFR-4). All texts are made up."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import ExportFormat
from nx_engine.core import artifacts, host
from nx_engine.core.artifacts import FolderStore, Store
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import PROJECT, chat

OTHER = "01900000-0000-7000-8000-000000000002"
API = "/api/v1/datasets"


@pytest.fixture
def files(world: World) -> Store:
    """The store of a team server, in the folder of this workspace."""
    here = host.workspace()
    store = FolderStore(here.artifacts)
    artifacts.open_store(store, here.temp / "incoming", is_separate=True)
    return store


def names(store: Store) -> set[str]:
    return {name for name, _ in store.listed()}


def frozen(world: World, project_id: str) -> str:
    version = world.service.create_draft(project_id=project_id, name="SAMPLE").id
    world.service.add_rows(version, [chat("Who files a claim?")])
    world.freeze(version)
    return version


def test_two_projects_never_share_an_exported_file(world: World, files: Store) -> None:
    mine, theirs = frozen(world, PROJECT), frozen(world, OTHER)
    (file,) = world.service.export(mine, ExportFormat.CHAT).files
    (same,) = world.service.export(theirs, ExportFormat.CHAT).files
    assert file.digest == same.digest
    assert names(files) == {f"{PROJECT}/{file.digest}", f"{OTHER}/{file.digest}"}

    world.service.delete_version(mine)
    assert names(files) == {f"{OTHER}/{file.digest}"}
    with world.service.open_export(file.digest, project_id=OTHER) as opened:
        assert b"Who files a claim?" in opened.read()
    package = world.service.package(theirs, ExportFormat.CHAT)
    assert f"{OTHER}/{package.digest}" in names(files)


def test_an_upload_belongs_to_the_project_of_its_draft(
    world: World, files: Store, client: TestClient
) -> None:
    draft = world.service.create_draft(project_id=PROJECT, name="SAMPLE").id
    data = json.dumps({"question": "How long?", "answer": "Ten days."}).encode()
    stored = client.post(f"{API}/versions/{draft}/files", params={"name": "a.jsonl"}, content=data)
    assert stored.status_code == 201, stored.text
    digest = stored.json()["digest"]
    assert names(files) == {f"{PROJECT}/{digest}"}
    asked = {"settings": {}, "project_id": PROJECT}
    look = client.post(f"{API}/files/{digest}/preview", json=asked).json()
    assert look["looked_at"] == 1
    # An upload is no export, also for whoever names the project.
    path = f"{API}/exports/{digest}"
    assert client.get(path, params={"project_id": PROJECT}).status_code == 404
