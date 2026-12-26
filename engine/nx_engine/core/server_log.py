"""The log of a team server: one JSON object for each line, without content (E02.5).

A log goes to tools that many people read. The text of an unexpected error can hold a part of a document, such as the
value that a check refused. So an error shows its kind and its place in the code, and its text only when the customer
wants it (`logs.content` of the Helm chart).
"""

from __future__ import annotations

import json
import logging
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from .errors import AppError

HERE = Path(__file__).parents[2]

current_trace: ContextVar[str | None] = ContextVar("current_trace", default=None)
"""The trace of the request that this code works for. `telemetry.py` sets it, which the desktop app cannot import."""


class JsonLines(logging.Formatter):
    """Writes a record as JSON."""

    def __init__(self, part: str, *, content: bool = False) -> None:
        super().__init__()
        self._part, self._content = part, content

    def format(self, record: logging.LogRecord) -> str:
        """Return one line."""
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "part": self._part,
            "logger": record.name,
            "message": self._message(record),
        }
        if trace := getattr(record, "trace_id", None) or current_trace.get():
            line["trace_id"] = trace
        line.update(getattr(record, "facts", {}))
        if record.exc_info and record.exc_info[1]:
            line["error"] = self._error(record.exc_info[1])
        return json.dumps(line, ensure_ascii=False, default=str)

    def _message(self, record: logging.LogRecord) -> str:
        if self._content or not isinstance(record.args, tuple):
            return record.getMessage()
        shown = tuple(_name(it) if isinstance(it, BaseException) else it for it in record.args)
        return str(record.msg) % shown if shown else str(record.msg)

    def _error(self, error: BaseException) -> list[dict[str, Any]]:
        """The error and what caused it, each with its place."""
        found: list[dict[str, Any]] = []
        seen: BaseException | None = error
        while seen and len(found) < 5:
            its = {"kind": _name(seen), "at": _places(seen.__traceback__)}
            if self._content:
                its["text"] = str(seen)
            found.append(its)
            seen = seen.__cause__ or (None if seen.__suppress_context__ else seen.__context__)
        return found


def _name(error: BaseException) -> str:
    """What the error is, without the words that came from somewhere else."""
    if isinstance(error, AppError):
        return error.code
    if isinstance(error, OSError) and error.strerror:
        return f"{type(error).__name__}: {error.strerror}"
    return type(error).__name__


def _places(trace: TracebackType | None) -> list[str]:
    frames = traceback.extract_tb(trace)[-8:]
    return [f"{_short(frame.filename)}:{frame.lineno} {frame.name}" for frame in frames]


def _short(file: str) -> str:
    path = Path(file)
    return str(path.relative_to(HERE)) if path.is_relative_to(HERE) else "/".join(path.parts[-3:])


def use_json(part: str, *, content: bool = False) -> None:
    """From now on, everything goes to the output of this program as JSON."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonLines(part, content=content))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    leave_out_addresses()


def leave_out_addresses() -> None:
    """The library for requests notes the whole address of each one. It can hold a key or the text of a user, such
    as the address of a webhook, so none of them goes into a log."""
    for library in ("httpx", "httpx2"):
        logging.getLogger(library).setLevel(logging.WARNING)
