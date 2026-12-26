"""What a team server tells the monitoring tools of the customer: traces, metrics and logs (NFR-14, E02.5).

- **Traces** go to one address, over OTLP, and only when the customer names it.
- **Metrics** are read by Prometheus at a port of their own, and only when the customer opens it.
- **Logs** go to the output of the pod, one JSON object for each line (`server_log.py`).

None of them holds a word of a prompt, an answer or a document. A trace and a metric hold IDs, counts and times. The
requests of agents are told from the log entries of the gateways, after the answer, so telemetry never slows a request.
When the address of the traces does not answer, at most `MAX_WAITING` spans wait, and later ones take the place of the
oldest.

The desktop app does not have the packages that this file needs, so whatever also runs there imports it only when a
team server starts.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, make_server

from prometheus_client import CollectorRegistry, Counter, Histogram, make_wsgi_app
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.exposition import ThreadingWSGIServer

from . import outside
from .own_certificate import OwnCertificate
from .pipes import EVERYWHERE
from .server_log import current_trace
from .web import route_of

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import ReadableSpan
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from .settings import TelemetrySettings

log = logging.getLogger(__name__)
request_log = logging.getLogger("nx.requests")

MAX_WAITING = 2048
"""Spans that wait for their address, as in OpenTelemetry itself."""
SEND_SECONDS = 5.0
END_SECONDS = 5.0
"""How long the end of the server may wait for the last spans."""
SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)
ANSWERED = ("answered", "answered_by_fallback")
FAILED = ("failed", "interrupted")
"""What counts against us. A refused request was answered as the customer's rules want it, and a caller who hangs up
is not an error either."""

_TRACEPARENT = re.compile(r"[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}(?:-.*)?")


@dataclass(frozen=True, slots=True)
class Gauge:
    """A figure that is looked up when Prometheus asks."""

    name: str
    about: str
    look: Callable[[], Iterable[tuple[Mapping[str, str], float]]]
    labels: tuple[str, ...] = ()


def read_traceparent(text: str | None) -> tuple[str, str] | None:
    """The trace and the span of the caller. See https://www.w3.org/TR/trace-context/."""
    found = _TRACEPARENT.fullmatch((text or "").strip())
    if not found or text.startswith("ff") or not int(found[1], 16) or not int(found[2], 16):  # type: ignore[union-attr]
        return None
    return found[1], found[2]


