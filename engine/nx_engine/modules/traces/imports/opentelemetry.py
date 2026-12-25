"""Files of OpenTelemetry: lines of JSON, as the exporter to a file writes them.

The file: https://opentelemetry.io/docs/specs/otel/protocol/file-exporter/
The attributes for models: https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/
Older programs number each message, such as ``gen_ai.prompt.0.content``. Some write the messages
into an event of the span and not into the span itself.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from nx_engine.contracts.traces import Origin
from nx_engine.modules.traces.imports.entries import (
    Entry,
    Field,
    Layout,
    Skipped,
    Unit,
    count,
    mapping_of,
    milliseconds,
    text_of,
)
from nx_engine.modules.traces.imports.files import NotAnImportError
from nx_engine.modules.traces.imports.messages import parsed

#: The newest version whose description was read for this program.
KNOWN = (1, 41, 0)
_SCHEMA = re.compile(r"/schemas/(?:[a-z-]+/)?(\d+)\.(\d+)\.(\d+)$")
_VERSION = re.compile(r"\d[\w.+-]{0,30}$")
_NUMBERED = re.compile(r"gen_ai\.(prompt|completion)\.(\d+)\.(role|content|finish_reason)$")
_NO_CALLS = frozenset(
    {"invoke_agent", "create_agent", "execute_tool", "embeddings", "invoke_workflow", "retrieval"}
)
_ERROR = 2
_OLD_EVENTS = {
    "gen_ai.system.message": "system",
    "gen_ai.user.message": "user",
    "gen_ai.assistant.message": "assistant",
    "gen_ai.tool.message": "tool",
}


class UnknownVersionError(NotAnImportError):
    code = "traces.file_version_unknown"
    next_step = "Export the traces with an older version, or tell us that you need this one."

    def __init__(self, version: str) -> None:
        super().__init__(
            f"This file follows version {version} of the conventions of OpenTelemetry. The app"
            f" knows them up to version {'.'.join(str(part) for part in KNOWN)}."
        )
        self.version = version


def layout_of(first: Mapping[str, Any]) -> Layout | None:
    if "resourceSpans" not in first:
        for name, what in (("resourceLogs", "logs"), ("resourceMetrics", "metrics")):
            if name in first:
                raise NotAnImportError(
                    f"This file of OpenTelemetry has {what} and no traces.",
                    next_step="Choose the file with the traces.",
                )
        return None
    return Layout(
        id="opentelemetry.spans",
        origin=Origin.OPENTELEMETRY,
        label="OpenTelemetry: traces",
        entries=_spans,
        defaults={
            Field.INPUT: ("/input",),
            Field.OUTPUT: ("/output",),
            Field.CONVERSATION: ("/gen_ai.conversation.id", "/session.id"),
            Field.USER: ("/user.id", "/enduser.id"),
            Field.MODEL: ("/gen_ai.response.model", "/gen_ai.request.model"),
            Field.CONSENT: ("/consent",),
        },
    )


def _spans(items: Iterator[Mapping[str, Any]]) -> Iterator[Entry | Skipped]:
    for item in items:
        for resource in _list(item.get("resourceSpans")):
            for scope in _list(resource.get("scopeSpans")):
                schema = text_of(scope.get("schemaUrl")) or text_of(resource.get("schemaUrl"))
                for span in _list(scope.get("spans")):
                    yield _span(span, schema)


def _span(span: Mapping[str, Any], schema: str) -> Entry | Skipped:
    start, end = _time(span.get("startTimeUnixNano")), _time(span.get("endTimeUnixNano"))
    span_id, trace_id = text_of(span.get("spanId")), text_of(span.get("traceId"))
    if start is None or not span_id or not trace_id:
        return Skipped()
    fields = attributes(span.get("attributes"))
    events = [
        (text_of(e.get("name")), attributes(e.get("attributes"))) for e in _list(span.get("events"))
    ]
    for _, more in events:
        fields |= {name: value for name, value in more.items() if name.startswith("gen_ai.")}
    about_models = any(name.startswith("gen_ai.") for name in fields)
    if about_models:
        _check_version(schema)
    fields["name"] = text_of(span.get("name"))
    given, answered = _said(fields, events)
    if given is not None:
        fields["input"] = given
    if answered is not None:
        fields["output"] = answered
    units = set()
    if about_models and fields.get("gen_ai.operation.name") not in _NO_CALLS:
        units.add(Unit.CALLS)
    if not text_of(span.get("parentSpanId")):
        units.add(Unit.RUNS)
    reasons = fields.get("gen_ai.response.finish_reasons")
    return Entry(
        id=f"{trace_id}/{span_id}",
        trace_id=trace_id,
        at=start,
        units=frozenset(units),
        fields=fields,
        failed=mapping_of(span.get("status")).get("code") in (_ERROR, "STATUS_CODE_ERROR"),
        finish_reason=str(reasons[0]) if isinstance(reasons, list) and reasons else None,
        input_tokens=count(
            fields.get("gen_ai.usage.input_tokens", fields.get("gen_ai.usage.prompt_tokens"))
        ),
        output_tokens=count(
            fields.get("gen_ai.usage.output_tokens", fields.get("gen_ai.usage.completion_tokens"))
        ),
        total_ms=milliseconds(start, end),
    )


def _check_version(schema: str) -> None:
    if not schema:
        return  # Many programs do not say it. Then the names of the attributes decide.
    if (found := _SCHEMA.search(schema)) is None:
        name = _VERSION.search(schema.rsplit("/", 1)[-1])
        raise UnknownVersionError(name.group() if name else "without a number")
    version = tuple(int(part) for part in found.groups())
    if version[0] != KNOWN[0] or version > KNOWN:
        raise UnknownVersionError(".".join(found.groups()))


def _said(
    fields: Mapping[str, Any], events: Sequence[tuple[str, Mapping[str, Any]]]
) -> tuple[object, object]:
    """The question and the answer, wherever this version of the conventions puts them."""
    given: Any = parsed(fields.get("gen_ai.input.messages", fields.get("input.value")))
    answered: Any = parsed(fields.get("gen_ai.output.messages", fields.get("output.value")))
    if given is None and "gen_ai.prompt" in fields:
        given = parsed(fields["gen_ai.prompt"])
    if answered is None and "gen_ai.completion" in fields:
        answered = parsed(fields["gen_ai.completion"])
    numbered: dict[str, dict[int, dict[str, Any]]] = defaultdict(lambda: defaultdict(dict))
    for name, value in fields.items():
        if match := _NUMBERED.match(name):
            side, number, what = match.groups()
            numbered[side][int(number)][what] = value
    if given is None and numbered["prompt"]:
        given = [it for _, it in sorted(numbered["prompt"].items())]
    if answered is None and numbered["completion"]:
        answered = min(numbered["completion"].items())[1]
    old = [
        {"role": _OLD_EVENTS[name], "content": more.get("content")}
        for name, more in events
        if name in _OLD_EVENTS and more.get("content")
    ]
    if given is None and old:
        given = old
    if answered is None:
        choices = [parsed(more.get("message")) for name, more in events if name == "gen_ai.choice"]
        answered = next((choice for choice in choices if choice), None)
    orders = parsed(fields.get("gen_ai.system_instructions"))
    if given is not None and orders:
        messages = given if isinstance(given, list) else [{"role": "user", "content": given}]
        given = [{"role": "system", "content": orders}, *messages]
    return given, answered


def attributes(value: object) -> dict[str, Any]:
    return {
        text_of(item.get("key")): _value(item.get("value"))
        for item in _list(value)
        if item.get("key")
    }


def _value(value: object) -> Any:
    """https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding: numbers are texts."""
    for kind, content in mapping_of(value).items():
        if kind == "intValue":
            return count(content) if count(content) is not None else text_of(content)
        if kind == "arrayValue":
            return [_value(item) for item in _list(mapping_of(content).get("values"))]
        if kind == "kvlistValue":
            return attributes(mapping_of(content).get("values"))
        if kind in ("stringValue", "boolValue", "doubleValue"):
            return content
    return None


def _time(value: object) -> datetime | None:
    nanoseconds = text_of(value)
    if not nanoseconds.isdecimal() or not 0 < int(nanoseconds) < 10**20:
        return None
    seconds, rest = divmod(int(nanoseconds), 10**9)
    return datetime.fromtimestamp(seconds, UTC).replace(microsecond=rest // 1000)


def _list(value: object) -> list[Mapping[str, Any]]:
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, Mapping)]
