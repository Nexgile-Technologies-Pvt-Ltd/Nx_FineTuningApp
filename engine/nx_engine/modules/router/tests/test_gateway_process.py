"""The service together with a real gateway process and a stand-in model."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import psutil
import pytest

from nx_engine.contracts.cost import GroupBy
from nx_engine.contracts.evaluation import GateStatus, Subject
from nx_engine.contracts.router import DecisionFilter, GatewayState, Result, Verdict
from nx_engine.contracts.serving import (
    ENDPOINT_CHANGED_TOPIC,
    OUTSIDE_CHANGED_TOPIC,
    ROUTE_CHANGED_TOPIC,
    RequestOutcome,
)
from nx_engine.contracts.traces import CaptureRule, ConsentSign, LeftOut
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_TOKEN_PRICES
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.modules.router import link as link_module
from nx_engine.modules.router.agents import AgentValues, KeyValues
from nx_engine.modules.router.copies import capture_of
from nx_engine.modules.router.link import ModelGaveNoAnswerError, NoGatewayError
from nx_engine.modules.router.log_api import get_log_entry
from nx_engine.modules.router.policy import (
    RoutingFallback,
    RoutingMatch,
    RoutingPolicy,
    RoutingRule,
    RoutingTask,
)

from .support import World, free_port, until

#: Words that can only come from a request or an answer.
ASKED, ANSWERED = "marker-question-zebra", "marker-answer-giraffe"


class Model(BaseHTTPRequestHandler):
    """Answers like an OpenAI-compatible service. It counts no real tokens."""

    def do_POST(self) -> None:
        size = int(self.headers["content-length"])
        asked = json.loads(self.rfile.read(size))
        server = self.server
        assert isinstance(server, ModelServer)
        server.asked.append((self.headers.get("authorization"), asked))
        server.may_answer.wait(timeout=20)
        body = json.dumps(
            {
                "id": "sample",
                "object": "chat.completion",
                "created": 0,
                "model": server.name,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": f"{server.name} {ANSWERED}"},
                    }
                ],
                "usage": {"prompt_tokens": 1_000, "completion_tokens": 100, "total_tokens": 1_100},
            }
        ).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class ModelServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, name: str) -> None:
        super().__init__(("127.0.0.1", 0), Model)
        self.name = name
        self.asked: list[tuple[str | None, dict[str, Any]]] = []
        self.may_answer = threading.Event()
        self.may_answer.set()
        self.base_url = f"http://127.0.0.1:{self.server_address[1]}/v1"
        threading.Thread(target=self.serve_forever, daemon=True).start()


@pytest.fixture
def models() -> Iterator[tuple[ModelServer, ModelServer]]:
    servers = ModelServer("first"), ModelServer("second")
    yield servers
    for server in servers:
        server.shutdown()
        server.server_close()


def ask(world: World, agent_id: str, key: str, model: str = "auto") -> httpx.Response:
    return httpx.post(
        f"{world.router.get_agent(agent_id).address}/chat/completions",
        json={"model": model, "messages": [{"role": "user", "content": ASKED}]},
        headers={"authorization": f"Bearer {key}"},
        trust_env=False,
        timeout=20,
    )


def name_of_answer(answer: httpx.Response) -> str:
    """Which stand-in model answered."""
    return str(answer.json()["choices"][0]["message"]["content"].split()[0])


def running(world: World) -> int:
    """Wait until the gateway answers, and return its process ID."""
    until(lambda: world.router.status().state is GatewayState.RUNNING)
    return pid(world)


def pid(world: World) -> int:
    link = world.router._link
    assert link is not None
    return int(link.raw_status()["pid"])


def test_a_request_goes_through_and_its_entry_is_stored(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    first, second = models
    one = world.add_model(first.base_url, price_path="direct:sample-provider")
    two = world.add_model(second.base_url, name="Sample: Another")
    world.router.set_target_key(one, "sample-service-key-marker")
    agent_id = world.add_agent(one)
    _, key = world.router.add_key(agent_id)
    world.router.start()
    running(world)

    assert "first" in ask(world, agent_id, key).text
    # The agent changes nothing, and from the next request on another model answers.
    world.router.change_agent(agent_id, AgentValues(name="Sample", model=two))
    assert "second" in ask(world, agent_id, key).text
    assert [a[0] for a in first.asked] == ["Bearer sample-service-key-marker"]
    assert [a[0] for a in second.asked] == [None]

    entries = until(lambda: _entries(world, 2))
    assert [e.decision.target_id for e in entries] == [two, one]
    assert {e.result for e in entries} == {Result.ANSWERED}
    assert entries[1].input_tokens == 1_000
    assert entries[1].added_ms is not None
    assert entries[1].decision.candidates[0].target_name == "Sample: A model"
    status = world.router.status()
    assert status.measured_requests == 2
    assert status.added_ms_p95 is not None
    assert until(lambda: world.router.status().waiting_entries == 0)

    # Nothing of the request, the answer or a key is anywhere in the folder.
    world.router.stop()
    for path in world.folder.rglob("*"):
        content = path.read_bytes() if path.is_file() else b""
        for marker in (ASKED, ANSWERED, key, "sample-service-key-marker"):
            assert marker.encode() not in content, path


def _entries(world: World, count: int) -> list[Any]:
    found = list(world.router.list_decisions(DecisionFilter(include_tests=True)).items)
    # Each real entry can be opened on the screen.
    for entry in found:
        conversation = get_log_entry(entry.id, world.router).conversation
        assert conversation is not None
        assert (conversation.known_by, conversation.state) == ("text", "new")
    return found if len(found) >= count else []


def test_serving_gets_the_figures_of_its_model(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    world.serving.switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    endpoint = world.serving.lines[CLAIMS_LINE_ID].endpoint
    object.__setattr__(endpoint, "base_url", models[0].base_url)
    agent_id = world.add_agent(f"line:{CLAIMS_LINE_ID}")
    _, key = world.router.add_key(agent_id)
    world.router.start()
    running(world)
    assert ask(world, agent_id, key).status_code == 200
    assert models[0].asked[0][0] == f"Bearer {endpoint.api_key}"
    record = until(lambda: world.serving.requests)[0]
    assert (record.endpoint_id, record.outcome) == (endpoint.id, RequestOutcome.OK)
    entry = _entries(world, 1)[0]
    assert (entry.version_id, entry.line_id) == (LIVE_VERSION_ID, CLAIMS_LINE_ID)
    cost = until(lambda: _entries(world, 1)[0].cost)
    assert cost.total_picos == 0


def test_serving_gets_the_errors_too_when_another_model_answered(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    world.serving.switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    endpoint = world.serving.lines[CLAIMS_LINE_ID].endpoint
    object.__setattr__(endpoint, "base_url", f"http://127.0.0.1:{free_port()}/v1")
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    _, key = world.router.add_key(agent_id)
    line = f"line:{CLAIMS_LINE_ID}"
    document = RoutingPolicy(
        tasks=(RoutingTask(name="claims", line_id=CLAIMS_LINE_ID),),
        rules=(RoutingRule(id="r", name="Sample rule", models=(line,)),),
    )
    draft = world.router.routing.policies.save_draft(document, revision=None)
    world.router.activate_draft(revision=draft.revision, reason="Sample")
    world.router.start()
    running(world)
    assert ask(world, agent_id, key, "claims").status_code == 200
    (record,) = until(lambda: world.serving.requests)
    assert (record.endpoint_id, record.outcome) == (endpoint.id, RequestOutcome.ERROR)


def test_the_gateway_goes_on_while_the_engine_restarts(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    _, key = world.router.add_key(agent_id)
    world.router.start()
    before = running(world)

    # The engine ends without a word. Its threads end with it.
    link = world.router._link
    assert link is not None
    link.stop(stop_gateway=False)
    world.router._link = None
    assert ask(world, agent_id, key).status_code == 200

    world.router = world.service()
    assert world.router.status().state is GatewayState.STOPPED
    world.router.start()
    assert running(world) == before
    # The entry from the time in between is not lost, and no entry comes twice.
    assert ask(world, agent_id, key).status_code == 200
    assert len(until(lambda: _entries(world, 2))) == 2

    world.router.stop()
    assert not psutil.pid_exists(before)


def test_a_switch_in_serving_reaches_the_gateway_at_once(
    world: World, gateway_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A version that somebody has just taken back must not answer until the next look."""
    monkeypatch.setattr(link_module, "REFRESH_SECONDS", 60.0)
    target = world.add_model("http://127.0.0.1:9/v1")
    world.add_agent(target)
    world.router.start()
    running(world)
    link = world.router._link
    assert link is not None
    until(lambda: link._sent)
    before = link.raw_status()["settings_revision"]
    # Nobody has told the router about this change of another module.
    row = world.router.targets.row(target)
    assert row is not None
    with world.database.session() as session:
        session.merge(row).name = "Sample: another name"
    time.sleep(0.3)
    assert link.raw_status()["settings_revision"] == before
    began = time.monotonic()
    for topic in (ROUTE_CHANGED_TOPIC, ENDPOINT_CHANGED_TOPIC, OUTSIDE_CHANGED_TOPIC):
        world.listeners[topic]([])
    until(lambda: link.raw_status()["settings_revision"] > before)
    assert time.monotonic() - began < 5
    world.router.stop()
    assert world.listeners == {}


