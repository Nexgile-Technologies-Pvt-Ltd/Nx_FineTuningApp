"""Files of Langfuse: the tables that it exports, and one trace that a person downloads.

The names of the fields: https://langfuse.com/docs/api-and-data-platform/features/export-to-blob-storage
Its API and its screens write ``traceId``, and its exports ``trace_id``. These files name no
version of their format.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace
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
    number_of,
    text_of,
)
from nx_engine.modules.traces.imports.messages import parsed

_CAPITAL = re.compile(r"(?<=[a-z0-9])([A-Z])")

_DEFAULTS: Mapping[Field, tuple[str, ...]] = {
    Field.INPUT: ("/input",),
    Field.OUTPUT: ("/output",),
    Field.CONVERSATION: ("/session_id",),
    Field.USER: ("/user_id",),
    Field.TASK: ("/trace_name",),
    Field.MODEL: ("/provided_model_name", "/model"),
    Field.CONSENT: ("/metadata/consent",),
}


def layout_of(first: Mapping[str, Any]) -> Layout | None:
    names = {_snake(name) for name in first}
    if isinstance(first.get("observations"), list) and ({"id", "trace"} & names):
        return Layout(
            id="langfuse.trace",
            origin=Origin.LANGFUSE,
            label="Langfuse: a downloaded trace",
            entries=_downloaded,
            defaults=_DEFAULTS,
        )
    if {"id", "trace_id", "type", "start_time"} <= names:
        return Layout(
            id="langfuse.observations",
            origin=Origin.LANGFUSE,
            label="Langfuse: observations",
            entries=_observations,
            defaults=_DEFAULTS,
        )
    if {"id", "timestamp"} <= names and {"input", "output", "session_id"} & names:
        defaults = {**_DEFAULTS, Field.TASK: ("/name",)}
        return Layout(
            id="langfuse.traces",
            origin=Origin.LANGFUSE,
            label="Langfuse: traces",
            entries=_traces,
            defaults=defaults,
        )
    return None


def rows_in(first: Mapping[str, Any]) -> list[Any] | None:
    """The answer of its API holds the rows in ``data``, next to ``meta``."""
    data = first.get("data")
    return data if isinstance(data, list) and "meta" in first else None


def _snake(name: str) -> str:
    return _CAPITAL.sub(r"_\1", name).lower().replace(" ", "_")


def _row(item: Mapping[str, Any]) -> dict[str, Any]:
    row = {_snake(name): value for name, value in item.items()}
    # A table has everything as text.
    row["metadata"] = parsed(row.get("metadata"))
    return row


def _observations(items: Iterator[Mapping[str, Any]]) -> Iterator[Entry | Skipped]:
    for item in items:
        yield _observation(_row(item))


def _observation(row: Mapping[str, Any]) -> Entry | Skipped:
    start = moment(row.get("start_time"))
    entry_id, trace_id = text_of(row.get("id")), text_of(row.get("trace_id"))
    if start is None or not entry_id:
        return Skipped()
    units = set()
    if text_of(row.get("type")).upper() == "GENERATION":
        units.add(Unit.CALLS)
    if not text_of(row.get("parent_observation_id")):
        units.add(Unit.RUNS)
    usage = mapping_of(parsed(row.get("usage_details") or row.get("usage")))
    seconds = number_of(row.get("latency"))
    return Entry(
        id=entry_id,
        trace_id=trace_id or entry_id,
        at=start,
        units=frozenset(units),
        fields=row,
        failed=text_of(row.get("level")).upper() == "ERROR",
        input_tokens=count(usage.get("input")),
        output_tokens=count(usage.get("output")),
        total_ms=milliseconds(start, moment(row.get("end_time")))
        or (seconds * 1000 if seconds is not None else None),
    )


def _traces(items: Iterator[Mapping[str, Any]]) -> Iterator[Entry | Skipped]:
    for item in items:
        yield _trace(_row(item))


def _trace(row: Mapping[str, Any]) -> Entry | Skipped:
    at, trace_id = moment(row.get("timestamp")), text_of(row.get("id"))
    if at is None or not trace_id:
        return Skipped()
    return Entry(id=trace_id, trace_id=trace_id, at=at, units=frozenset({Unit.RUNS}), fields=row)


def _downloaded(items: Iterator[Mapping[str, Any]]) -> Iterator[Entry | Skipped]:
    """The trace itself and its observations, which do not say who the person was."""
    for item in items:
        inner = item.get("trace")
        about = _row(inner if isinstance(inner, Mapping) else item)
        observations = about.pop("observations", None) or item.get("observations")
        about.pop("scores", None)
        trace = _trace(about)
        yield trace
        shared = {name: about.get(name) for name in ("session_id", "user_id", "tags", "release")}
        shared["trace_name"] = about.get("name")
        shared["trace_metadata"] = about.get("metadata")
        for it in observations if isinstance(observations, list) else ():
            if not isinstance(it, Mapping):
                yield Skipped()
                continue
            row = _row(it)
            for name, value in shared.items():
                if row.get(name) in (None, ""):
                    row[name] = value
            found = _observation(row)
            if isinstance(found, Entry):
                # The trace is the run, not its first step.
                yield replace(found, units=found.units & {Unit.CALLS})
            else:
                yield found
