"""The routes, on a whole engine with stand-ins around this module."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.monitoring import AlertKind, FailureCause, FailureRule, Monitoring
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.traces import Traces
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.fakes.traces import FakeTraces
from nx_engine.modules.monitoring.alerts import Problem
from nx_engine.modules.monitoring.failures import Finding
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


# Live traffic

SAMPLE: dict[str, Any] = {
    "is_on": True,
    "rate": 0.05,
    "task_rates": {"claims-triage": 0.2},
    "most_a_day": 40,
    "budget": {"amount_micros": "25000000", "currency": "USD"},
}


def test_what_the_live_traffic_says(client: TestClient) -> None:
    """The stand-in of the router has a log from December, and the clock is a real one."""
    now = client.get(f"{LINE}/traffic").json()
    assert now["sample"] == {"is_on": False, "rate": 0.05, "task_rates": {}, "most_a_day": 40}
    assert (now["budget"], now["quality"], now["waiting"]) == (None, [], 0)
    assert client.get(f"{LINE}/traffic/points", params={"kind": "quality"}).json() == []
    assert client.get(f"{LINE}/traffic/points", params={"kind": "nothing"}).status_code == 422


def test_scoring_is_not_turned_on_when_no_request_is_stored(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = "Sample: this project keeps no requests."
    monkeypatch.setattr(modules.get(Traces), "why_none", lambda _: reason)
    now = client.get(f"{LINE}/traffic").json()
    assert now["scoring_problem"] == reason
    answer = client.put(f"{LINE}/traffic/sample", json=SAMPLE)
    assert answer.status_code == 422
    assert answer.json()["code"] == "monitoring.live_sample_not_valid"
    assert answer.json()["detail"] == now["scoring_problem"]


def test_scoring_is_turned_on_with_a_budget(client: TestClient) -> None:
    modules.current().provide(Traces, FakeTraces())  # The real one captures nothing at first.
    before = client.get(f"{LINE}/traffic").json()
    assert before["scoring_problem"] == "No budget is set for it."
    assert client.put(f"{LINE}/traffic/sample", json=SAMPLE | {"budget": None}).status_code == 422
    now = client.put(f"{LINE}/traffic/sample", json=SAMPLE).json()
    assert (now["sample"]["is_on"], now["scoring_problem"]) == (True, None)


def test_the_settings_and_the_budget_of_the_sample(client: TestClient) -> None:
    now = client.put(f"{LINE}/traffic/sample", json=SAMPLE | {"is_on": False}).json()
    assert now["sample"]["task_rates"] == {"claims-triage": 0.2}
    assert now["budget"] == {"amount_micros": "25000000", "currency": "USD"}
    assert now["spent"] == {"amount_micros": "0", "currency": "USD"}
    kept = client.put(f"{LINE}/traffic/sample", json=SAMPLE | {"is_on": False, "budget": None})
    assert kept.json()["budget"] == now["budget"]
    for wrong in ({"rate": 1.2}, {"most_a_day": 0}, {"task_rates": {"a": 2}}):
        answer = client.put(f"{LINE}/traffic/sample", json=SAMPLE | {"is_on": False} | wrong)
        assert answer.status_code == 422, wrong


def test_an_expected_change_is_marked_and_ended(client: TestClient) -> None:
    body = {"kinds": ["task", "words"], "reason": "The winter campaign"}
    until_day = (utc_now() + timedelta(days=20)).isoformat()
    answer = client.post(f"{LINE}/traffic/expected", json=body | {"until": until_day})
    assert answer.status_code == 201, answer.text
    [mark] = answer.json()["expected"]
    assert (mark["kinds"], mark["set_by"]) == (["task", "words"], "Local user")
    assert client.delete(f"{LINE}/traffic/expected/{mark['id']}").json()["expected"] == []
    yesterday = (utc_now() - timedelta(days=1)).isoformat()
    answer = client.post(f"{LINE}/traffic/expected", json=body | {"until": yesterday})
    assert answer.status_code == 422
    assert "in the future" in answer.json()["detail"]


def test_the_comparison_starts_anew_with_a_reason(client: TestClient) -> None:
    body = {"kind": "inputs", "reason": "Appeals belong to it now"}
    now = client.post(f"{LINE}/traffic/start", json=body).json()
    assert now["inputs_start"]["reason"] == "Appeals belong to it now"
    assert now["inputs_start"]["until"] is None
    assert client.post(f"{LINE}/traffic/start", json=body | {"reason": ""}).status_code == 422


def test_the_live_traffic_of_an_unknown_line(client: TestClient) -> None:
    for path in ("traffic", "traffic/points?kind=inputs"):
        answer = client.get(f"{URL}/lines/{new_id()}/{path}")
        assert answer.status_code == 404
        assert answer.json()["code"] == "monitoring.line_not_found"


# The way back


def test_the_step_back_of_a_line(client: TestClient) -> None:
    until(lambda: client.get(f"{LINE}/step-back").json()["looked_at"] is not None)
    body = client.get(f"{LINE}/step-back").json()
    assert body["rules"]["is_on"] is True
    assert [it["version_name"] for it in body["versions"]] == ["v3"]
    assert (body["open"], body["earlier"]) == (None, [])
    assert client.get(f"{URL}/lines/{new_id()}/step-back").status_code == 404


def test_the_rules_are_changed_and_checked(client: TestClient) -> None:
    rules = client.get(f"{LINE}/step-back").json()["rules"]
    better = rules | {"minutes": 5, "slowest_seconds": 8.5, "quality_drop": None}
    answer = client.put(f"{LINE}/step-back/rules", json=better)
    assert (answer.status_code, answer.json()["rules"]) == (200, better)
    for wrong in ({"minutes": 1}, {"is_on": False}, {"most_errors": 2}):
        refused = client.put(f"{LINE}/step-back/rules", json=rules | wrong)
        assert refused.status_code == 422
        assert refused.json()["code"] == "monitoring.step_back_rules_not_valid"
        assert refused.json()["next_step"]
    assert client.get(f"{LINE}/step-back").json()["rules"] == better


def test_a_step_back_is_closed_with_a_reason(client: TestClient) -> None:
    """The version stands still for two minutes in the fake `serving`, so the test plays it."""
    steps = the_service().step_backs
    line = modules.get(Projects).get_line(CLAIMS_LINE_ID)
    finding = Finding(
        rule=FailureRule.ERRORS,
        reason="Made up: 90 of 100 requests got no answer from it.",
        cause=FailureCause.NOT_KNOWN,
        cause_detail="Made up.",
    )
    with steps._lock:
        steps._only_alert(line, LIVE_VERSION_ID, "v3", finding, "Nothing else is there.")
    found = client.get(f"{LINE}/step-back").json()["open"]
    assert (found["state"], found["steps"][0]["to"]) == ("alert_only", "nothing")
    [alert] = [it for it in client.get(f"{URL}/alerts").json() if it["kind"] == "stepped_back"]
    path = f"{URL}/step-backs/{found['id']}/close"
    assert client.post(path, json={"reason": ""}).status_code == 422
    closed = client.post(path, json={"reason": "I restarted it.", "let_answer": True})
    assert (closed.status_code, closed.json()["state"]) == (200, "closed")
    assert client.get(f"{LINE}/step-back").json()["earlier"][0]["id"] == found["id"]
    assert alert["id"] not in [it["id"] for it in client.get(f"{URL}/alerts").json()]
    assert (
        client.post(f"{URL}/step-backs/{new_id()}/close", json={"reason": "x"}).status_code == 404
    )


def test_a_line_that_is_not_there_has_no_test_sets(client: TestClient) -> None:
    answer = client.get(f"{URL}/lines/{new_id()}/test-sets")
    assert (answer.status_code, answer.json()["code"]) == (404, "monitoring.line_not_found")
