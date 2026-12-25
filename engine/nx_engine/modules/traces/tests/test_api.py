"""The routes, through HTTP, on a real workspace with real jobs."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.contracts.traces import AnswerState, CaseSide, Delivery, LeftOut, TraceGrade, Traces
from nx_engine.core import registry
from nx_engine.fakes.catalogue import (
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OPEN_TEACHER_ID,
    FakeCatalogue,
)
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.router import CLAIMS_AGENT_ID, FakeRouter
from nx_engine.modules.traces import feedback, wiring
from nx_engine.modules.traces.api import TraceLeftOut
from nx_engine.modules.traces.api_shared import TraceSide, TraceState
from nx_engine.modules.traces.following import Following
from nx_engine.modules.traces.rewriting import Rewriting
from nx_engine.modules.traces.service import TracesService
from nx_engine.modules.traces.tests.contract_checks import request
from nx_engine.modules.traces.tests.planted import PlantedLlm, planted
from nx_engine.modules.traces.tests.standins import SimpleCleaner
from nx_engine.modules.traces.themes import Themes
from nx_engine.modules.traces.theming import Theming
from nx_engine.modules.traces.vectors import QuestionVectors

BASE = "/api/v1/traces"
FILES = Path(__file__).parents[5] / "fixtures" / "traces"
PROJECT = {"project_id": CLAIMS_PROJECT_ID}
ON = {"is_on": True, "needs_yes": True, "keep_days": 30, "local_only": True}


@pytest.fixture(autouse=True)
def around(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The clean-up knows a few made-up values, and one made-up agent is there."""
    router = FakeRouter()
    monkeypatch.setattr(wiring, "CurationCleaner", SimpleCleaner)
    monkeypatch.setattr(wiring, "_router", lambda: router)
    yield


def capture(client: TestClient, **changes: Any) -> Any:
    return client.put(f"{BASE}/agents/{CLAIMS_AGENT_ID}/capture", json=ON | changes)


def send(question: str, **changes: Any) -> None:
    now = datetime.now(UTC) - timedelta(minutes=1)
    values: dict[str, Any] = {
        "agent_id": CLAIMS_AGENT_ID,
        "project_id": CLAIMS_PROJECT_ID,
        "at": now,
    } | changes
    traces = registry.get(Traces)  # type: ignore[type-abstract]
    traces.take(Delivery(requests=[request(question, question, **values)]))


def test_switch_on_store_read_and_delete(client: TestClient) -> None:
    overview = client.get(f"{BASE}/agents", params={"project_id": CLAIMS_PROJECT_ID}).json()
    [agent] = overview["agents"]
    assert (overview["problem"], agent["settings"]["is_on"], agent["changed_by"]) == (
        None,
        False,
        None,
    )
    assert "off for every agent" in _numbers(client)["why_none"]

    answer = capture(client)
    assert answer.status_code == 200, answer.text
    assert answer.json()["settings"]["is_on"]
    assert _numbers(client)["why_none"] is None

    send("One? Write to ada@example.com", conversation_digest="c")
    send("Two?", conversation_digest="c")
    send("Three?", consent=None)
    assert _numbers(client) == {
        "stored": 2,
        "left_out": {"no_consent": 1},
        "why_none": None,
    }
    page = client.get(f"{BASE}/items", params={"limit": 1, "origin": "gateway"}).json()
    assert [it["question"] for it in page["items"]] == ["Two?"]
    page = client.get(f"{BASE}/items", params={"cursor": page["next_cursor"]}).json()
    [first] = page["items"]
    assert (first["question"], page["next_cursor"]) == ("One? Write to [EMAIL]", None)

    trace = client.get(f"{BASE}/items/{first['id']}").json()
    assert trace["messages"][0]["parts"][0]["text"] == "One? Write to [EMAIL]"
    assert trace["redactions"] == {"email": 1}
    assert [it["question"] for it in trace["conversation"]] == ["One? Write to [EMAIL]", "Two?"]
    read = AuditFilter(object_id=first["id"])
    log = registry.get(Security).audit.search(read)  # type: ignore[type-abstract]
    assert [entry.action for entry in log.entries] == ["data.read"]

    assert client.delete(f"{BASE}/items/{first['id']}").status_code == 204
    gone = client.get(f"{BASE}/items/{first['id']}")
    assert (gone.status_code, gone.json()["code"]) == (404, "traces.not_found")


