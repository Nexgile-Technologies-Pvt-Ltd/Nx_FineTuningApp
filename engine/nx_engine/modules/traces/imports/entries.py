"""One shape for the entries of all three tools: the common facts, and all fields for the
mapping."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from nx_engine.contracts.traces import Origin


class Field(StrEnum):
    """What a person can map."""

    INPUT = "input"
    OUTPUT = "output"
    CONVERSATION = "conversation"
    USER = "user"
    TASK = "task"
    MODEL = "model"
    CONSENT = "consent"


class Unit(StrEnum):
    """What counts as one request."""

    CALLS = "calls"
    """Every call of a model. An agent often makes several for one question."""
    RUNS = "runs"
    """The outermost step of each trace: what went into the agent, and what came out."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    id: str
    trace_id: str
    at: datetime
    units: frozenset[Unit]
    fields: Mapping[str, Any]
    """Everything that the file says, by the names of the tool."""
    failed: bool = False
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_ms: float | None = None


@dataclass(frozen=True, slots=True)
class Skipped:
    """An entry without an ID or a time, or one that cannot be read."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Layout:
    """One way in which a tool writes its files."""

    id: str
    origin: Origin
    label: str
    entries: Callable[[Iterator[Mapping[str, Any]]], Iterator[Entry | Skipped]]
    defaults: Mapping[Field, tuple[str, ...]] = field(default_factory=dict)
    """Where each field usually is. The first path that the file has is proposed."""
    version: str | None = None
    """The version of the format, when the file names it."""


# --- Values --------------------------------------------------------------------


def moment(value: object) -> datetime | None:
    """A time as text, without a zone in UTC, or seconds since 1970."""
    try:
        if isinstance(value, str):
            at = datetime.fromisoformat(value.strip())
            return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
        if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
            return datetime.fromtimestamp(value, UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def count(value: object) -> int | None:
    number = number_of(value)
    return int(number) if number is not None and 0 <= number < 10**12 else None


def number_of(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def text_of(value: object) -> str:
    """A short value such as an ID. Empty for everything that is no plain value."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return ""
    return str(value).strip()


def milliseconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds() * 1000


def mapping_of(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
