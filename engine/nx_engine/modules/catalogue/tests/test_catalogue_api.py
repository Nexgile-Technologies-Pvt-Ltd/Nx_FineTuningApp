"""The routes: lists with filters, rules with their preview, and approvals."""

from __future__ import annotations

import base64
import hashlib
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.compute import Compute, FitResult
from nx_engine.core import artifacts, registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.compute import FakeCompute

from .support import CLAUDE, MISTRAL_MEDIUM, OPEN, SAMPLE_PROJECT_ID, SMALL

API = "/api/v1/catalogue"


def models(client: TestClient, **params: Any) -> list[str]:
    answer = client.get(f"{API}/models", params=params)
    assert answer.status_code == 200, answer.text
    return [item["id"] for item in answer.json()["items"]]


def test_the_list_shows_the_facts_and_the_date_of_the_file(client: TestClient) -> None:
    answer = client.get(f"{API}/models").json()
    assert answer["released_on"] == "2026-12-25"
    assert answer["blocked_count"] == 1
    row = next(item for item in answer["items"] if item["id"] == OPEN)
    assert row["licence"] == "Apache-2.0"
    assert row["origin_country"] == "US"
    assert row["parameters"] == 29276770304
    assert row["runs_here"]["reason"]


def test_filters(client: TestClient) -> None:
    everything = models(client)
    assert MISTRAL_MEDIUM not in everything
    assert MISTRAL_MEDIUM in models(client, include_blocked=True)
    small = models(client, max_parameters=5_000_000_000)
    assert SMALL in small
    assert OPEN not in small
    assert CLAUDE not in small, "an unknown size does not match a filter on size"
    assert "phi-4" in models(client, licence="MIT")
    assert OPEN not in models(client, licence="MIT")
    assert set(models(client, licence=["MIT", "Apache-2.0"])) > set(models(client, licence="MIT"))
    assert models(client, origin="CN")
    assert OPEN not in models(client, origin="CN")
    assert models(client, use="embedding") == ["qwen3-embedding-0.6b"]
    assert models(client, text="opus") == [CLAUDE]


@pytest.mark.parametrize(
    ("fit", "result", "listed"),
    [
        (FitResult.FITS, "yes", True),
        (FitResult.MAY_NOT_FIT, "perhaps", True),
        (FitResult.DOES_NOT_FIT, "no", False),
        (FitResult.UNKNOWN, "unknown", False),
    ],
)
def test_runs_on_this_computer(
    client: TestClient, fit: FitResult, result: str, listed: bool
) -> None:
    compute = FakeCompute()
    compute.forced_fit = fit
    registry.current().provide(Compute, compute)
    assert (SMALL in models(client, runs_on_this_computer=True)) is listed
    assert CLAUDE not in models(client, runs_on_this_computer=True)
    details = client.get(f"{API}/models/{SMALL}").json()
    assert details["runs_here"]["result"] == result


def test_details_show_every_fact_with_its_source(client: TestClient) -> None:
    details = client.get(f"{API}/models/{OPEN}").json()
    for name in ("parameters", "context_length", "download_bytes", "publisher"):
        assert details[name]["source_url"].startswith("https://")
        assert details[name]["read_on"] == "2026-12-25"
    assert [item["purpose"] for item in details["decisions"]] == [
        "base",
        "teacher",
        "judge_shaping",
        "judge_reporting",
    ]
    assert all("not legal advice" in item["note"] for item in details["decisions"])


def test_an_unknown_model_gives_an_error_with_a_next_step(client: TestClient) -> None:
    answer = client.get(f"{API}/models/no-such-model")
    assert answer.status_code == 404
    assert answer.json()["code"] == "catalogue.unknown_model"
    assert answer.json()["next_step"]


def test_rules_from_preview_to_removal(client: TestClient) -> None:
    rule = {
        "effect": "block",
        "field": "origin",
        "value": "CN",
        "reason": "A sample reason.",
        "scope": {"kind": "project", "id": SAMPLE_PROJECT_ID},
    }
    assert client.post(f"{API}/rules/preview", json=rule).json()["affected"] == []
    assert models(client, origin="CN", project_id=SAMPLE_PROJECT_ID)
    saved = client.post(f"{API}/rules", json=rule)
    assert saved.status_code == 201
    assert models(client, origin="CN", project_id=SAMPLE_PROJECT_ID) == []
    assert models(client, origin="CN"), "the rule covers one project only"
    listed = client.get(f"{API}/rules").json()
    assert [item["built_in"] for item in listed] == [True, False]
    rule_id = saved.json()["rule"]["id"]
    assert client.delete(f"{API}/rules/{rule_id}").status_code == 200
    assert models(client, origin="CN", project_id=SAMPLE_PROJECT_ID)


