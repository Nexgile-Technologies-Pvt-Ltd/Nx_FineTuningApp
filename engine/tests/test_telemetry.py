"""What a team server tells the monitoring tools of the customer (E02.5)."""

from __future__ import annotations

import io
import json
import logging
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from nx_engine.core import own_certificate, server
from nx_engine.core.api import create_app
from nx_engine.core.ids import new_id
from nx_engine.core.modules import enabled_modules
from nx_engine.core.server_log import JsonLines, use_json
from nx_engine.core.settings import Settings, TelemetrySettings
from nx_engine.core.telemetry import MAX_WAITING, Telemetry, read_traceparent, trace_of
from nx_engine.testing import BASE_URL, write_certificate

SECRET = "Zoë earns 4,200 a month"
"""Made up. It stands for the content of a document."""
CALLER = "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"
TRACEPARENT = f"00-{CALLER[0]}-{CALLER[1]}-01"


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


def eventually[T](look: Callable[[], T], *, seconds: float = 15) -> T:
    end = time.monotonic() + seconds
    while not (found := look()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.05)
    return found


def told(certificate: Path | None = None, **settings: Any) -> Telemetry:
    return Telemetry(
        TelemetrySettings(**settings),
        installation="made/up",
        version="1",
        address="127.0.0.1",
        certificate=certificate,
    )


def entry(number: int = 1, /, **changed: Any) -> dict[str, Any]:
    """An entry from the log of a gateway, as `nx_gateway.log` makes it."""
    usual = {
        "number": number,
        "id": new_id(),
        "at": "2026-12-25T10:00:00+00:00",
        "operation": "chat/completions",
        "project_id": "project-1",
        "agent_id": "agent-1",
        "target_id": "model-1",
        "result": "answered",
        "status": 200,
        "input_tokens": 30,
        "output_tokens": 12,
        "total_ms": 2000.0,
        "first_token_ms": 400.0,
        "added_ms": 3.0,
    }
    return usual | changed


# --- Traces ----------------------------------------------------------------------------------------------------------


def test_a_request_is_followed_from_the_caller_to_the_model(collector: Any) -> None:
    its = told(traces_to=collector.address, headers=(("x-key", "made-up"),))
    asked = [
        {"target_id": "model-0", "span_id": "00f067aa0ba902b7", "after_ms": 2.0, "total_ms": 500.0}
        | {"error_code": "router.model_too_slow"},
        {
            "target_id": "model-1",
            "span_id": "00f067aa0ba902b8",
            "after_ms": 502.0,
            "total_ms": 1490.0,
        },
    ]
    trace, caller = CALLER
    ways = {"trace_id": trace, "parent_span_id": caller, "span_id": "1111111111111111"}
    its.entries("one", [entry(result="answered_by_fallback", asked=asked, **ways)])
    its.stop()
    spans = {span.name: span for _, span in collector.spans}
    assert {service for service, _ in collector.spans} == {"nx-gateway"}
    assert {span.trace_id.hex() for span in spans.values()} == {trace}
    request = spans["chat/completions"]
    assert request.parent_span_id.hex() == caller
    assert request.end_time_unix_nano - request.start_time_unix_nano == 2_000_000_000
    slow, good = spans["ask model-0"], spans["ask model-1"]
    assert slow.parent_span_id == good.parent_span_id == request.span_id
    assert (slow.status.code, good.status.code, request.status.code) == (2, 0, 0)
    assert good.start_time_unix_nano - request.start_time_unix_nano == 502_000_000
    assert collector.keys == {"made-up"}


def test_without_a_trace_of_the_caller_the_id_of_the_request_is_the_trace() -> None:
    one = entry()
    assert trace_of(one) == one["id"].replace("-", "")
    assert read_traceparent(TRACEPARENT) == CALLER
    for wrong in (None, "", "00-1-2-01", f"ff{TRACEPARENT[2:]}", f"00-{'0' * 32}-{CALLER[1]}-01"):
        assert read_traceparent(wrong) is None


def test_a_collector_that_is_gone_slows_nothing_and_what_waits_has_a_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    its = told(traces_to=f"http://127.0.0.1:{free_port()}")
    number = 3 * MAX_WAITING
    began = time.monotonic()
    its.entries("one", [entry(count) for count in range(1, number + 1)])
    each = (time.monotonic() - began) / number
    assert each < 0.002
    began = time.monotonic()
    its.stop()
    assert time.monotonic() - began < 8
    [dropped] = [it for it in its.collect() if it.name == "nx_spans_dropped"]
    assert dropped.samples[0].value >= number - MAX_WAITING
    said = [it.getMessage() for it in caplog.records if it.name == Telemetry.__module__]
    assert said == ["The address for traces does not take them"]


# --- Metrics ---------------------------------------------------------------------------------------------------------


