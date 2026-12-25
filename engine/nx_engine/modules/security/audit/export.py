"""The activity log as a file, for auditors and for other tools."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Iterator
from dataclasses import asdict
from typing import Literal

from nx_engine.contracts.security import AuditEntry, AuditHead

type Format = Literal["csv", "jsonl"]

COLUMNS = (
    "number", "time_utc", "actor", "actor_kind", "action", "category", "object_type", "object_id",
    "project_id", "result", "details", "id", "previous_digest", "digest", "actor_id",
)  # fmt: skip

_STARTS_A_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def lines(entries: Iterable[AuditEntry], head: AuditHead | None, format: Format) -> Iterator[str]:
    """The first line of a JSON Lines file has the number and the digest of the last entry. Keep
    the file outside this computer to prove later that nobody replaced the log."""
    if format == "jsonl":
        yield _json({"nx_activity_log": 1, "last_entry": asdict(head) if head else None})
        for entry in entries:
            row = _row(entry)
            row["details"] = dict(entry.details)
            yield _json(row)
        return
    yield "\ufeff" + _csv(COLUMNS)  # the mark makes Excel read it as UTF-8
    for entry in entries:
        yield _csv(_cell(value) for value in _row(entry).values())


def _row(entry: AuditEntry) -> dict[str, object]:
    return {
        "number": entry.number,
        "time_utc": entry.at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "actor": entry.actor.name,
        "actor_kind": entry.actor.kind.value,
        "action": entry.action,
        "category": entry.category.value,
        "object_type": entry.object_type,
        "object_id": entry.object_id,
        "project_id": entry.project_id,
        "result": entry.result.value,
        "details": json.dumps(dict(entry.details), ensure_ascii=False),
        "id": entry.id,
        "previous_digest": entry.previous_digest,
        "digest": entry.digest,
        "actor_id": entry.actor.id,
    }


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False) + "\n"


def _csv(values: Iterable[object]) -> str:
    text = io.StringIO()
    csv.writer(text, lineterminator="\r\n").writerow(values)
    return text.getvalue()


def _cell(value: object) -> object:
    """A spreadsheet would run a cell that starts like a formula."""
    if isinstance(value, str) and value.startswith(_STARTS_A_FORMULA):
        return f"'{value}"
    return "" if value is None else value