def test_a_gateway_that_crashes_is_started_again(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    _, key = world.router.add_key(agent_id)
    world.router.start()
    first = running(world)
    psutil.Process(first).kill()

    def another() -> int:
        try:
            found = pid(world)
        except Exception:
            return 0
        return found if found != first else 0

    until(another)
    running(world)
    assert ask(world, agent_id, key).status_code == 200


def test_the_log_shows_a_crash_and_loses_no_entry_before_it(
    world: World,
    gateway_port: int,
    models: tuple[ModelServer, ModelServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    _, key = world.router.add_key(agent_id)
    world.router.start()
    first = running(world)
    link = world.router._link
    assert link is not None
    # The workspace cannot store anything now, so the entries stay at the gateway.
    monkeypatch.setattr(world.router.log, "store", _full)
    for _ in range(5):
        assert ask(world, agent_id, key).status_code == 200
    problem = until(lambda: world.router.status().log_problem)
    assert "cannot be stored" in str(problem)
    assert world.router.status().state is GatewayState.RUNNING
    time.sleep(1)
    psutil.Process(first).kill()
    monkeypatch.undo()

    assert len(until(lambda: _entries(world, 5))) == 5
    gaps = until(lambda: world.router.history.state().gaps)
    assert [(g.reason, g.lost) for g in gaps] == [("router.gateway_stopped", None)]
    until(lambda: running(world) != first)
    assert until(lambda: world.router.status().log_problem is None)


def test_the_ledger_gets_the_costs_when_it_can_be_reached_again(
    world: World,
    gateway_port: int,
    models: tuple[ModelServer, ModelServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("nx_engine.modules.router.service.LEDGER_RETRY_SECONDS", 0.1)
    world.pricing._token_prices = (replace(SAMPLE_TOKEN_PRICES[0], model=OPEN_STUDENT_ID),)
    model = world.add_model(models[0].base_url, price_path=SAMPLE_DIRECT)
    agent_id = world.add_agent(model)
    _, key = world.router.add_key(agent_id)
    world.router.start()
    running(world)
    monkeypatch.setattr(world.cost, "record", _full)
    assert ask(world, agent_id, key).status_code == 200
    assert until(lambda: world.router.ledger_problem)
    assert (_entries(world, 1)[0].cost, world.router.ledger.waiting()) == (None, 1)
    monkeypatch.undo()
    assert until(lambda: _entries(world, 1)[0].cost).total_picos > 0
    assert until(lambda: world.router.ledger_problem is None)
    assert world.cost.totals(GroupBy.AGENT).rows[0].key == agent_id


def _full(*_: Any) -> None:
    raise OSError(28, "No space left on device")


def test_a_revoked_key_stops_at_once(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    info, key = world.router.add_key(agent_id)
    world.router.start()
    running(world)
    assert ask(world, agent_id, key).status_code == 200
    world.router.revoke_key(info.id)
    assert ask(world, agent_id, key).status_code == 401


def test_the_user_sees_that_another_program_has_the_port(world: World) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        world.router.change_listen(port, network_access=False)
        world.router.start()
        status = until(lambda: (s := world.router.status()).state is GatewayState.PORT_TAKEN and s)
        assert status
        assert str(port) in status.reason
        assert status.next_step
        assert status.address.endswith(f":{port}")
    # When the other program ends, the gateway takes its port by itself.
    running(world)


def test_a_token_from_another_start_is_refused_and_the_old_gateway_ends(
    world: World, gateway_port: int
) -> None:
    world.router.start()
    before = running(world)
    link = world.router._link
    assert link is not None
    link.stop(stop_gateway=False)
    world.router._link = None
    # A computer without a secret store: the token is gone after a crash of the engine.
    world.security.secrets.delete("router/gateway/control_token")
    world.router = world.service()
    world.router.start()
    assert running(world) != before
    assert not psutil.pid_exists(before)


def test_no_gateway_stays_behind_when_the_app_closes_at_once(
    world: World, gateway_port: int
) -> None:
    world.router.start()
    world.router.stop()
    here = str(world.folder / "gateway")
    left = [p for p in psutil.process_iter() if _runs_in(p, here)]
    assert left == []


def _runs_in(process: psutil.Process, folder: str) -> bool:
    try:
        return "nx_gateway" in process.cmdline() and any(
            file.path.startswith(folder) for file in process.open_files()
        )
    except psutil.Error:
        return False


def test_the_port_can_change_while_it_runs(world: World, gateway_port: int) -> None:
    world.router.start()
    running(world)
    port = free_port()
    world.router.change_listen(port, network_access=False)
    running(world)
    assert httpx.get(f"http://127.0.0.1:{port}/health", trust_env=False).json() == {"status": "ok"}


def test_a_policy_decides_as_a_whole_and_a_return_counts_at_once(
    world: World, models: tuple[ModelServer, ModelServer], gateway_port: int
) -> None:
    usual, passed = (
        world.add_model(server.base_url, name=f"Sample: {server.name}", region="local")
        for server in models
    )
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    agent_id = world.add_agent(usual)
    _, key = world.router.add_key(agent_id)
    world.router.start()
    running(world)

    def answered_by(task: str) -> str:
        return name_of_answer(ask(world, agent_id, key, task))

    # Two tasks that always change together. Many requests run while the policy changes.
    policies = world.router.routing.policies
    first = policies.active()
    tasks = tuple(RoutingTask(name=name, line_id=CLAIMS_LINE_ID) for name in ("a", "b"))
    rules = tuple(
        RoutingRule(id=t.name, name=t.name, when=RoutingMatch(tasks=(t.name,)), models=(passed,))
        for t in tasks
    )
    policies.save_draft(RoutingPolicy(tasks=tasks, rules=rules), revision=None)
    done = threading.Event()

    def keep_asking(task: str) -> None:
        while not done.is_set():
            answered_by(task)

    with ThreadPoolExecutor(4) as pool:
        asking = [pool.submit(keep_asking, task) for task in ("a", "b", "a", "b")]
        time.sleep(0.3)
        second = world.router.activate_draft(revision=1, reason="Sample")
        assert (answered_by("a"), answered_by("b")) == ("second", "second")
        time.sleep(0.3)
        began = time.monotonic()
        world.router.return_to(first.id)
        assert (answered_by("a"), answered_by("b")) == ("first", "first")
        assert time.monotonic() - began < 5
        done.set()
        for one in asking:
            one.result(timeout=20)
    assert answered_by("nobody knows it") == "first"

    def all_stored() -> bool:
        status = world.router.status()
        return status.waiting_entries == 0 and world.router.routing.task_traffic().requests > 0

    until(all_stored)
    entries = world.router.list_decisions(limit=200).items
    expected = {first.id: usual, second.id: passed}
    seen = {e.decision.policy_version_id for e in entries}
    assert seen == {first.id, second.id}
    for entry in entries:
        assert entry.result is Result.ANSWERED
        assert entry.decision.target_id == expected[entry.decision.policy_version_id]
    # Counted since the last change: the first policy knows no task at all.
    traffic = world.router.routing.task_traffic()
    assert traffic.unknown_task == traffic.requests


def test_a_false_task_does_not_open_another_model(
    world: World, models: tuple[ModelServer, ModelServer], gateway_port: int
) -> None:
    usual, passed = (
        world.add_model(server.base_url, name=f"Sample: {server.name}", region="local")
        for server in models
    )
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    agent_id = world.add_agent(usual)
    claims, other = RoutingTask(name="claims", line_id=CLAIMS_LINE_ID), RoutingTask(name="other")
    rule = RoutingRule(id="r", name="Claims", models=(passed,))
    world.router.routing.policies.save_draft(
        RoutingPolicy(tasks=(claims, other), rules=(rule,)), revision=None
    )
    world.router.activate_draft(revision=1, reason="Sample")
    _, free = world.router.add_key(agent_id)
    _, bound = world.router.add_key(agent_id, KeyValues(tasks=("other",)))
    world.router.start()
    running(world)

    def answered_by(key: str) -> str:
        return name_of_answer(ask(world, agent_id, key, "claims"))

    assert (answered_by(free), answered_by(bound)) == ("second", "first")


def test_the_next_model_answers_while_the_first_is_off(
    world: World, models: tuple[ModelServer, ModelServer], gateway_port: int
) -> None:
    first, second = models
    usual = world.add_model(first.base_url, name="Sample: usual")
    passed = world.add_model(second.base_url, name="Sample: passed")
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    agent_id = world.add_agent(usual)
    _, key = world.router.add_key(agent_id)
    document = RoutingPolicy(
        tasks=(RoutingTask(name="claims", line_id=CLAIMS_LINE_ID),),
        rules=(RoutingRule(id="r", name="Sample rule", models=(passed,)),),
        fallback=RoutingFallback(repeats=0),
    )
    draft = world.router.routing.policies.save_draft(document, revision=None)
    world.router.activate_draft(revision=draft.revision, reason="Sample")
    world.router.start()
    running(world)
    assert name_of_answer(ask(world, agent_id, key, "claims")) == "second"
    assert world.router.status().paused_models == ()

    second.shutdown()
    second.server_close()
    for _ in range(7):
        assert name_of_answer(ask(world, agent_id, key, "claims")) == "first"
    (pause,) = world.router.status().paused_models
    assert (pause.target_id, pause.error_code) == (passed, "router.model_unreachable")
    assert pause.errors_in_a_row == 5
    assert 0 < (pause.next_trial_at - datetime.now(UTC)).total_seconds() < 31

    entries = until(lambda: _entries(world, 8))
    newest = entries[0]
    assert newest.result is Result.ANSWERED_BY_FALLBACK
    assert newest.decision.target_id == usual
    assert [(c.target_id, c.verdict, c.reason_code) for c in newest.decision.candidates] == [
        (passed, Verdict.FAILED, "router.model_paused"),
        (usual, Verdict.CHOSEN, "router.usual_model"),
    ]
    by_fallback = DecisionFilter(results=frozenset({Result.ANSWERED_BY_FALLBACK}))
    assert len(world.router.list_decisions(by_fallback).items) == 7
    # They are answers, so they do not count as errors.
    assert sum(group.failed for group in world.router.usage()) == 0


def test_the_app_asks_one_model_through_the_gateway(
    world: World, models: tuple[ModelServer, ...], gateway_port: int
) -> None:
    """The way of a test of the confidence value. It leaves no entry in the log."""
    model = world.add_model(models[0].base_url)
    world.add_agent(model)
    question = {"messages": [{"role": "user", "content": ASKED}], "max_tokens": 50}
    with pytest.raises(NoGatewayError, match="not started"):
        world.router._ask(model, question)
    world.router.start()
    running(world)
    told = world.router._ask(model, question)
    assert (told["text"], told["confidence"]) == (f"{models[0].name} {ANSWERED}", None)
    assert (told["input_tokens"], told["output_tokens"]) == (1_000, 100)
    assert models[0].asked[-1][1]["messages"] == question["messages"]
    with pytest.raises(ModelGaveNoAnswerError):
        world.router._ask("gone", question)
    assert not world.router.list_decisions(DecisionFilter()).items


# Copies for `traces`


def _ask_with(world: World, agent_id: str, key: str, headers: dict[str, str]) -> int:
    return httpx.post(
        f"{world.router.get_agent(agent_id).address}/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": ASKED}]},
        headers={"authorization": f"Bearer {key}", **headers},
        trust_env=False,
        timeout=20,
    ).status_code


def test_copies_go_from_the_gateway_to_traces_and_nowhere_else(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    _, key = world.router.add_key(agent_id)
    world.traces.rules = {agent_id: CaptureRule(agent_id=agent_id, needs_yes=True)}
    world.router.start()
    running(world)

    assert _ask_with(world, agent_id, key, {}) == 200
    assert _ask_with(world, agent_id, key, {"x-nx-consent": "yes", "x-nx-keep-days": "3"}) == 200
    assert _ask_with(world, agent_id, key, {"x-nx-consent": "withdrawn", "x-nx-user": "A"}) == 200

    def handed() -> bool:
        return len([d for d in world.traces.deliveries if d.withdrawals]) == 1

    until(handed)
    (request,) = [r for d in world.traces.deliveries for r in d.requests]
    assert request.request["messages"][0]["content"] == ASKED
    assert request.answer is not None
    assert ANSWERED in request.answer["content"]
    assert (request.consent, request.keep_days) == (ConsentSign.YES, 3)
    until(lambda: world.traces.left_out[LeftOut.NO_CONSENT] == 2)

    world.router.stop()
    for path in world.folder.rglob("*"):
        content = path.read_bytes() if path.is_file() else b""
        for marker in (ASKED, ANSWERED):
            assert marker.encode() not in content, path


def test_a_problem_of_traces_never_stops_the_gateway(world: World) -> None:
    def broken() -> None:
        raise RuntimeError("made up")

    world.traces.capture_rules = broken  # type: ignore[method-assign,assignment]
    assert capture_of(world.traces) == {}