def test_with_a_certificate_prometheus_asks_with_https(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(own_certificate, "LOOK_EVERY", 0.05)
    public, _ = write_certificate(tmp_path / "tls")
    old, port = public.read_text(), free_port()
    its = told(public.parent, metrics_port=port)
    its.start()
    try:
        # Somebody who connects and says nothing keeps nobody waiting.
        with socket.create_connection(("127.0.0.1", port)):
            trusting = ssl.create_default_context(cafile=str(public))
            address = f"127.0.0.1:{port}/metrics"
            assert "nx_requests" in httpx.get(f"https://{address}", verify=trusting).text
            with pytest.raises(httpx.TransportError):
                httpx.get(f"http://{address}")
        write_certificate(tmp_path / "tls")
        eventually(
            lambda: ssl.get_server_certificate(("127.0.0.1", port), timeout=10) not in ("", old)
        )
    finally:
        its.stop()
    assert "Traceback" not in capfd.readouterr().err


def test_prometheus_reads_what_happened_and_each_entry_counts_once() -> None:
    port = free_port()
    its = told(metrics_port=port)
    its.start()
    try:
        batch = [entry(1), entry(2, result="failed", output_tokens=None), entry(3, is_test=True)]
        its.entries("one", batch)
        its.entries("one", batch)  # The engine could not store them, and asked again.
        its.entries("two", [entry(1), {"number": 2, "gap": {}}])
        text = httpx.get(f"http://127.0.0.1:{port}/metrics").text
    finally:
        its.stop()
    names = 'agent="agent-1",model="model-1"'
    assert f'nx_requests_total{{{names},result="answered"}} 2.0' in text
    assert f'nx_requests_total{{{names},result="failed"}} 1.0' in text
    assert 'nx_request_seconds_bucket{agent="agent-1",le="2.5",model="model-1"} 3.0' in text
    assert 'nx_tokens_total{agent="agent-1",direction="output",model="model-1"} 24.0' in text


# --- The whole server ------------------------------------------------------------------------------------------------


def test_the_server_tells_nothing_of_the_content(server_settings: Settings, collector: Any) -> None:
    port = free_port()
    assert server_settings.server
    telemetry = TelemetrySettings(traces_to=collector.address, metrics_port=port)
    settings = replace(server_settings, server=replace(server_settings.server, telemetry=telemetry))
    server.migrate(
        settings, list(enabled_modules(settings.enable_modules, settings.disable_modules))
    )
    lines: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(JsonLines("engine").format(record))

    keep = Keep()
    logging.getLogger().addHandler(keep)
    app = create_app(settings)
    broken = APIRouter()

    @broken.post("/broken/{name}")
    def fail(name: str) -> None:
        raise ValueError(f"cannot read {name}")

    app.include_router(broken)
    headers = {"Authorization": f"Bearer {settings.token}", "traceparent": TRACEPARENT}
    try:
        with TestClient(
            app, "http://nx.example.com", headers=headers, raise_server_exceptions=False
        ) as client:
            eventually(lambda: client.get("/health/ready").is_success)
            made = client.post("/api/v1/hello/greetings", json={"name": SECRET})
            assert made.status_code == 201
            assert made.headers["x-trace-id"] == CALLER[0]
            assert client.post(f"/broken/{SECRET}").status_code == 500
            text = eventually(lambda: _with(port, "nx_ready 1.0"))
    finally:
        logging.getLogger().removeHandler(keep)
    assert (
        'nx_api_requests_total{method="POST",route="/api/v1/hello/greetings",status="201"} 1.0'
        in text
    )
    assert 'route="/broken/{name}",status="500"' in text
    assert "/health/" not in text
    eventually(lambda: any("broken" in span.name for _, span in collector.spans))
    names = {span.name: span for _, span in collector.spans}
    assert names["POST /api/v1/hello/greetings"].trace_id.hex() == CALLER[0]
    assert names["POST /broken/{name}"].status.code == 2
    said = "Unexpected error in POST /broken/{name}"
    [error] = [it for it in map(json.loads, lines) if it["message"] == said]
    assert error["trace_id"] == CALLER[0]
    assert error["error"][0]["kind"] == "ValueError"
    assert "test_telemetry.py" in error["error"][0]["at"][-1]
    for told_outside in (text, str(collector.spans), "\n".join(lines)):
        assert "4,200" not in told_outside


def test_the_libraries_send_nothing_by_themselves(
    settings: Settings, collector: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FastAPI would send every request and the text of errors to an address that it finds in the environment."""
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", collector.address)
    monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "10")
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), BASE_URL, headers=headers) as client:
        assert client.post("/api/v1/hello/greetings", json={"name": SECRET}).is_success
    assert collector.spans == []


def _with(port: int, what: str) -> str:
    text = httpx.get(f"http://127.0.0.1:{port}/metrics").text
    return text if what in text else ""


def test_the_text_of_an_error_is_shown_only_when_the_customer_wants_it() -> None:
    def said(*, content: bool) -> str:
        try:
            raise ValueError(SECRET)
        except ValueError as error:
            record = logging.LogRecord(
                "x", logging.ERROR, "x", 1, "It failed: %s", (error,), (type(error), error, None)
            )
        return JsonLines("engine", content=content).format(record)

    assert "4,200" not in said(content=False)
    assert json.loads(said(content=False))["message"] == "It failed: ValueError"
    assert json.loads(said(content=True))["error"][0]["text"] == SECRET


def test_the_log_holds_no_address_of_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The address of a webhook is a key, and the library for requests notes each one."""
    root = logging.getLogger()
    before = root.level, root.handlers[:]
    monkeypatch.setattr("sys.stderr", said := io.StringIO())
    try:
        use_json("engine")
        transport = httpx.MockTransport(lambda _: httpx.Response(200))
        with httpx.Client(transport=transport) as client:  # egress: never connects
            client.post("https://hooks.example.com/a-made-up-key")
        logging.getLogger("nx_engine").info("something else")
    finally:
        root.setLevel(before[0])
        root.handlers[:] = before[1]
    assert "something else" in said.getvalue()
    assert "a-made-up-key" not in said.getvalue()
