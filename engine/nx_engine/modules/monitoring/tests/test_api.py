"""The routes, on a whole engine with stand-ins around this module."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.monitoring import AlertKind, Monitoring
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.modules.monitoring.alerts import Problem
from nx_engine.modules.monitoring.service import the_service

URL = "/api/v1/monitoring"
LINE = f"{URL}/lines/{CLAIMS_LINE_ID}"
DAILY: dict[str, Any] = {"every": "day", "at": "03:30", "weekday": 0, "time_limit_minutes": 60}


def until(condition: Callable[[], bool]) -> None:
    """The clockwork has a thread of its own."""
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end, "it did not happen in 20 seconds"
        time.sleep(0.02)


def alert(kind: AlertKind = AlertKind.WORSE) -> str:
    return (
        the_service()
        .alert_book.raise_alert(
            Problem(
                kind=kind,
                title="Sample: v3 got worse",
                detail="Made up.",
                next_step="Look.",
                line_id=CLAIMS_LINE_ID,
                version_id=LIVE_VERSION_ID,
            )
        )
        .id
    )


def test_the_module_is_real_and_starts_its_clockwork(client: TestClient) -> None:
    assert modules.get(Monitoring) is the_service()
    until(lambda: client.get(LINE).json()["next_check_at"] is not None)
    projects: Any = modules.get(Projects)
    assert "monitoring" in projects.participants


def test_the_list_has_every_line(client: TestClient) -> None:
    rows = {row["line_id"]: row for row in client.get(f"{URL}/lines").json()}
    assert rows[FRAUD_LINE_ID]["state"] == "no_live_version"
    assert rows[CLAIMS_LINE_ID]["live_versions"] == ["v3"]
    project = {"project_id": rows[CLAIMS_LINE_ID]["project_id"]}
    assert len(client.get(f"{URL}/lines", params=project).json()) == 2


def test_a_check_by_hand_goes_to_its_end(client: TestClient) -> None:
    [check] = client.post(f"{LINE}/checks").json()
    assert check["by_hand"]
    until(lambda: client.get(f"{LINE}/checks").json()[0]["state"] == "fine")
    [check] = client.get(f"{LINE}/checks").json()
    assert check["is_start"]
    assert check["parts"][0]["cases"] == 200
    assert client.get(f"{URL}/checks/{check['id']}").json() == check
    until(lambda: client.get(LINE).json()["state"] == "fine")


def test_a_schedule_is_changed(client: TestClient) -> None:
    answer = client.put(f"{LINE}/schedule", json=DAILY)
    assert answer.status_code == 200, answer.text
    assert answer.json()["schedule"]["at"] == "03:30"
    off = client.put(f"{LINE}/schedule", json={**DAILY, "is_on": False})
    assert off.status_code == 422
    assert "reason" in off.json()["detail"]
    off = client.put(
        f"{LINE}/schedule", json={**DAILY, "is_on": False, "off_reason": "The server moves."}
    )
    assert off.json()["state"] == "off"
    assert client.put(f"{LINE}/schedule", json={**DAILY, "at": "99:99"}).status_code == 422


def test_the_test_sets_to_choose_from(client: TestClient) -> None:
    rows = client.get(f"{LINE}/test-sets").json()
    [claims] = [row for row in rows if row["id"] == CLAIMS_TEST_SET_ID]
    assert claims["cases"] == modules.get(Evaluation).get_test_set(CLAIMS_TEST_SET_ID).open_cases


def test_alerts_are_shown_once_and_closed_with_a_reason(client: TestClient) -> None:
    alert_id = alert()
    assert [it["id"] for it in client.get(f"{URL}/alerts/not-shown").json()] == [alert_id]
    assert client.post(f"{URL}/alerts/shown", json={"alert_ids": [alert_id]}).status_code == 204
    assert client.get(f"{URL}/alerts/not-shown").json() == []
    assert [it["id"] for it in client.get(f"{URL}/alerts").json()] == [alert_id]
    assert client.get(LINE).json()["state"] == "needs_attention"
    close = f"{URL}/alerts/{alert_id}/close"
    assert client.post(close, json={"reason": ""}).status_code == 422
    assert client.post(close, json={"reason": "We know it."}).json()["is_open"] is False
    assert client.get(f"{URL}/alerts").json() == []
    assert len(client.get(f"{URL}/alerts", params={"only_open": False}).json()) == 1


def test_what_does_not_exist(client: TestClient) -> None:
    for path in (f"{URL}/lines/{new_id()}", f"{URL}/lines/{new_id()}/checks"):
        answer = client.get(path)
        assert (answer.status_code, answer.json()["code"]) == (404, "monitoring.line_not_found")
    assert client.get(f"{URL}/checks/{new_id()}").status_code == 404
    answer = client.post(f"{URL}/alerts/{new_id()}/close", json={"reason": "We know it."})
    assert answer.status_code == 404
    answer = client.post(f"{URL}/lines/{FRAUD_LINE_ID}/checks")
    assert answer.status_code == 409