def test_a_default_rule_can_be_lifted_and_restored(client: TestClient) -> None:
    (rule,) = client.get(f"{API}/rules").json()
    client.delete(f"{API}/rules/{rule['id']}")
    (lifted,) = client.get(f"{API}/rules").json()
    assert lifted["lifted"] is True
    assert MISTRAL_MEDIUM in models(client)
    details = client.get(f"{API}/models/{MISTRAL_MEDIUM}").json()
    condition = details["decisions"][0]["unconfirmed_conditions"][0]["id"]
    done = client.post(f"{API}/models/{MISTRAL_MEDIUM}/conditions/{condition}/confirm")
    assert done.status_code == 204
    details = client.get(f"{API}/models/{MISTRAL_MEDIUM}").json()
    assert details["decisions"][0]["allowed"] is True
    client.post(f"{API}/rules/{rule['id']}/restore")
    assert MISTRAL_MEDIUM not in models(client)


DOCUMENT = b"Sample. This text is made up."


def _approval(**changes: Any) -> dict[str, Any]:
    today = utc_now().date()
    return {
        "model_id": CLAUDE,
        "scope": {"kind": "workspace"},
        "document_name": "sample-approval.pdf",
        "document_base64": base64.b64encode(DOCUMENT).decode(),
        "approved_by": "Sample Counsel",
        "confirmed_by": "Sample Admin",
        "starts_on": today.isoformat(),
        "ends_on": (today + timedelta(days=30)).isoformat(),
        **changes,
    }


def test_attaching_an_approval_asks_for_a_confirmation(client: TestClient) -> None:
    refused = client.post(f"{API}/approvals", json=_approval())
    assert refused.status_code == 422
    assert refused.json()["code"] == "catalogue.approval_confirmation_needed"
    statement = client.post(f"{API}/approvals/statement", json=_approval()).json()["text"]
    saved = client.post(f"{API}/approvals", json=_approval(confirmed_statement=statement))
    assert saved.status_code == 201, saved.text
    check = {"model_id": CLAUDE, "purpose": "teacher"}
    assert client.post(f"{API}/check", json=check).json()["allowed"] is True
    details = client.get(f"{API}/models/{CLAUDE}").json()
    assert details["approvals"][0]["approved_by"] == "Sample Counsel"
    digest = hashlib.sha256(DOCUMENT).hexdigest()
    with artifacts.open(digest) as document:
        assert document.read() == DOCUMENT
    assert [use.object_id for use in artifacts.users(digest)] == [saved.json()["id"]]
    url = f"{API}/approvals/{saved.json()['id']}/revoke"
    assert client.post(url, json={"reason": "A sample reason."}).json()["revoked_at"]
    assert client.post(f"{API}/check", json=check).json()["code"] == "approval_ended"


def test_a_broken_document_is_refused(client: TestClient) -> None:
    answer = client.post(f"{API}/approvals", json=_approval(document_base64="%%%"))
    assert answer.json()["code"] == "catalogue.approval_not_valid"


def test_a_project_scope_needs_a_project(client: TestClient) -> None:
    answer = client.post(f"{API}/approvals", json=_approval(scope={"kind": "project"}))
    assert answer.status_code == 422
    assert answer.json()["next_step"]


def test_asking_from_a_screen_notes_no_use(client: TestClient) -> None:
    from nx_engine.modules.catalogue.service import create

    line = "01900000-0000-7000-8000-000000000011"
    body = {"model_id": SMALL, "purpose": "base", "line_id": line}
    assert client.post(f"{API}/check", json=body).json()["allowed"] is True
    rule = {
        "effect": "block",
        "field": "model",
        "value": SMALL,
        "reason": "A sample reason.",
        "scope": {"kind": "workspace"},
    }
    assert client.post(f"{API}/rules/preview", json=rule).json()["affected"] == []
    from nx_engine.contracts.catalogue import Purpose

    create().licence_check(SMALL, Purpose.BASE, line_id=line)
    affected = client.post(f"{API}/rules/preview", json=rule).json()["affected"]
    assert [item["line_id"] for item in affected] == [line]
