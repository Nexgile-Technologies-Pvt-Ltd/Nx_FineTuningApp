"""Training pairs of a document that is gone, left out or changed get a flag (SRC-5, SRC-9).

`sources` and `datasets` are both real here. The pairs are made up.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.datasets import (
    Citation,
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
)
from nx_engine.core import jobs, registry
from nx_engine.core.settings import Settings

PROJECT = "01900000-0000-7000-8000-0000000000aa"
BASE = "/api/v1/sources"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """`datasets` is still off in the app."""
    return replace(settings, enable_modules=settings.enable_modules | {"datasets"})


def _sync(client: TestClient, source_id: str) -> None:
    jobs.wait(client.post(f"{BASE}/connections/{source_id}/syncs").json()["job_id"])
    for job in client.get("/api/v1/core/jobs", params={"state": "active"}).json()["items"]:
        jobs.wait(job["id"])


def _pair(document: dict[str, str]) -> NewRow:
    return NewRow(
        kind=RowKind.CHAT,
        messages=(Message(role="user", content="What?"), Message(role="assistant", content="It.")),
        origin=RowOrigin.PERSON,
        citations=(
            Citation(
                chunk_id=f"chunk-{document['id']}",
                chunk_digest="0" * 64,
                document_id=document["id"],
                document_name=document["name"],
                document_version=str(document["version"]),
                document_digest=document["digest"],
                folder=document["folder"],
            ),
        ),
    )


def test_pairs_follow_their_documents(client: TestClient, tmp_path: Path) -> None:
    folder = tmp_path / "Shared"
    folder.mkdir()
    for name in ("deleted", "excluded", "corrected", "same"):
        (folder / f"{name}.txt").write_text(f"Made-up text, {name}.")
    body = {
        "project_id": PROJECT,
        "name": "Shared",
        "kind": "local_folder",
        "settings": {"folder": str(folder)},
    }
    source_id = client.post(f"{BASE}/connections", json=body).json()["id"]
    _sync(client, source_id)
    listed = client.get(f"{BASE}/documents", params={"project_id": PROJECT}).json()["items"]
    documents = {item["name"].removesuffix(".txt"): item for item in listed}
    assert len(documents) == 4

    datasets = registry.get(Datasets)
    version_id = datasets.create_draft(project_id=PROJECT, name="Made up").id
    datasets.add_rows(version_id, [_pair(document) for document in documents.values()])

    def flags() -> dict[str, str | None]:
        rows = client.get(f"/api/v1/datasets/versions/{version_id}/rows").json()["items"]
        return {row["source"].removesuffix(".txt"): row["flag"] for row in rows}

    assert set(flags().values()) == {None}

    (folder / "deleted.txt").unlink()
    _sync(client, source_id)

    def place(name: str) -> str:
        return f"{BASE}/documents/{documents[name]['id']}"

    reason = {"reason": "Not ours."}
    assert client.post(f"{place('excluded')}/exclude", json=reason).status_code == 200
    text = client.get(f"{place('corrected')}/text").json()
    correction = {
        "text_id": client.get(f"{place('corrected')}/review").json()["text_id"],
        "texts": [{"passage_id": text["passages"][0]["id"], "text": "Another text."}],
    }
    assert client.post(f"{place('corrected')}/correct", json=correction).status_code == 200
    assert flags() == {
        "deleted": "deleted",
        "excluded": "excluded",
        "corrected": "changed",
        "same": None,
    }

    # Nothing was removed, and a flag goes when its reason goes.
    (folder / "deleted.txt").write_text("Made-up text, deleted.")
    client.post(f"{place('excluded')}/include")
    _sync(client, source_id)
    assert flags() == {"deleted": None, "excluded": None, "corrected": "changed", "same": None}