def test_problems_say_what_to_do(client: TestClient) -> None:
    answer = capture(client, needs_yes=False)
    assert answer.status_code == 422
    assert "Write down why everybody" in answer.json()["detail"]
    assert answer.json()["next_step"]
    assert client.get(f"{BASE}/items", params={"cursor": "x"}).status_code == 422
    missing = client.put(f"{BASE}/agents/{CLAIMS_PROJECT_ID}/capture", json=ON)
    assert missing.json()["code"] == "traces.agent_not_found"


@pytest.mark.parametrize("as_form", [False, True], ids=["browser", "desktop"])
def test_import_a_file(client: TestClient, as_form: bool) -> None:
    data = _recent((FILES / "langfuse-observations.jsonl").read_text(encoding="utf-8"))
    address = f"{BASE}/agents/{CLAIMS_AGENT_ID}/files"
    if as_form:
        sent = client.post(address, files={"file": ("expört.jsonl", data)})
    else:
        sent = client.post(address, params={"name": "expört.jsonl"}, content=data)
    assert sent.status_code == 201, sent.text
    file = sent.json()
    assert (file["file_name"], file["calls"], file["origin"]) == ("expört.jsonl", 6, "langfuse")
    assert file["proposed"]["paths"]["consent"] == "/metadata/consent"
    assert client.get(f"{BASE}/imports").json() == [], "not before it starts"

    where = f"{BASE}/imports/{file['id']}"
    trial = client.post(f"{where}/trial", json=file["proposed"]).json()
    assert (trial["total"], trial["left_out"]) == (6, {"no_consent": 1})
    assert "[PERSON]" in trial["examples"][0]["messages"][1]["parts"][0]["text"]

    assert client.post(f"{where}/start", json=file["proposed"]).status_code == 202
    done = _until_done(client, where)
    assert (done["state"], done["stored"], done["left_out"]) == ("done", 5, {"no_consent": 1})
    again = client.post(f"{where}/start", json=file["proposed"])
    assert (again.status_code, again.json()["code"]) == (409, "traces.import_started")
    assert [it["id"] for it in client.get(f"{BASE}/imports").json()] == [file["id"]]
    assert len(client.get(f"{BASE}/items", params={"origin": "langfuse"}).json()["items"]) == 5


def test_a_file_that_the_user_puts_back(client: TestClient) -> None:
    data = (FILES / "braintrust-logs.jsonl").read_bytes()
    file = client.post(f"{BASE}/agents/{CLAIMS_AGENT_ID}/files", content=data).json()
    assert client.delete(f"{BASE}/imports/{file['id']}").status_code == 204
    assert client.get(f"{BASE}/imports/{file['id']}").status_code == 404


def test_an_unknown_version_over_http(client: TestClient) -> None:
    data = (FILES / "opentelemetry-unknown-version.jsonl").read_bytes()
    answer = client.post(f"{BASE}/agents/{CLAIMS_AGENT_ID}/files", content=data)
    assert answer.status_code == 422
    assert "version 1.99.0" in answer.json()["detail"]


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("multipart/form-data", b""),
        ("multipart/form-data; boundary=x", b"nothing"),
        ("multipart/form-data; boundary=x", b"--x\r\nno head"),
        ("multipart/form-data; boundary=x", b"--x\r\nA: b\r\n\r\nvalue\r\n--x--\r\n"),
    ],
)
def test_a_form_without_a_file(client: TestClient, content_type: str, body: bytes) -> None:
    answer = client.post(
        f"{BASE}/agents/{CLAIMS_AGENT_ID}/files",
        content=body,
        headers={"Content-Type": content_type},
    )
    assert (answer.status_code, answer.json()["detail"]) == (422, "The file arrived incomplete.")