class _Door(ThreadingWSGIServer):
    """The port for Prometheus. The library has one too, but it would read a certificate only once."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Such as somebody who does not know the certificate, or who speaks HTTP to a port with HTTPS.
        log.debug("A connection to the port for Prometheus ended early", exc_info=True)


class _Asked(WSGIRequestHandler):
    timeout = 10
    """Seconds. Whoever connects and says nothing keeps no thread for longer."""

    def log_message(self, format: str, *args: Any) -> None:
        """Say nothing. Prometheus asks every few seconds."""


class Telemetry:
    """Everything that leaves this server about its own work."""

    def __init__(
        self,
        settings: TelemetrySettings,
        *,
        installation: str,
        version: str,
        address: str = EVERYWHERE,
        certificate: Path | None = None,
    ) -> None:
        """With the folder of a certificate, Prometheus has to ask with HTTPS."""
        self._settings, self._address = settings, address
        self._folder = certificate
        self._certificate: OwnCertificate | None = None
        self._traces = _Traces(settings, installation, version) if settings.traces_to else None
        self._gauges: list[Gauge] = []
        self._told: dict[str, int] = {}
        """The last log entry that we know from each start of a gateway."""
        self._door: Any = None
        self.registry = registry = CollectorRegistry()
        registry.register(self)  # type: ignore[arg-type]
        model = ("model", "agent")
        self._requests = Counter(
            "nx_requests",
            "Requests of agents, by how they ended.",
            (*model, "result"),
            registry=registry,
        )
        self._seconds = Histogram(
            "nx_request_seconds",
            "From the request to the end of the answer.",
            model,
            buckets=SECONDS,
            registry=registry,
        )
        self._first = Histogram(
            "nx_first_token_seconds",
            "From the request to the first token.",
            model,
            buckets=SECONDS,
            registry=registry,
        )
        self._added = Histogram(
            "nx_gateway_added_seconds",
            "What the gateway itself added to a request.",
            buckets=SECONDS,
            registry=registry,
        )
        self._tokens = Counter(
            "nx_tokens",
            "Tokens of the requests of agents.",
            (*model, "direction"),
            registry=registry,
        )
        self._calls = Counter(
            "nx_api_requests",
            "Requests to the API of the server.",
            ("method", "route", "status"),
            registry=registry,
        )
        self._call_seconds = Histogram(
            "nx_api_request_seconds",
            "The time of a request to the API.",
            ("route",),
            buckets=SECONDS,
            registry=registry,
        )

    # --- Start and stop ---

    def start(self) -> None:
        """Open the port for Prometheus, if the customer wants it."""
        if self._settings.metrics_port:
            self._door = make_server(
                self._address,
                self._settings.metrics_port,
                make_wsgi_app(self.registry),
                _Door,
                handler_class=_Asked,
            )
            if self._folder:
                self._certificate = OwnCertificate(self._folder)
                self._certificate.keep_looking()
                # The thread of each request says hello by itself, so that nobody can keep the others waiting.
                self._door.socket = self._certificate.context.wrap_socket(
                    self._door.socket, server_side=True, do_handshake_on_connect=False
                )
            threading.Thread(target=self._door.serve_forever, name="metrics", daemon=True).start()

    def stop(self) -> None:
        """Send what waits, for a few seconds at most."""
        if self._door:
            self._door.shutdown()
            self._door.server_close()
        if self._certificate:
            self._certificate.stop()
        if self._traces:
            self._traces.stop()

    def watch(self, *gauges: Gauge) -> None:
        """Add figures that only another part knows."""
        self._gauges.extend(gauges)

    # --- The requests of agents ---

    def entries(self, instance: str, entries: Sequence[Mapping[str, Any]]) -> None:
        """Tell about these entries from the log of a gateway. An entry that comes again counts once."""
        last = self._told.get(instance, 0)
        for entry in entries:
            if entry["number"] > last and "result" in entry:
                try:
                    self._request(entry)
                except Exception:
                    log.exception("A request could not be told to the monitoring tools")
        if entries:
            self._told[instance] = max(last, entries[-1]["number"])

    def _request(self, entry: Mapping[str, Any]) -> None:
        if entry.get("is_test"):
            return
        names = (entry.get("target_id") or "", entry.get("agent_id") or "")
        result = str(entry["result"])
        self._requests.labels(*names, result).inc()
        for histogram, key in ((self._seconds, "total_ms"), (self._first, "first_token_ms")):
            if (value := entry.get(key)) is not None:
                histogram.labels(*names).observe(value / 1000)
        if (added := entry.get("added_ms")) is not None:
            self._added.observe(added / 1000)
        for direction in ("input", "output"):
            if count := entry.get(f"{direction}_tokens"):
                self._tokens.labels(*names, direction).inc(count)
        trace, about = trace_of(entry), _about(entry)
        request_log.info("A request ended", extra={"trace_id": trace, "facts": about})
        if self._traces:
            self._traces.request(entry, trace, about)

    # --- The API ---

    def called(
        self,
        method: str,
        route: str,
        status: int,
        began: int,
        trace: str,
        parent: str | None,
        span: str,
    ) -> None:
        """Tell about one request to the API."""
        ended = time.time_ns()
        self._calls.labels(method, route, str(status)).inc()
        self._call_seconds.labels(route).observe((ended - began) / 1e9)
        if self._traces:
            facts: dict[str, Any] = {"http.request.method": method, "http.route": route}
            facts["http.response.status_code"] = status
            name, failed = f"{method} {route}", status >= 500
            self._traces.span(
                name, trace, span, parent, began, ended, facts, kind="server", failed=failed
            )

    # --- What Prometheus reads ---

    def collect(self) -> Iterator[GaugeMetricFamily]:
        """Look up the figures of now. One that cannot be found is left out."""
        if self._traces:
            yield GaugeMetricFamily(
                "nx_spans_dropped",
                "Spans that nobody got, since the start of the server.",
                self._traces.dropped,
            )
        for gauge in self._gauges:
            family = GaugeMetricFamily(gauge.name, gauge.about, labels=gauge.labels)
            try:
                for labels, value in gauge.look():
                    family.add_metric([labels[name] for name in gauge.labels], value)
            except Exception as error:
                log.warning("The figure %s cannot be found: %s", gauge.name, type(error).__name__)
                continue
            yield family


def trace_of(entry: Mapping[str, Any]) -> str:
    """The trace of a request: that of the caller, or the ID of the request, which every answer carries."""
    return entry.get("trace_id") or str(entry["id"]).replace("-", "")


def _about(entry: Mapping[str, Any]) -> dict[str, Any]:
    """What a tool outside may know about a request. A name that is not here stays inside."""
    names = {
        "id": "nx.request_id",
        "project_id": "nx.project_id",
        "agent_id": "nx.agent_id",
        "target_id": "nx.model_id",
        "version_id": "nx.version_id",
        "endpoint_id": "nx.endpoint_id",
        "result": "nx.result",
        "error_code": "error.type",
        "status": "http.response.status_code",
        "input_tokens": "gen_ai.usage.input_tokens",
        "output_tokens": "gen_ai.usage.output_tokens",
        "total_ms": "nx.total_ms",
        "first_token_ms": "nx.first_token_ms",
        "added_ms": "nx.added_ms",
        "streamed": "nx.streamed",
    }
    return {new: entry[old] for old, new in names.items() if entry.get(old) is not None}


class _Traces:
    """Sends spans in groups, in a thread of its own."""

    def __init__(self, settings: TelemetrySettings, installation: str, version: str) -> None:
        # Only a server that sends traces loads these libraries. They connect in `export` below, and
        # only to the address that the admin of the server names, see `outside.py`.
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult

        address = f"{settings.traces_to.rstrip('/')}/v1/traces"
        host = urlsplit(address).hostname or ""
        exporter = OTLPSpanExporter(
            address,
            certificate_file=os.environ.get("SSL_CERT_FILE"),
            headers=dict(settings.headers),
            timeout=SEND_SECONDS,
        )
        # It would write a line for each span that it drops. We say once that the address is gone.
        logging.getLogger("opentelemetry").setLevel(logging.CRITICAL)
        send = exporter.export
        self.dropped = 0
        self._waiting = 0
        self._count = threading.Lock()
        self._works = True

        def export(spans: Sequence[ReadableSpan]) -> SpanExportResult:
            with self._count:
                self._waiting -= len(spans)
            result = SpanExportResult.FAILURE
            try:
                with outside.connecting(host):
                    result = send(spans)
            finally:
                works = result is SpanExportResult.SUCCESS
                with self._count:
                    self.dropped += 0 if works else len(spans)
                if works != self._works:
                    self._works = works
                    log.warning(
                        "The address for traces %s",
                        "answers again" if works else "does not take them",
                    )
            return result

        exporter.export = export  # type: ignore[method-assign]
        self._processor = BatchSpanProcessor(
            exporter, max_queue_size=MAX_WAITING, schedule_delay_millis=2000
        )
        about = {"service.namespace": "nx", "service.version": version}
        self._resources = {
            name: Resource(
                {**about, "service.name": f"nx-{name}", "service.instance.id": installation}
            )
            for name in ("gateway", "engine")
        }

    def stop(self) -> None:
        """Send what waits. The end of the server does not wait for an address that is gone."""
        ending = threading.Thread(target=self._processor.shutdown, name="last_spans", daemon=True)
        ending.start()
        ending.join(END_SECONDS)

    def request(self, entry: Mapping[str, Any], trace: str, about: dict[str, Any]) -> None:
        """A request of an agent, with one span for each model that was asked."""
        span = span_of(entry)
        began = _nanoseconds(entry["at"])
        ended = began + round((entry.get("total_ms") or 0) * 1e6)
        failed = str(entry["result"]) in FAILED
        parent = entry.get("parent_span_id")
        name = f"{entry.get('operation') or 'request'}"
        self.span(
            name, trace, span, parent, began, ended, about, "server", "gateway", failed=failed
        )
        for asked in entry.get("asked") or ():
            its = {"nx.model_id": asked["target_id"]}
            if error := asked.get("error_code"):
                its["error.type"] = error
            start = began + round(asked["after_ms"] * 1e6)
            end = start + round(asked["total_ms"] * 1e6)
            self.span(
                f"ask {asked['target_id']}",
                *(trace, asked["span_id"], span, start, end, its, "client", "gateway"),
                failed=bool(error),
            )

    def span(
        self,
        name: str,
        trace: str,
        span: str,
        parent: str | None,
        began: int,
        ended: int,
        facts: Mapping[str, Any],
        kind: str = "server",
        service: str = "engine",
        *,
        failed: bool = False,
    ) -> None:
        from opentelemetry.sdk.trace import ReadableSpan
        from opentelemetry.trace import SpanContext, SpanKind, TraceFlags
        from opentelemetry.trace.status import Status, StatusCode

        def context(its: str) -> SpanContext:
            flags = TraceFlags(TraceFlags.SAMPLED)
            return SpanContext(int(trace, 16), int(its, 16), is_remote=False, trace_flags=flags)

        with self._count:
            if self._waiting >= MAX_WAITING:
                self.dropped += 1  # The oldest one makes room.
            else:
                self._waiting += 1
        self._processor.on_end(
            ReadableSpan(
                name,
                context(span),
                context(parent) if parent else None,
                self._resources[service],
                dict(facts),
                kind=SpanKind.SERVER if kind == "server" else SpanKind.CLIENT,
                status=Status(StatusCode.ERROR if failed else StatusCode.UNSET),
                start_time=began,
                end_time=ended,
            )
        )


def span_of(entry: Mapping[str, Any]) -> str:
    """The span of the gateway, which it also tells the model."""
    return str(entry.get("span_id") or sha256(str(entry["id"]).encode()).hexdigest()[:16])


def _nanoseconds(at: str) -> int:
    return round(datetime.fromisoformat(at).timestamp() * 1e9)


class Watched:
    """Stands in front of the API and tells about each request. An answer can be a stream."""

    def __init__(self, app: ASGIApp, *, telemetry: Telemetry, quiet: tuple[str, ...]) -> None:
        self._app, self._telemetry, self._quiet = app, telemetry, quiet

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Called by the server for each request."""
        if scope["type"] != "http" or scope["path"].startswith(self._quiet):
            await self._app(scope, receive, send)
            return
        given = {key: value for key, value in scope["headers"] if key == b"traceparent"}
        caller = read_traceparent(given.get(b"traceparent", b"").decode("latin-1"))
        trace, parent = caller or (secrets.token_hex(16), None)
        span, status, began = secrets.token_hex(8), 500, time.time_ns()

        async def pass_on(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [*message["headers"], (b"x-trace-id", trace.encode())]
            await send(message)

        # It stays, because an unexpected error is noted further out. Each request has a context of its own.
        current_trace.set(trace)
        try:
            await self._app(scope, receive, pass_on)
        finally:
            self._telemetry.called(
                scope["method"], route_of(scope), status, began, trace, parent, span
            )
