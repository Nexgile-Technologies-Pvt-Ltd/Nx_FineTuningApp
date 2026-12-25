"""What goes when a model line or a project is deleted, with the real `projects` module."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.core import db
from nx_engine.core.settings import Settings
from nx_engine.modules.fit import models
from nx_engine.modules.fit.tests.test_estimate import HAIKU, inputs
from nx_engine.modules.fit.tests.world import URL

PROJECTS = "/api/v1/projects"
OF_A_LINE = (
    models.VerdictRow,
    models.OverrideRow,
    models.EstimateRow,
    models.ComparisonRow,
    models.PromptRow,
)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"fit", "projects"}),
    )


def post(client: TestClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    answer = client.post(path, json=body)
    assert answer.status_code < 300, answer.text
    return dict(answer.json())


@pytest.fixture
def lines(client: TestClient) -> list[dict[str, Any]]:
    """Two lines of one project, each with one of everything that the fit check keeps."""
    project = post(
        client,
        PROJECTS,
        {"name": "Sample claims", "business_unit": "Sample unit", "owner_name": "Sample Owner"},
    )
    lines = []
    for name in ("Sample letters", "Sample triage"):
        line = post(
            client,
            f"{PROJECTS}/{project['id']}/lines",
            {"name": name, "task_description": "Made up", "owner_name": "Sample Owner"},
        )
        about = {"line_id": line["id"]}
        post(client, f"{URL}/prompts", {**about, "text": "Decide the claim."})
        post(client, f"{URL}/estimates", {**about, "inputs": inputs(replaces=HAIKU)})
        post(client, f"{URL}/verdicts", {**about, "answers": {}})
        post(
            client,
            f"{URL}/overrides",
            {
                **about,
                "approver": "Sample Approver",
                "kind": "privacy",
                "reason": "Made up.",
                "ends_on": str(datetime.now(UTC).date() + timedelta(days=5)),
            },
        )
        with db.session() as session:
            session.add(
                models.ComparisonRow(
                    id=line["id"],
                    project_id=project["id"],
                    line_id=line["id"],
                    created_at=datetime.now(UTC),
                    test_set_id="sample-test-set",
                    test_set_name="Sample cases",
                    test_set_version=1,
                    options=[],
                )
            )
        lines.append(line)
    return lines


def left(table: type[models.Base], **where: str) -> int:
    with db.read_session() as session:
        return session.scalar(sa.select(sa.func.count()).select_from(table).filter_by(**where)) or 0


def test_a_deleted_line_takes_everything_of_the_fit_check_with_it(
    client: TestClient, lines: list[dict[str, Any]]
) -> None:
    first, second = lines
    loss = client.get(f"{PROJECTS}/lines/{first['id']}/loss").json()
    kinds = {one["kind"]: one["count"] for one in loss["deleted"]}
    assert kinds["answers of the fit check"] == 1
    assert kinds["overrides of a “no”"] == 1
    gone = client.delete(f"{PROJECTS}/lines/{first['id']}", params={"confirm_name": first["name"]})
    assert gone.status_code < 300, gone.text
    for table in OF_A_LINE:
        assert left(table, line_id=first["id"]) == 0, table.__tablename__
        assert left(table, line_id=second["id"]) == 1, table.__tablename__


def test_a_deleted_project_takes_the_token_use_and_the_limits_with_it(
    client: TestClient, lines: list[dict[str, Any]]
) -> None:
    project_id = lines[0]["project_id"]
    limits = {"usable_examples": 50, "test_cases": 40}
    post(
        client, f"{URL}/limits", {"project_id": project_id, "limits": limits, "reason": "Made up."}
    )
    with db.session() as session:
        session.add(
            models.UsageImportRow(
                id=project_id,
                project_id=project_id,
                file_name="sample.csv",
                size=1,
                state="running",
                engine_run="now",
                created_at=datetime.now(UTC),
                mapping={},
            )
        )
    path = f"{PROJECTS}/{project_id}"
    refused = client.delete(path, params={"confirm_name": "Sample claims"})
    assert refused.status_code == 409, refused.text
    assert "The import of “sample.csv” is still running." in refused.text
    with db.session() as session:
        session.execute(sa.update(models.UsageImportRow).values(state="done"))
    gone = client.delete(path, params={"confirm_name": "Sample claims"})
    assert gone.status_code < 300, gone.text
    for table in (*OF_A_LINE, models.UsageImportRow, models.LimitsRow):
        assert left(table, project_id=project_id) == 0, table.__tablename__
