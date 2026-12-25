"""The routes that the screens use."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.router import TOPIC_DECISIONS_LOGGED, TOPIC_GATEWAY_CHANGED
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.serving import Serving
from nx_engine.core import db, events
from nx_engine.core import registry as modules
from nx_engine.core.types import utc_now
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import (
    FAILED_GATE_VERSION_ID,
    LIVE_VERSION_ID,
    PASSED_VERSION_ID,
)
from nx_engine.modules.router.service import current
from nx_engine.modules.router.share_math import slot_of

from .support import until
from .test_log import decision, gap, item

URL = "/api/v1/router"
MODEL = {
    "name": "Sample: A model",
    "kind": "open",
    "model_id": "sample-open-student",
    "base_url": "https://models.example/v1",
    "upstream_model": "sample-upstream",
    "region": "eu",
    "api_key": "sample-service-key-marker",
}


def test_agents_models_and_keys(client: TestClient) -> None:
    assert client.get(f"{URL}/agents").json() == []
    added = client.post(f"{URL}/targets", json=MODEL)
    assert added.status_code == 201, added.text
    assert added.json()["has_key"]
    model_id = added.json()["target"]["id"]
    choices = client.get(f"{URL}/choices", params={"project_id": CLAIMS_PROJECT_ID}).json()
    assert {c["model"] for c in choices} >= {model_id, f"line:{CLAIMS_LINE_ID}"}

    body = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID, "model": model_id}
    created = client.post(f"{URL}/agents", json=body)
    assert created.status_code == 201, created.text
    agent_id = created.json()["agent"]["id"]
    address = created.json()["agent"]["address"]
    issued = client.post(f"{URL}/agents/{agent_id}/keys", json={}).json()
    assert issued["key"].endswith(issued["info"]["ending"])

    changed = client.put(f"{URL}/agents/{agent_id}", json={"name": "New", "model": None}).json()
    assert (changed["agent"]["address"], changed["model"]) == (address, None)
    listed = client.get(f"{URL}/agents").text
    assert issued["key"] not in listed
    assert "sample-service-key-marker" not in client.get(f"{URL}/targets").text

    revoked = client.delete(f"{URL}/keys/{issued['info']['id']}").json()
    assert revoked["revoked_at"]
    assert client.delete(f"{URL}/agents/{agent_id}").status_code == 204
    assert client.delete(f"{URL}/targets/{model_id}").status_code == 204
    assert client.get(f"{URL}/targets").json() == []


def test_a_changed_model_keeps_its_key(client: TestClient) -> None:
    model_id = client.post(f"{URL}/targets", json=MODEL).json()["target"]["id"]
    without = {k: v for k, v in MODEL.items() if k != "api_key"} | {"name": "Sample: New name"}
    changed = client.put(f"{URL}/targets/{model_id}", json=without).json()
    assert (changed["target"]["name"], changed["has_key"]) == ("Sample: New name", True)


def test_the_gateway(client: TestClient) -> None:
    status = client.get(f"{URL}/gateway").json()
    assert (status["state"], status["network_access"]) == ("stopped", False)
    changed = client.put(f"{URL}/gateway", json={"port": 18_123, "network_access": True}).json()
    assert changed["address"] == "http://127.0.0.1:18123"
    assert changed["network_access"]
    assert client.put(f"{URL}/gateway", json={"port": 80, "network_access": False}).is_error


def test_errors_say_what_to_do(client: TestClient) -> None:
    answer = client.delete(f"{URL}/keys/nope")
    assert answer.status_code == 404
    assert answer.json()["code"] == "router.not_found"
    wrong = client.post(f"{URL}/targets", json=MODEL | {"base_url": "nowhere"})
    assert wrong.status_code == 403
    assert "https://" in wrong.json()["next_step"]


def test_the_policy_from_a_draft_to_the_return(client: TestClient) -> None:
    # A model that the real catalogue knows, at an address that is allowed.
    egress = modules.get(Security).egress
    egress.allow("127.0.0.1", 9, EgressPurpose.MODEL_CALL, internal=True)
    model = MODEL | {"model_id": "granite-4.2-3b", "base_url": "http://127.0.0.1:9/v1"}
    added = client.post(f"{URL}/targets", json=model).json()["target"]
    assert added["ready"], added["not_ready_reason"]
    model_id = added["id"]
    agent = {"name": "Sample: Agent", "project_id": CLAIMS_PROJECT_ID, "model": model_id}
    agent_id = client.post(f"{URL}/agents", json=agent).json()["agent"]["id"]
    first = client.get(f"{URL}/policy").json()
    assert (first["active"]["version"]["number"], first["draft"], first["previous"]) == (
        1,
        None,
        None,
    )
    assert client.get(f"{URL}/policy/draft/review").status_code == 404

    policy: dict[str, Any] = {
        "tasks": [{"name": "Claims triage", "line_id": CLAIMS_LINE_ID}],
        "data_classes": ["personal"],
        "rules": [{"id": "r1", "name": "Claims", "models": [model_id]}],
        "limits": [
            {
                "id": "l1",
                "name": "Personal data stays here",
                "when": {"data_classes": ["personal"]},
                "regions": [],
            }
        ],
    }
    saved = client.put(f"{URL}/policy/draft", json={"policy": policy, "revision": None}).json()
    words = saved["draft"]["words"]
    assert words["rules"] == {"r1": "Every request goes to “Sample: A model”."}
    assert words["limits"] == {"l1": "For the data class “personal”: only on this computer."}
    review = client.get(f"{URL}/policy/draft/review").json()
    assert (review["can_activate"], review["active_changed"]) == (True, None)
    assert [f["level"] for f in review["findings"]] == ["warning"]
    assert "gets no model any more" in review["against_active"]["moves"][0]["text"]

    trial = {"agent_id": agent_id, "task": "Claims triage", "data_class": "personal"}
    now = client.post(f"{URL}/policy/try", json=trial).json()
    then = client.post(f"{URL}/policy/try", json=trial | {"use_draft": True}).json()
    assert (now["target_id"], then["target_id"]) == (model_id, None)
    assert [c["verdict"] for c in then["candidates"]] == ["refused"]
    assert then["limit_names"] == ["Personal data stays here"]

    refused = client.post(f"{URL}/policy/draft/activate", json={"revision": 7, "reason": "No"})
    assert (refused.status_code, refused.json()["code"]) == (409, "router.policy_changed")
    body = {"revision": 1, "reason": "Personal data must not leave"}
    active = client.post(f"{URL}/policy/draft/activate", json=body).json()
    assert (active["active"]["version"]["number"], active["draft"]) == (2, None)
    previous = active["previous"]["version"]
    assert previous["number"] == 1
    compared = client.get(
        f"{URL}/policy/compare",
        params={"before": previous["id"], "after": active["active"]["version"]["id"]},
    ).json()
    assert {c["part"] for c in compared["changes"]} == {"task", "value", "limit", "rule"}

    back = client.post(f"{URL}/policy/return", json={"version_id": previous["id"]}).json()
    assert back["active"]["version"]["number"] == 1
    assert back["active"]["version"]["activation_reason"] == "Return to version 1."
    listed = client.get(f"{URL}/policy/versions").json()
    assert [(v["version"]["number"], v["version"]["is_active"]) for v in listed] == [
        (2, False),
        (1, True),
    ]


def test_a_task_moves_in_steps(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    line = f"line:{CLAIMS_LINE_ID}"
    evaluation, serving = FakeEvaluation(), modules.get(Serving)
    for version_id in (LIVE_VERSION_ID, PASSED_VERSION_ID):
        evaluation.set_gate(version_id, GateStatus.PASSED)
    parts = replace(current()._parts, evaluation=evaluation)
    monkeypatch.setattr(current().routing._proofs, "_parts", parts)
    serving.switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    assert client.get(f"{URL}/rollouts").json() == []
    client.post(
        f"{URL}/agents",
        json={"name": "Sample: Agent", "project_id": CLAIMS_PROJECT_ID, "model": line},
    )
    policy = {
        "tasks": [{"name": "claims", "line_id": CLAIMS_LINE_ID}, {"name": "letters"}],
        "rules": [{"id": "claims", "name": "Claims", "models": [line]}],
    }
    client.put(f"{URL}/policy/draft", json={"policy": policy, "revision": None})
    client.post(f"{URL}/policy/draft/activate", json={"revision": 1, "reason": "Sample"})

    choices = client.get(f"{URL}/rollouts/choices").json()
    assert [step["percent"] for step in choices["usual_steps"]] == [10, 50, 100]
    claims, letters = choices["tasks"]
    assert [m["target_id"] for m in claims["now"]] == [LIVE_VERSION_ID]
    problems = {m["target_id"]: m["problem"] for m in claims["models"]}
    assert problems[PASSED_VERSION_ID] is None
    assert "is not released" in problems[FAILED_GATE_VERSION_ID]
    assert LIVE_VERSION_ID not in problems
    assert letters["models"] == []

    body = {"task": "claims", "to_target_id": PASSED_VERSION_ID, "reason": "The tests passed."}
    started = client.post(f"{URL}/rollouts", json=body)
    assert started.status_code == 201, started.text
    move = started.json()
    assert (move["state"], move["percent"], move["is_starting"]) == ("running", 10, False)
    assert (move["next_percent"], move["later_percents"]) == (50, [50, 100])
    assert move["needs_reason"] == "This step still needs 100 more requests and 60 more minutes."
    assert [step["state"] for step in move["steps"]] == ["now", "later", "later"]
    assert client.get(f"{URL}/rollouts/choices").json()["tasks"][0]["is_moving"]

    address = f"{URL}/rollouts/{move['id']}"
    refused = client.post(f"{address}/next", json={}).json()
    assert refused["code"] == "router.rollout_conflict"
    assert refused["next_step"]
    held = client.post(f"{address}/hold", json={"reason": "Strange answers."}).json()
    assert (held["state"], held["state_reason"]) == ("held", "Strange answers.")
    going = client.post(f"{address}/next", json={"reason": "It was a wrong document."}).json()
    assert (going["percent"], going["state"]) == (50, "running")
    assert [step["state"] for step in going["steps"]] == ["done", "now", "later"]
    back = client.post(f"{address}/back", json={"reason": "Not needed."}).json()
    assert (back["percent"], back["state"], back["next_percent"]) == (0, "taken_back", None)
    assert [step["state"] for step in back["steps"]] == ["done", "done", "left_out"]
    assert client.get(f"{URL}/rollouts").json() == [back]


def test_an_entry_of_a_hard_case_shows_both_models(client: TestClient) -> None:
    current().change_listen(18_125, network_access=False)
    both = decision("strong")
    both["candidates"].append(
        both["candidates"][0] | {"target_id": "small", "target_name": "Sample: Small"}
    )
    conversation = {
        "by": "text",
        "state": "changed",
        "from_target_id": "small",
        "reason_code": "router.low_confidence",
        "reason": "Another model was too unsure of its answer.",
    }
    hard = {
        "rule_id": "hard-1",
        "to_target_id": "strong",
        "signal": "low_confidence",
        "what": "unsure",
        "value": 0.41,
        "limit": 0.6,
        "outcome": "passed_up",
        "first": {
            "target_id": "small",
            "version_id": None,
            "endpoint_id": None,
            "total_ms": 12.5,
            "input_tokens": 900,
            "cached_input_tokens": None,
            "output_tokens": 20,
            "usage_estimated": False,
        },
    }
    said = {"has_tools": False, "conversation": conversation, "hard_case": hard}
    entries = [
        item(1, target_id="strong", decision=both, details=said | {"confidence": 0.41}),
        item(2, details={"conversation": {"by": "name"}, "confidence": None}),
    ]
    current().store("start-1", entries)

    details = client.get(f"{URL}/log/entries/{entries[0]['id']}").json()
    assert details["details"] == {"has_tools": False}
    assert details["confidence"] == 0.41
    assert details["conversation"]["from_target_name"] == "Sample: Small"
    assert (details["conversation"]["known_by"], details["conversation"]["state"]) == (
        "text",
        "changed",
    )
    found = details["hard_case"]
    assert (found["outcome"], found["to_target_name"]) == ("passed_up", "Sample: strong")
    assert (found["first"]["target_name"], found["first"]["output_tokens"]) == ("Sample: Small", 20)
    # No model answered this one, so nobody knows more about its conversation.
    other = client.get(f"{URL}/log/entries/{entries[1]['id']}").json()
    assert (other["conversation"]["state"], other["hard_case"], other["confidence"]) == (
        "",
        None,
        None,
    )
    lines = client.get(f"{URL}/log/export", params={"format": "jsonl"}).text.splitlines()
    assert json.loads(lines[0])["hard_case"] == found


def test_a_draft_that_cannot_be_read_is_refused(client: TestClient) -> None:
    wrong: tuple[dict[str, Any], ...] = (
        {"rules": [{"id": "r", "name": "No model", "models": []}]},
        {"rule": []},
    )
    for policy in wrong:
        body = {"policy": policy, "revision": None}
        assert client.put(f"{URL}/policy/draft", json=body).status_code == 422
    body = {"policy": {}, "revision": None}
    assert client.put(f"{URL}/policy/draft", json=body).status_code == 200
    assert client.delete(f"{URL}/policy/draft").status_code == 204
    assert client.get(f"{URL}/policy").json()["draft"] is None


def test_the_decision_log(client: TestClient) -> None:
    model = client.post(f"{URL}/targets", json=MODEL | {"name": "=1+1"}).json()["target"]
    body = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID, "model": model["id"]}
    agent = client.post(f"{URL}/agents", json=body).json()["agent"]
    service = current()
    service.change_listen(18_124, network_access=False)
    tried = decision(model["id"], reason="Sample: made up, “quotes”, and a comma")
    tried["candidates"][0]["target_name"] = model["name"]
    values = {"project_id": CLAIMS_PROJECT_ID, "agent_id": agent["id"], "target_id": model["id"]}
    entries = [
        item(1, decision=tried, input_tokens=1000, output_tokens=7, **values),
        item(2, user_digest=service.digest_of_user("me@example.org"), **values),
        gap(3),
    ]
    service.store("start-1", entries)

    page = client.get(f"{URL}/log", params={"limit": 1}).json()
    assert [i["id"] for i in page["items"]] == [entries[1]["id"]]
    more = client.get(f"{URL}/log", params={"limit": 1, "cursor": page["next_cursor"]}).json()
    first = more["items"][0]
    assert (first["agent_name"], first["target_name"]) == ("Sample: Claims agent", "=1+1")
    assert first["cost"] is None
    assert more["next_cursor"] is None
    assert client.get(f"{URL}/log", params={"result": ["failed", "refused"]}).json()["items"] == []
    assert client.get(f"{URL}/log", params={"result": "nonsense"}).status_code == 422

    details = client.get(f"{URL}/log/entries/{first['id']}").json()
    assert details["entry"] == first
    assert [c["verdict"] for c in details["candidates"]] == ["chosen"]
    assert client.get(f"{URL}/log/entries/nope").status_code == 404

    assert (details["conversation"], details["hard_case"], details["confidence"]) == (None,) * 3

    digests = client.post(f"{URL}/log/digests", json={"text": "me@example.org"}).json()
    where = {"user_digest": digests["user_digest"]}
    assert [i["id"] for i in client.get(f"{URL}/log", params=where).json()["items"]] == [
        entries[1]["id"]
    ]

    table = list(csv.DictReader(io.StringIO(client.get(f"{URL}/log/export").text)))
    assert [row["id"] for row in table] == [entries[0]["id"], entries[1]["id"]]
    # A spreadsheet must not run a name as a formula.
    assert table[0]["target_name"] == "'=1+1"
    assert table[0]["reason"] == "Sample: made up, “quotes”, and a comma"
    lines = client.get(f"{URL}/log/export", params={"format": "jsonl"}).text.splitlines()
    assert next(json.loads(line)["candidates"][0]["name"] for line in lines) == "=1+1"

    state = client.get(f"{URL}/log/state").json()
    assert (state["days"], len(state["gaps"]), state["problem"]) == (90, 1, None)
    assert client.put(f"{URL}/log/time", json={"days": None}).json()["days"] is None
    refused = client.put(f"{URL}/log/time", json={"days": 1})
    assert refused.json()["code"] == "router.log_days_not_allowed"


def test_the_alerts_about_expensive_models(client: TestClient) -> None:
    empty = client.get(f"{URL}/share-alerts").json()
    assert (empty["open"], empty["decided"], empty["exceptions"]) == ([], [], [])
    assert (empty["requests_seen"], empty["requests_needed"], empty["days"]) == (0, 200, 14)
    service = current()
    body = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID, "model": None}
    agent_id = client.post(f"{URL}/agents", json=body).json()["agent"]["id"]
    limits = {"expensive_per_hour": 20}
    issued = client.post(f"{URL}/agents/{agent_id}/keys", json=limits).json()["info"]
    assert issued["expensive_per_hour"] == 20
    now = service.now()
    usual = {(slot_of(now - timedelta(days=2)), issued["id"], "triage", False): 500}
    rise = {(slot_of(now), issued["id"], "triage", True): 100}
    with db.session() as session:
        service.share_watch.add(session, usual | rise)
    service.share_watch.look()

    [alert] = client.get(f"{URL}/share-alerts").json()["open"]
    assert (alert["kind"], alert["scope"], alert["task"]) == ("share", "key", None)
    assert alert["key"] == {
        "id": issued["id"],
        "ending": issued["ending"],
        "agent_id": agent_id,
        "agent_name": "Sample: Claims agent",
        "is_working": True,
        "expensive_per_hour": 20,
    }
    assert (alert["percent"], alert["usual_percent"], alert["causes"]["looked_at"]) == (100, 0, 0)
    assert client.post(f"{URL}/share-alerts/{alert['id']}/expected").status_code == 204
    found = client.get(f"{URL}/share-alerts").json()
    assert (found["open"], found["exceptions"][0]["allowed_percent"]) == ([], 100)
    assert client.post(f"{URL}/share-alerts/{alert['id']}/watch-again").status_code == 204
    refused = client.post(f"{URL}/share-alerts/{alert['id']}/watch-again")
    assert (refused.status_code, refused.json()["code"]) == (400, "router.share_alert_not_changed")
    assert client.post(f"{URL}/share-alerts/{alert['id']}/misuse").status_code == 204
    [done] = client.get(f"{URL}/share-alerts").json()["decided"]
    assert (done["state"], done["decided_by"]) == ("misuse", "Local user")
    assert client.post(f"{URL}/share-alerts/sample-none/misuse").status_code == 404


def test_the_screens_and_other_parts_hear_about_changes(client: TestClient) -> None:
    heard: list[events.Event] = []
    stop = events.subscribe("router", heard.extend)
    current().change_listen(18_124, network_access=False)
    current().store("gateway-1", [item(1), item(2)])
    until(lambda: TOPIC_DECISIONS_LOGGED in [event.topic for event in heard])
    stop()
    assert {TOPIC_GATEWAY_CHANGED, TOPIC_DECISIONS_LOGGED} == {event.topic for event in heard}
    assert heard[-1].data == {"count": 2}, "IDs and counts, no names and no texts"


def test_a_model_answers_in_shadow(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    line, shadows = f"line:{CLAIMS_LINE_ID}", f"{URL}/shadows"
    evaluation = FakeEvaluation()
    for version_id in (LIVE_VERSION_ID, PASSED_VERSION_ID):
        evaluation.set_gate(version_id, GateStatus.PASSED)
    parts = replace(current()._parts, evaluation=evaluation)
    monkeypatch.setattr(current().routing._proofs, "_parts", parts)
    monkeypatch.setattr(current().shadows, "_parts", parts)
    modules.get(Serving).switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    agent = {"name": "Sample: Agent", "project_id": CLAIMS_PROJECT_ID, "model": line}
    client.post(f"{URL}/agents", json=agent)
    policy = {
        "tasks": [{"name": "claims", "line_id": CLAIMS_LINE_ID}, {"name": "letters"}],
        "rules": [{"id": "claims", "name": "Claims", "models": [line]}],
    }
    client.put(f"{URL}/policy/draft", json={"policy": policy, "revision": None})
    client.post(f"{URL}/policy/draft/activate", json={"revision": 1, "reason": "Sample"})

    assert client.get(shadows).json() == []
    choices = client.get(f"{shadows}/choices").json()
    claims, letters = choices["tasks"]
    assert (claims["scoring_problem"], claims["has_shadow"]) == (None, False)
    assert "belongs to no model line" in letters["scoring_problem"]
    assert [m["target_id"] for m in claims["now"]] == [LIVE_VERSION_ID]

    wanted: dict[str, Any] = {"task": "claims", "target_id": PASSED_VERSION_ID, "percent": 50}
    found = client.get(f"{shadows}/estimate", params=wanted).json()
    assert (found["is_free"], found["requests"]) == (True, 0)
    assert client.get(f"{shadows}/estimate", params=wanted | {"percent": 0}).status_code == 422

    body = wanted | {"days": 3, "is_scored": True, "reason": "Sample"}
    refused = client.post(shadows, json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "router.shadow_not_possible")
    limit = {"amount_micros": 2_000_000, "currency": "USD"}
    started = client.post(shadows, json=body | {"limit": limit})
    assert started.status_code == 201, started.text
    shadow = started.json()
    assert (shadow["is_active"], shadow["is_scored"], shadow["percent"]) == (True, True, 50)
    assert shadow["limit"]["amount_micros"] == str(limit["amount_micros"])
    assert (shadow["answers"], shadow["scores"]["verdict"]) == (0, "too_few")
    assert client.get(shadows).json() == [shadow]

    ended = client.post(f"{shadows}/{shadow['id']}/stop", json={"reason": "Enough."}).json()
    assert (ended["is_active"], ended["end_reason"]) == (False, "Enough.")
    assert client.post(f"{shadows}/nope/stop", json={"reason": "Enough."}).status_code == 404


def test_the_draft_is_replayed_on_past_requests(client: TestClient) -> None:
    replay = f"{URL}/policy/draft/replay"
    assert client.get(replay).status_code == 404, "there is no draft"
    egress = modules.get(Security).egress
    egress.allow("127.0.0.1", 9, EgressPurpose.MODEL_CALL, internal=True)
    fields = MODEL | {"model_id": "granite-4.2-3b", "base_url": "http://127.0.0.1:9/v1"}
    model = client.post(f"{URL}/targets", json=fields).json()["target"]
    body = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID, "model": model["id"]}
    agent = client.post(f"{URL}/agents", json=body).json()["agent"]
    current().change_listen(18_124, network_access=False)
    values = {"agent_id": agent["id"], "target_id": model["id"]}
    tokens = {"input_tokens": 1000, "output_tokens": 7, "total_ms": 250.0}
    current().store("gateway-1", [item(1, at=utc_now(), **values, **tokens)])
    active = client.get(f"{URL}/policy").json()["active"]["version"]["policy"]
    assert (
        client.put(f"{URL}/policy/draft", json={"policy": active, "revision": None}).status_code
        == 200
    )

    found = client.get(replay, params={"days": 7, "prices": "today"}).json()
    assert (found["replayed"], found["prices"], found["can_measure"]) == (1, "today", False)
    (task,) = found["tasks"]
    assert (task["task"], task["requests"], task["moved"]) == (None, 1, 0)
    assert task["before"]["p50_ms"] == task["draft"]["p50_ms"] == 250.0
    assert client.get(replay, params={"days": 0}).status_code == 422
