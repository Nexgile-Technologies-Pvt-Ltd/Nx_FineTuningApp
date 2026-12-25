"""The routes for stand-ins and tickets. A real server with sign-in is not part of these tests, so
the service of a made-up team answers."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.registry import GateState
from nx_engine.contracts.security import Right
from nx_engine.core.ids import new_id
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID as PROJECT
from nx_engine.modules.registry import api_approvers, api_gates

from .gate_suite import LENA
from .team import BEN, FAY
from .test_tickets import Office
from .ticket_tools import FakeJira

HERE = f"/api/v1/registry/projects/{PROJECT}"


@pytest.fixture
def office(tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Office:
    office = Office(tmp_path / "team.db", FakeJira)
    for place in (api_approvers, api_gates):
        monkeypatch.setattr(place, "real_registry", lambda: office.team.service)
    return office


def draft(**changes: object) -> dict[str, Any]:
    settings = FakeJira.settings
    return {
        "kind": "jira",
        "url": f"{settings.url}/",
        "account": settings.account,
        "password": FakeJira.password,
        "place": settings.place,
        "ticket_type": settings.ticket_type,
        "approved_status": settings.approved_status,
        "refused_status": settings.refused_status,
        "gates": ["promotion", "routing"],
        "allow_address": True,
        **changes,
    }


def test_the_desktop_app_has_neither(client: TestClient) -> None:
    approvers = client.get(f"{HERE}/approvers").json()
    assert approvers == {"is_team": False, "can_name": False, "people": [], "stand_ins": []}
    assert client.get(f"{HERE}/ticket-tool").json() == {"is_team": False, "tool": None}
    refused = client.put(f"{HERE}/ticket-tool", json=draft())
    assert (refused.status_code, refused.json()["code"]) == (422, "registry.ticket_tool_not_set_up")


def test_name_somebody_and_end_it(client: TestClient, office: Office) -> None:
    office.team.rights[BEN.id] = frozenset({Right.LOOK})
    body = {
        "person_id": BEN.id,
        "until": (office.now + timedelta(days=7)).isoformat(),
        "reason": "Fay is away.",
    }
    with office.team.acting(FAY):
        found = client.post(f"{HERE}/stand-ins", json=body).json()
        assert found["can_name"]
        ben = next(it for it in found["people"] if it["id"] == BEN.id)
        assert ben == {
            "id": BEN.id,
            "name": "Ben Sample",
            "is_approver": False,
            "is_shared": False,
        }
        [stand_in] = found["stand_ins"]
        assert (stand_in["name"], stand_in["named_by"]) == ("Ben Sample", "Fay Sample")
        after = client.delete(f"{HERE}/stand-ins/{stand_in['id']}").json()
        assert after["stand_ins"] == []


def test_set_up_tickets_and_answer_one(client: TestClient, office: Office) -> None:
    with office.team.acting(LENA):
        answer = client.put(f"{HERE}/ticket-tool", json=draft())
        assert answer.status_code == 200
        assert FakeJira.password not in answer.text
        tool = answer.json()["tool"]
        assert (tool["url"], tool["problem"]) == (FakeJira.settings.url, None)
    gate = office.ask()
    waiting = client.get(f"/api/v1/registry/gates/{gate.id}").json()
    assert (waiting["is_team"], waiting["ticket"]) == (True, None)
    office.round()
    ticket = client.get(f"/api/v1/registry/gates/{gate.id}").json()["ticket"]
    assert (ticket["tool"], ticket["step"]) == ("Jira", "open")
    assert ticket["url"].endswith(ticket["key"])

    office.tool.hides_mail = True
    office.answer(FAY.id)
    assert client.post(f"/api/v1/registry/gates/{gate.id}/ticket").status_code == 200
    office.tickets.tick()
    [account] = client.get(f"{HERE}/ticket-tool").json()["tool"]["accounts"]
    body = {"account_id": account["id"], "person_id": FAY.id}
    with office.team.acting(LENA):
        client.put(f"{HERE}/ticket-accounts", json=body)
    office.tickets.tick()
    assert office.gates.get_gate(gate.id).state is GateState.APPROVED
    with office.team.acting(LENA):
        assert client.delete(f"{HERE}/ticket-tool").json() == {"is_team": True, "tool": None}


def test_what_the_tool_said_reaches_the_screen(client: TestClient, office: Office) -> None:
    wrong = client.put(f"{HERE}/ticket-tool", json=draft(ticket_type="Bug")).json()
    assert wrong["code"] == "registry.ticket_tool_not_set_up"
    assert "no issue type “Bug”" in wrong["detail"]
    assert "Task, Approval" in wrong["next_step"]


@pytest.mark.parametrize("page", ["approvers", "gates", "ticket-tool"])
def test_a_project_that_is_not_there_has_no_settings(client: TestClient, page: str) -> None:
    """On a team server that is also the answer for a project of somebody else."""
    answer = client.get(f"/api/v1/registry/projects/{new_id()}/{page}")
    assert (answer.status_code, answer.json()["code"]) == (404, "projects.project_not_found")