def test_filter_look_and_use_each_case_once(client: TestClient) -> None:
    assert capture(client).status_code == 200
    roof = "The roof leaks since the storm of last week. What do I have to send you for the claim?"
    send(roof, conversation_digest="a", model="small", task="claim")
    send(f"{roof} Thank you!", conversation_digest="b", model="small")
    send(
        "Can I add my new car to the contract of my wife?",
        conversation_digest="c",
        model="large",
    )
    compare()

    choices = client.get(f"{BASE}/choices", params=PROJECT).json()
    assert (sorted(choices["models"]), choices["tasks"]) == (["large", "small"], ["claim"])
    seen = client.get(f"{BASE}/items", params={"model": "small", "side": "free"}).json()["items"]
    assert [it["side"] for it in seen] == ["free", "free"]

    [first] = client.get(f"{BASE}/items", params={"task": "claim"}).json()["items"]
    body = PROJECT | {"side": "training", "case_ids": [first["case_id"]]}
    done = client.post(f"{BASE}/cases/side", json=body)
    assert done.json() == {"assigned": 1, "copies": 1, "already": 0, "taken": 0}, done.text
    seen = client.get(f"{BASE}/items", params={"side": "training"}).json()["items"]
    assert {it["id"] for it in seen} > {first["id"]}
    other = client.post(f"{BASE}/cases/side", json=body | {"side": "testing"}).json()
    assert other == {"assigned": 0, "copies": 0, "already": 0, "taken": 1}

    overview = client.get(f"{BASE}/cases", params=PROJECT).json()
    assert overview["here"] == {"free": 1, "training": 2, "testing": 0, "kept_out": 0}
    assert (overview["not_compared"], sum(overview["used"].values())) == (0, 0)
    [agent] = overview["agents"]
    assert (agent["agent_id"], agent["counts"]) == (CLAIMS_AGENT_ID, overview["here"])
    assert agent["agent_name"] != CLAIMS_AGENT_ID

    where = f"{BASE}/cases/{first['case_id']}"
    case = client.get(where).json()
    assert (case["side"], case["copies"], case["can_change"]) == ("training", 1, True)
    no_reason = client.put(f"{where}/side", json=PROJECT | {"side": "testing", "reason": ""})
    assert no_reason.status_code == 422
    move = PROJECT | {"side": "testing", "reason": "Chosen by mistake"}
    assert client.put(f"{where}/side", json=move).json()["side"] == "testing"

    registry.get(Traces).use_for(  # type: ignore[type-abstract]
        [first["id"]], CaseSide.TESTING, used_by="test set 4"
    )
    case = client.get(where).json()
    assert (case["used_by"], case["can_change"]) == ("test set 4", False)
    late = client.put(f"{where}/side", json=move | {"side": "training"})
    assert (late.status_code, late.json()["code"]) == (409, "traces.case_used")
    assert client.get(f"{BASE}/cases/{CLAIMS_PROJECT_ID}").status_code == 404


def test_saved_views(client: TestClient) -> None:
    where = {"agent_id": CLAIMS_AGENT_ID, "states": ["failed", "cut_off"], "sides": ["free"]}
    new = PROJECT | {"name": "What went wrong", "filter": where, "last_days": 7}
    view = client.put(f"{BASE}/views", json=new).json()
    assert (view["name"], view["last_days"], view["filter"]["sides"]) == (
        "What went wrong",
        7,
        ["free"],
    )
    assert sorted(view["filter"]["states"]) == ["cut_off", "failed"]
    since = datetime.fromisoformat(view["filter"]["since"])
    assert timedelta(days=6.9) < datetime.now(UTC) - since < timedelta(days=7.1)

    again = client.put(f"{BASE}/views", json=new | {"last_days": None}).json()
    assert (again["id"], again["filter"]["since"]) == (view["id"], None)
    assert [it["id"] for it in client.get(f"{BASE}/views", params=PROJECT).json()] == [view["id"]]
    assert client.put(f"{BASE}/views", json=new | {"name": " "}).status_code == 409
    assert client.delete(f"{BASE}/views/{view['id']}").status_code == 204
    gone = client.delete(f"{BASE}/views/{view['id']}")
    assert (gone.status_code, gone.json()["code"]) == (404, "traces.view_not_found")


