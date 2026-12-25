"""Files of Braintrust: its export of logs to a storage, and the answers of its API.

The fields: ``ProjectLogsEvent`` in https://github.com/braintrustdata/braintrust-openapi, and
https://www.braintrust.dev/docs/admin/automations/export-to-cloud-storage. These files name no
version of their format.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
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
    moment,
    text_of,
)
from nx_engine.modules.traces.imports.messages import parsed

_OBJECTS = ("metadata", "metrics", "span_attributes", "scores", "context")


def layout_of(first: Mapping[str, Any]) -> Layout | None:
    if not ("_xact_id" in first or {"span_id", "root_span_id"} <= first.keys()):
        return None
    return Layout(
        id="braintrust.logs",
        origin=Origin.BRAINTRUST,
        label="Braintrust: logs",
        entries=_events,
        defaults={
            Field.INPUT: ("/input",),
            Field.OUTPUT: ("/output",),
            Field.CONVERSATION: (
                "/metadata/session_id",
                "/metadata/conversation_id",
                "/metadata/thread_id",
            ),
            Field.USER: ("/metadata/user_id", "/metadata/user"),
            Field.MODEL: ("/metadata/model",),
            Field.CONSENT: ("/metadata/consent",),
        },
    )


def rows_in(first: Mapping[str, Any]) -> list[Any] | None:
    """The answer of its API: https://www.braintrust.dev/docs/api-reference"""
    events = first.get("events")
    if isinstance(events, list):
        return events
    data = first.get("data")
    return data if isinstance(data, list) and "schema" in first else None


def _events(items: Iterator[Mapping[str, Any]]) -> Iterator[Entry | Skipped]:
    for item in items:
        yield _event(item)


def _event(item: Mapping[str, Any]) -> Entry | Skipped:
    row = {**item, **{name: parsed(item.get(name)) for name in _OBJECTS if name in item}}
    metrics = mapping_of(row.get("metrics"))
    start = moment(metrics.get("start"))
    at = start or moment(row.get("created"))
    entry_id = text_of(row.get("id")) or text_of(row.get("span_id"))
    if at is None or not entry_id:
        return Skipped()
    root = text_of(row.get("root_span_id"))
    units = set()
    if text_of(mapping_of(row.get("span_attributes")).get("type")) == "llm":
        units.add(Unit.CALLS)
    if row.get("is_root") is True or not root or root == text_of(row.get("span_id")):
        units.add(Unit.RUNS)
    return Entry(
        id=entry_id,
        trace_id=root or entry_id,
        at=at,
        units=frozenset(units),
        fields=row,
        failed=row.get("error") not in (None, ""),
        input_tokens=count(metrics.get("prompt_tokens")),
        output_tokens=count(metrics.get("completion_tokens")),
        total_ms=milliseconds(start, moment(metrics.get("end"))),
    )
