"""Marker data on the whole way: an agent, a real gateway process, the clean-up of `curation`,
and then every file, table and log of the workspace (the first acceptance criterion).
ALL VALUES ARE MADE UP.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.curation import Curation
from nx_engine.core import db, registry
from nx_engine.core.settings import Settings
from nx_engine.modules.traces.wiring import service

MARKERS = {
    "email": "zebra.marker@example.invalid",
    "account": "DE89 3704 0044 0532 0130 00",
    "card": "4111 1111 1111 1111",
    "phone": "+49 30 901820 4711",
    "no consent": "giraffe.marker@example.invalid",
    "user": "user-marker-okapi",
    "conversation": "talk-marker-okapi",
    "picture": "picture-marker-quagga",
}
PICTURE = "data:image/png;base64," + base64.b64encode(MARKERS["picture"].encode()).decode()
YES = {"x-nx-consent": "yes"}
PERSON = {"x-nx-user": MARKERS["user"], "x-nx-conversation": MARKERS["conversation"]}


class Echo(BaseHTTPRequestHandler):
    """A stand-in model. It repeats what it was told, so that the values are in the answer, too."""

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
        text = f"SAMPLE answer to: {json.dumps(asked['messages'][-1]['content'])}"
        self.send_response(200)
        if asked.get("stream"):
            # It breaks off in the middle: there is no end of the stream.
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            delta = {"index": 0, "delta": {"role": "assistant", "content": text}}
            self.wfile.write(f"data: {json.dumps({'id': 's', 'choices': [delta]})}\n\n".encode())
            return
        message = {"role": "assistant", "content": text}
        choice = {"index": 0, "finish_reason": "stop", "message": message}
        body = json.dumps({"id": "s", "object": "chat.completion", "choices": [choice]}).encode()
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """`router`, `curation` and `security` are the real ones here."""
    parts = {"traces", "router", "curation", "security", "projects", "catalogue"}
    return replace(settings, enable_modules=frozenset(parts), disable_modules=frozenset())


@pytest.fixture
def model() -> Iterator[int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def until(check: Callable[[], bool], seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.05)


class Agent:
    """An agent of a made-up project, with capture for those who say yes."""

    def __init__(self, client: TestClient, model_port: int) -> None:
        self.client = client
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.call("PUT", "router/gateway", {"port": port, "network_access": False})
        project = {"name": "Sample", "business_unit": "Claims", "owner_name": "Sample Person"}
        self.project_id = self.call("POST", "projects", project)["id"]
        place = {"purpose": "model_call", "host": "127.0.0.1", "port": model_port}
        self.call("POST", "security/allowed-addresses", place | {"internal": True})
        models = self.call("GET", "catalogue/models?limit=100")["items"]
        target = {
            "name": "Sample model",
            "kind": "open",
            "model_id": next(it["id"] for it in models if "qwen" in json.dumps(it).lower()),
            "base_url": f"http://127.0.0.1:{model_port}/v1",
            "upstream_model": "sample",
        }
        target_id = self.call("POST", "router/targets", target)["target"]["id"]
        values = {"name": "Sample agent", "project_id": self.project_id, "model": target_id}
        self.id = self.call("POST", "router/agents", values)["agent"]["id"]
        self.key = self.call("POST", f"router/agents/{self.id}/keys", {})["key"]
        until(lambda: self.call("GET", "router/gateway")["state"] == "running")
        [found] = self.call("GET", "router/agents")
        self.address = found["agent"]["address"]
        capture = {"is_on": True, "needs_yes": True, "keep_days": 14, "local_only": True}
        self.call("PUT", f"traces/agents/{self.id}/capture", capture)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        answer = self.client.request(method, f"/api/v1/{path}", json=body)
        assert answer.is_success, (path, answer.text)
        return answer.json()

    def ask(self, content: Any, headers: dict[str, str], **more: Any) -> int:
        """Never the value itself in the output of the test, only the status."""
        body = {"model": "auto", "messages": [{"role": "user", "content": content}], **more}
        return httpx.post(
            f"{self.address}/chat/completions",
            json=body,
            headers={"authorization": f"Bearer {self.key}", **headers},
            trust_env=False,
            timeout=30,
        ).status_code

    def counts(self) -> dict[str, Any]:
        found: dict[str, Any] = self.call("GET", f"traces/counts?project_id={self.project_id}")
        return found


def test_marker_data_are_nowhere_in_the_workspace(
    client: TestClient, settings: Settings, model: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="nx_engine")
    agent = Agent(client, model)
    # The gateway learns within a few seconds that this agent is captured.
    until(lambda: agent.ask("Is it on?", {}) == 200 and bool(agent.counts()["left_out"]))
    before = agent.counts()["left_out"]["no_consent"]

    long = "Please tell me which papers I have to send for the storm damage at my house."
    of_all = ", ".join(MARKERS[name] for name in ("email", "account", "card", "phone"))
    parts = [
        {"type": "text", "text": f"{long} My card is {MARKERS['card']}."},
        {"type": "image_url", "image_url": {"url": PICTURE}},
    ]
    assert agent.ask(f"{long} I am {of_all}.", YES | PERSON) == 200
    assert agent.ask(parts, YES) == 200
    assert agent.ask(f"{long} Write to {MARKERS['email']}.", YES, stream=True) == 200
    assert agent.ask(f"{long} I am {MARKERS['no consent']}.", {}) == 200
    assert agent.ask(f"{long} I am {MARKERS['no consent']}.", {"x-nx-consent": "no"}) == 200
    until(lambda: agent.counts()["stored"] == 3)
    until(lambda: agent.counts()["left_out"]["no_consent"] >= before + 2)
    assert set(agent.counts()["left_out"]) == {"no_consent"}

    items = agent.call("GET", f"traces/items?project_id={agent.project_id}")["items"]
    assert [it["state"] for it in items] == ["cut_off", "complete", "complete"]
    assert "[EMAIL], [BANK_ACCOUNT], [PAYMENT_CARD], [PHONE]" in items[-1]["question"]

    with db.read_session() as session:
        tables = sa.inspect(session.connection()).get_table_names()
        rows = [
            repr(tuple(row))
            for name in tables
            for row in session.execute(sa.select(sa.text("*")).select_from(sa.table(name)))
        ]
    files = [path.read_bytes() for path in settings.data_dir.rglob("*") if path.is_file()]
    written = "\n".join(rows).encode() + b"".join(files) + caplog.text.encode()
    assert b"which papers I have to send" in written, "this looks into the right places"
    for name, value in MARKERS.items():
        content = value.encode()
        forms = [content, value.replace(" ", "").encode(), base64.b64encode(content).rstrip(b"=")]
        forms.append(hashlib.sha256(content).hexdigest().encode())
        assert not [form for form in forms if form in written], name

    # The person takes the yes back.
    assert agent.ask("I take it back.", {"x-nx-consent": "withdrawn"} | PERSON) == 200
    until(lambda: agent.counts()["stored"] == 2)


def test_the_clean_up_breaks_and_the_agent_goes_on(
    client: TestClient, settings: Settings, model: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Agent(client, model)
    until(lambda: agent.ask("Is it on?", {}) == 200 and bool(agent.counts()["left_out"]))

    def broken(*_: object) -> None:
        raise RuntimeError(MARKERS["email"])

    question = "Which papers do I have to send for the storm damage at my house?"
    curation = registry.get(Curation)
    with monkeypatch.context() as change:
        change.setattr(curation, "clean_texts", broken)
        assert agent.ask(question, YES) == 200
        until(lambda: agent.counts()["left_out"].get("cleaning_failed", 0) == 1)
        problem = agent.call("GET", f"traces/agents?project_id={agent.project_id}")["problem"]
        assert problem and MARKERS["email"] not in problem
        # Now the gateway makes no copies any more, and the agent still gets its answers.
        time.sleep(3)
        assert agent.ask(question, YES) == 200
        time.sleep(3)
        assert agent.counts()["stored"] == 0

    service().capture.try_again()  # The app does this by itself once a minute.
    until(lambda: agent.ask(question, YES) == 200 and agent.counts()["stored"] > 0)
