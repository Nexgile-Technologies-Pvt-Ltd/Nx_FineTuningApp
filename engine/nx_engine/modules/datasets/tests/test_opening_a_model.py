"""A model does not open for people who may not see what it learned from, with the real `registry` (DAT-12).

All people, groups and texts are made up.
"""

from __future__ import annotations

import io
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import (
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
)
from nx_engine.contracts.registry import (
    AudienceNotAllowedError,
    DatasetRef,
    LoadPurpose,
    NotReleasedError,
    Registry,
    Version,
)
from nx_engine.core import artifacts, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.registry import sample_new_version

COMPANY = {"kind": "company", "name": "Everybody at the company", "login": None}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """With the real `projects` and `registry`, which other tests replace with their stand-ins."""
    return replace(settings, disable_modules=frozenset({"monitoring"}))


@pytest.fixture
def api(client: TestClient) -> TestClient:
    assert {registry.current().source(it) for it in ("datasets", "registry", "projects")} == {
        "real"
    }
    return client


def ok(answer: Any) -> Any:
    assert answer.status_code in (200, 201), answer.text
    return answer.json()


@pytest.fixture
def model(api: TestClient) -> Version:
    """A version that learned from a row of which nobody knows the document."""
    project = ok(
        api.post(
            "/api/v1/projects",
            json={"name": "SAMPLE", "business_unit": "SAMPLE unit", "owner_name": "Sample Owner"},
        )
    )
    line = ok(
        api.post(
            f"/api/v1/projects/{project['id']}/lines",
            json={
                "name": "SAMPLE line",
                "task_description": "Answers questions about the rules",
                "owner_name": "Sample Owner",
            },
        )
    )
    datasets = registry.get(Datasets)
    draft = datasets.create_draft(project_id=project["id"], line_id=line["id"], name="SAMPLE rows")
    said = (
        Message(role="user", content="How long is the cover?"),
        Message(role="assistant", content="Ten days."),
    )
    datasets.add_rows(draft.id, [NewRow(kind=RowKind.CHAT, messages=said, origin=RowOrigin.IMPORT)])
    frozen = datasets.freeze(draft.id)
    new = sample_new_version(line_id=line["id"])
    files = []
    for file in new.files:
        content = f"SAMPLE {file.name}".encode()
        digest = artifacts.put(io.BytesIO(content), "weights")
        files.append(replace(file, digest=digest, size_bytes=len(content)))
    new = replace(
        new,
        files=files,
        datasets=(DatasetRef(dataset_version_id=frozen.id, digest=frozen.digest or ""),),
    )
    return registry.get(Registry).register(new)


def opens(model: Version) -> None:
    """What `serving` asks before a model answers real users."""
    registry.get(Registry).check_load(
        model.id, LoadPurpose.PRODUCTION, base_digest=model.base.digest
    )


def test_a_model_opens_for_a_wider_group_only_after_a_person_allowed_it(
    api: TestClient, model: Version
) -> None:
    callers = f"/api/v1/datasets/lines/{model.line_id}/callers"
    (learned_from,) = model.datasets
    version = f"/api/v1/datasets/versions/{learned_from.dataset_version_id}/audience"
    ok(api.put(callers, json={"parties": [COMPANY]}))
    with pytest.raises(AudienceNotAllowedError, match="Everybody at the company can ask"):
        opens(model)
    refused = registry.get(Registry).can_serve(model.id)
    assert any("Everybody at the company can ask" in it for it in refused.reasons)

    body = {"line_id": model.line_id, "reason": "SAMPLE: the rule is on the website"}
    assert ok(api.post(f"{version}/overrides", json=body))["allowed"]
    # The next thing that is missing is a release, and no word about who can ask.
    with pytest.raises(NotReleasedError):
        opens(model)
    after = registry.get(Registry).can_serve(model.id)
    assert not any("can ask the model" in it for it in after.reasons)

    # The decision has a person, a reason and an entry in the activity log.
    (kept,) = ok(api.get(callers))["overrides"]
    assert kept["reason"] == body["reason"] and kept["made_by"]
    entries = ok(api.get("/api/v1/security/activity", params={"limit": 50}))["items"]
    assert "datasets.audience_overridden" in {entry["action"] for entry in entries}

    # Somebody takes it back, and the model does not open again.
    ok(api.post(f"/api/v1/datasets/audience/overrides/{kept['id']}/end"))
    with pytest.raises(AudienceNotAllowedError):
        opens(model)