def test_make_a_sample_and_use_it(client: TestClient) -> None:
    empty = client.post(f"{BASE}/samples", json=PROJECT | {"filter": {}, "size": 3})
    assert (empty.status_code, empty.json()["code"]) == (422, "traces.nothing_to_sample")
    assert empty.json()["next_step"]

    assert capture(client).status_code == 200
    asks = ("a broken window", "a lost suitcase", "an invoice in French", "my dog", "a new flat")
    for number, ask in enumerate(asks):
        model = "small" if number else "large"
        send(f"Please tell me about {ask}.", conversation_digest=ask, model=model)
    compare()
    wish = PROJECT | {"filter": {"origins": ["gateway"]}, "size": 4, "balance_by": "model"}
    made = client.post(f"{BASE}/samples", json=wish | {"seed": 7})
    assert made.status_code == 200, made.text
    sample = made.json()
    assert (sample["count"], sample["available"], sample["seed"]) == (4, 5, 7)
    assert {it["value"]: it["taken"] for it in sample["parts"]} == {"small": 3, "large": 1}
    assert "large" in sample["explanation"]
    assert client.get(f"{BASE}/samples/{sample['id']}").json() == sample
    assert client.get(f"{BASE}/samples", params=PROJECT).json() == [sample]

    where = f"{BASE}/samples/{sample['id']}/cases"
    page = client.get(where, params={"limit": 3}).json()
    rest = client.get(where, params={"limit": 3, "cursor": page["next_cursor"]}).json()
    cases = page["items"] + rest["items"]
    assert (len(page["items"]), len(rest["items"]), rest["next_cursor"]) == (3, 1, None)
    again = client.post(f"{BASE}/samples", json=wish | {"seed": 7}).json()
    same = client.get(f"{BASE}/samples/{again['id']}/cases").json()["items"]
    assert [it["case_id"] for it in same] == [it["case_id"] for it in cases]

    use = PROJECT | {"side": "testing", "sample_id": sample["id"]}
    assert client.post(f"{BASE}/cases/side", json=use).json()["assigned"] == 4
    assert client.delete(f"{BASE}/items/{cases[0]['trace']['id']}").status_code == 204
    left = client.get(where).json()["items"]
    assert [it["trace"] is None for it in left] == [True, False, False, False]
    assert client.get(f"{BASE}/samples/{CLAIMS_PROJECT_ID}").status_code == 404


def test_the_api_has_every_value_of_the_contract() -> None:
    assert {it.value for it in TraceSide} == {it.value for it in CaseSide}
    assert {it.value for it in TraceState} == {it.value for it in AnswerState}
    assert {it.value for it in TraceLeftOut} == {it.value for it in LeftOut}


def compare() -> None:
    """The regular work does it too, some time later."""
    cast(TracesService, registry.get(Traces)).cases.compare_new()  # type: ignore[type-abstract]


def test_feedback_from_a_script_and_its_review(client: TestClient) -> None:
    capture(client)
    send("One?", version_id="version-7", policy_version_id="policy-3")
    send("Two?")
    first, second = _items(client)[::-1]
    given = {"request_id": "One?", "score": 0, "corrected_answer": "No.", "given_by": "user-1"}
    taken = client.post(f"{BASE}/feedback", json=given)
    assert taken.status_code == 200, taken.text
    assert taken.json() | {"id": "", "corrected_answer_id": ""} == {
        "id": "",
        "corrected_answer_id": "",
        "trace_id": first["id"],
        "project_id": CLAIMS_PROJECT_ID,
        "agent_id": CLAIMS_AGENT_ID,
        "model": client.get(f"{BASE}/items/{first['id']}").json()["model"],
        "version_id": "version-7",
        "policy_version_id": "policy-3",
        "counts": True,
    }
    opposite = {"trace_id": first["id"], "score": 1, "given_by": "user-2"}
    assert client.post(f"{BASE}/feedback", json=opposite).status_code == 200

    unknown = client.post(f"{BASE}/feedback", json=given | {"request_id": "never-seen"})
    assert (unknown.status_code, unknown.json()["code"]) == (404, "traces.no_trace_for_feedback")
    wrong = client.post(f"{BASE}/feedback", json=given | {"score": 2})
    assert wrong.status_code == 422

    opinions = f"{BASE}/items/{first['id']}/opinions"
    said = client.get(opinions).json()
    assert (said["opinion"], said["decided_by"]) == ("mixed", None)
    assert {(it["given_by"], it["score"]) for it in said["feedback"]} == {
        ("user-1", 0),
        ("user-2", 1),
    }
    assert client.get(f"{BASE}/review", params=PROJECT).json() == {
        "traces": 1,
        "senders": [],
        "ready": 0,
        "left_in_datasets": [],
    }
    [waits] = client.get(f"{BASE}/review/items", params=PROJECT).json()["items"]
    assert (waits["trace"]["id"], waits["waiting"], waits["is_mixed"]) == (first["id"], 1, True)

    [better] = said["better_answers"]
    decision = client.put(
        f"{BASE}/better-answers/{better['id']}/state", json={"state": "accepted"}
    ).json()
    assert (decision["state"], decision["decided_by"]) == ("accepted", "Local user")
    assert client.get(opinions).json()["opinion"] == "bad"
    assert client.get(f"{BASE}/review", params=PROJECT).json()["traces"] == 0
    trace = client.get(f"{BASE}/items/{first['id']}").json()
    assert trace["answer"] == first["answer"], "the first answer stays"
    bad = client.get(f"{BASE}/items", params=PROJECT | {"opinion": "bad"}).json()["items"]
    assert [it["id"] for it in bad] == [first["id"]]

    own = client.post(
        f"{BASE}/items/{second['id']}/better-answers", json={"text": "Yes.", "accept": True}
    ).json()
    assert (own["state"], own["writer"], own["written_by"]) == ("accepted", "person", "Local user")
    settled = client.put(f"{BASE}/items/{second['id']}/opinion", json={"is_good": True}).json()
    assert (settled["opinion"], settled["decided_by"]) == ("good", "Local user")


def test_too_much_feedback_says_how_long_to_wait(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(feedback, "A_MINUTE", 1)
    capture(client)
    send("One?")
    given = {"request_id": "One?", "score": 0, "given_by": "user-1"}
    assert client.post(f"{BASE}/feedback", json=given).status_code == 200
    refused = client.post(f"{BASE}/feedback", json=given)
    assert (refused.status_code, refused.json()["code"]) == (429, "traces.too_much_feedback")
    assert 1 <= int(refused.headers["Retry-After"]) <= 60
    other = client.post(f"{BASE}/feedback", json=given, headers={"x-nx-key-id": "another"})
    assert other.status_code == 200


def test_an_unusual_sender_is_decided_about(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(feedback, "SAME_FROM", 2)
    capture(client)
    send("One?")
    send("Two?")
    counted = [
        client.post(
            f"{BASE}/feedback", json={"request_id": name, "score": 0, "given_by": "user-1"}
        ).json()["counts"]
        for name in ("One?", "Two?")
    ]
    assert counted == [True, False]
    [sender] = client.get(f"{BASE}/review", params=PROJECT).json()["senders"]
    assert (sender["name"], sender["unusual"], sender["scores"], sender["counts"]) == (
        "user-1",
        "all_the_same",
        2,
        None,
    )
    done = client.put(f"{BASE}/feedback/senders/{sender['id']}", json=PROJECT | {"counts": True})
    assert done.json()["senders"][0]["counts"] is True


def test_a_teacher_writes_better_answers(client: TestClient) -> None:
    """With real jobs. Stand-ins play the two models and the person who decides."""
    here = cast(TracesService, registry.get(Traces))  # type: ignore[type-abstract]
    catalogue = FakeCatalogue()
    llm, gates = FakeLlm(catalogue), FakeGates(on=True)
    ports = replace(
        here.rewriting._ports,
        llm=lambda: llm,
        catalogue=lambda: catalogue,
        gates=lambda: gates,
    )
    here.rewriting = Rewriting(ports, here.reading, here.better)
    capture(client)
    send("One?")
    [trace] = _items(client)
    asked = PROJECT | {
        "trace_ids": [trace["id"]],
        "teacher_id": OPEN_TEACHER_ID,
        "judge_id": OPEN_STUDENT_ID,
        "wishes": "Be short.",
    }
    refused = client.post(f"{BASE}/rewrites", json=asked | {"teacher_id": LOCKED_TEACHER_ID})
    assert (refused.status_code, refused.json()["code"]) == (409, "traces.model_not_allowed")
    for _ in range(2):  # The teacher, and then the judge.
        waits = client.post(f"{BASE}/rewrites", json=asked)
        assert (waits.status_code, waits.json()["code"]) == (409, "registry.gate_open")
        gates.approve_all()

    started = client.post(f"{BASE}/rewrites", json=asked)
    assert started.status_code == 200, started.text
    done = _until_done(client, f"{BASE}/rewrites/{started.json()['id']}")
    assert (done["state"], done["done"], done["total"]) == ("done", 1, 1)
    assert done["outcomes"] == {"written": 1}
    assert client.get(f"{BASE}/rewrites", params=PROJECT).json() == [done]
    [better] = client.get(f"{BASE}/items/{trace['id']}/opinions").json()["better_answers"]
    assert (better["writer"], better["written_by"]) == ("teacher", "Sample Open Teacher 30B")
    assert better["scores"] == {"judge": OPEN_STUDENT_ID, "first": 0, "new": 0}
    assert client.post(f"{BASE}/rewrites/{done['id']}/stop").json()["state"] == "done"
    no_theme = client.post(f"{BASE}/rewrites", json=asked | {"theme_id": trace["id"]})
    assert no_theme.json()["code"] == "traces.theme_not_found"


def test_failures_become_themes(client: TestClient) -> None:
    """With real jobs. The vectors are from the real embedding model, see ``planted.py``."""
    here = cast(TracesService, registry.get(Traces))  # type: ignore[type-abstract]
    llm = PlantedLlm()
    ports = replace(here.rewriting._ports, llm=lambda: llm)
    vectors = QuestionVectors(ports)
    here.theming = Theming(ports, here.failures, vectors)
    here.themes = Themes(ports, here.failures, vectors)
    here.following = Following(ports, here.failures, vectors, here.theming)
    capture(client)
    questions = [row.question for row in planted("shop")]
    for n, question in enumerate(questions[:20]):
        send(question, is_whole=False, conversation_digest=f"talk-{n}")
    refused = client.post(f"{BASE}/groupings", json=PROJECT)
    assert (refused.status_code, refused.json()["code"]) == (409, "traces.too_few_failures")
    for n, question in enumerate(questions[20:]):
        send(question, is_whole=False, conversation_digest=f"talk-{20 + n}")
    overview = client.get(f"{BASE}/failures/overview", params=PROJECT).json()
    assert overview == {
        "total": 45,
        "by_reason": {"rated_bad": 0, "graded_bad": 0, "cut_off": 45, "no_answer": 0},
        "least": 30,
        "most": 5000,
    }
    page = client.get(f"{BASE}/failures", params=PROJECT | {"reason": "cut_off"}).json()
    assert len(page["items"]) == 45
    assert (page["items"][0]["reasons"], page["items"][0]["grader"]) == (["cut_off"], None)

    started = client.post(f"{BASE}/groupings", json=PROJECT | {"filter": {"task": None}})
    assert started.status_code == 200, started.text
    [listed] = client.get(f"{BASE}/groupings", params=PROJECT).json()
    where = f"{BASE}/groupings/{started.json()['id']}"
    for _ in range(300):
        found = client.get(where).json()
        if found["grouping"]["state"] != "running":
            break
        time.sleep(0.05)
    assert listed["id"] == found["grouping"]["id"]
    assert (found["grouping"]["state"], found["grouping"]["failures"]) == ("done", 45)
    large, *_, other = found["themes"]
    assert (other["kind"], other["name"]) == ("other", "Other")
    assert (large["kind"], large["size"], large["can_split"]) == ("meaning", 41, True)
    assert large["name"] and len(large["examples"]) == 3

    theme = f"{BASE}/themes/{large['id']}"
    first = client.get(f"{theme}/cases", params={"limit": 25}).json()
    rest = client.get(f"{theme}/cases", params={"cursor": first["next_cursor"]}).json()
    assert (len(first["items"]), len(rest["items"]), rest["next_cursor"]) == (25, 16, None)
    wrong = client.get(f"{theme}/cases", params={"cursor": "somewhere"})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "traces.filter_not_valid")
    assert client.put(f"{theme}/name", json={"name": "Late"}).json()["is_renamed"]
    planned = client.put(f"{theme}/plan", json={"plan": "prompt", "note": "Say when."}).json()
    assert (planned["name"], planned["plan"], planned["note"]) == ("Late", "prompt", "Say when.")
    split = client.post(f"{theme}/parts").json()
    assert (split["is_split"], split["can_split"], len(split["parts"]) > 2) == (True, False, True)
    assert client.get(theme).json() == split
    assert client.delete(f"{theme}/parts").json()["parts"] == []
    again = client.post(f"{BASE}/themes/{other['id']}/parts")
    assert (again.status_code, again.json()["code"]) == (409, "traces.theme_not_split")
    nothing = client.get(f"{BASE}/themes/{listed['id']}")
    assert (nothing.status_code, nothing.json()["code"]) == (404, "traces.theme_not_found")
    assert client.post(f"{where}/stop").json()["state"] == "done"

    assert (found["follow_up"], large["follow_up"]) == (None, None)
    for n in range(40):
        asked = f"Fine {n}" if n else planted("insurance")[0].question
        send(asked, is_whole=n > 0, version_id="version-2", at=datetime.now(UTC))
    counting = client.post(f"{where}/follow-up")
    assert counting.status_code == 200, counting.text
    for _ in range(300):
        found = client.get(where).json()
        if found["follow_up"]["state"] != "running":
            break
        time.sleep(0.05)
    assert (found["follow_up"]["state"], found["follow_up"]["requests"]) == ("done", 40)
    [large, *_] = found["themes"]
    assert large["follow_up"]["out_of"] == 45
    [later] = large["follow_up"]["later"]
    assert (later["name"], later["is_new"], later["out_of"]) == ("version-2", True, 1)
    assert (later["cases"], later["trend"]) == (0, "too_few")


def test_a_grader_can_be_wrong(client: TestClient) -> None:
    capture(client)
    send("One?")
    send("Two?")
    ids = [it["id"] for it in _items(client)]
    asked = PROJECT | {"trace_ids": ids, "note": "It wants an address."}
    nothing = client.post(f"{BASE}/grader-doubts", json=asked)
    assert (nothing.status_code, nothing.json()["code"]) == (409, "traces.nothing_to_doubt")
    traces = registry.get(Traces)  # type: ignore[type-abstract]
    for trace_id in ids:
        found = TraceGrade(grader="judge-1", grader_name="A made-up judge", is_good=False)
        traces.note_grade(trace_id, found)
    where = f"{BASE}/items/{ids[0]}/opinions"
    assert client.get(where).json()["grade"]["doubt"] is None
    assert client.post(f"{BASE}/grader-doubts", json=asked).json() == {"sent": 2}
    grade = client.get(where).json()["grade"]
    assert (grade["grader"], grade["is_good"]) == ("A made-up judge", False)
    assert (grade["doubt"], grade["note"]) == ("waiting", "It wants an address.")
    [doubted, _] = client.get(f"{BASE}/grader-doubts", params=PROJECT).json()["items"]
    assert (doubted["grader"], doubted["doubt"]) == ("A made-up judge", "waiting")
    assert (doubted["note"], doubted["answered_by"]) == ("It wants an address.", None)
    [grader] = client.get(f"{BASE}/grader-doubts/graders", params=PROJECT).json()
    assert (grader["name"], grader["waiting"]) == ("A made-up judge", 2)
    said = PROJECT | {"trace_ids": ids[:1], "is_wrong": True}
    [grader] = client.post(f"{BASE}/grader-doubts/decisions", json=said).json()
    assert (grader["waiting"], grader["wrong"]) == (1, 1)
    wrong = PROJECT | {"state": "grader_wrong"}
    [answered] = client.get(f"{BASE}/grader-doubts", params=wrong).json()["items"]
    assert answered["id"] == ids[0] and answered["answered_by"]


def _items(client: TestClient) -> Any:
    return client.get(f"{BASE}/items", params=PROJECT).json()["items"]


def _numbers(client: TestClient) -> Any:
    return client.get(f"{BASE}/counts", params=PROJECT).json()


def _recent(text: str) -> bytes:
    """The samples have fixed days, and traces are kept for a limited time."""
    return text.replace("2026-11-02", datetime.now(UTC).date().isoformat()).encode()


def _until_done(client: TestClient, where: str) -> Any:
    for _ in range(300):
        found = client.get(where).json()
        if found["state"] != "running":
            return found
        time.sleep(0.05)
    raise AssertionError(found)
