"""Hide secrets that slip into a log line or an error.

This is the second line of defence. The first is that a `Secret` does not show itself.
It knows only the secrets that this process has used, and only in the common ways of
writing them. It cannot find a secret that a library cut, hashed or encrypted.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
from typing import Any
from urllib.parse import quote, quote_plus

from nx_engine.contracts.security import MASK

SHORTEST = 4
"""Shorter values are not hidden: a mask for "1" would destroy every line."""
_SHORTEST_LINE = 16
"""A key file has many lines, and an error may show one of them."""


class Masker:
    def __init__(self) -> None:
        self._forms: set[str] = set()
        self._pattern: re.Pattern[str] | None = None
        self._lock = threading.Lock()

    def add(self, value: str) -> None:
        forms = _ways_to_write(value)
        with self._lock:
            if forms <= self._forms:
                return
            self._forms |= forms
            # The longest first, so that no part of a longer secret stays.
            ordered = sorted(self._forms, key=len, reverse=True)
            self._pattern = re.compile("|".join(map(re.escape, ordered)))

    def mask(self, text: str) -> str:
        pattern = self._pattern
        return pattern.sub(MASK, text) if pattern else text


def _ways_to_write(value: str) -> set[str]:
    lines = {line.strip() for line in value.splitlines()}
    values = {value, value.strip()} | {line for line in lines if len(line) >= _SHORTEST_LINE}
    forms: set[str] = set()
    for text in values:
        if len(text) < SHORTEST:
            continue
        raw = text.encode("utf-8", "surrogatepass")
        forms |= {
            text,
            quote(raw, safe=""),
            quote(raw),
            quote_plus(raw),
            json.dumps(text)[1:-1],
            json.dumps(text, ensure_ascii=False)[1:-1],
            repr(text)[1:-1],
            base64.b64encode(raw).decode().rstrip("="),
            base64.urlsafe_b64encode(raw).decode().rstrip("="),
        }
    return forms


def mask_logs(masker: Masker) -> None:
    """Hide known secrets in each log line of this process, for every handler.

    It changes the record itself, before any handler sees it, and keeps the arguments
    apart because some formatters need them.
    """
    make = logging.getLogRecordFactory()
    formatter = logging.Formatter()

    def make_masked(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make(*args, **kwargs)
        record.msg = _masked(masker, record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_masked(masker, value) for value in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: _masked(masker, value) for key, value in record.args.items()}
        if record.exc_info and record.exc_info[0] is not None:
            # A formatter uses this text when it is there.
            text = record.exc_text or formatter.formatException(record.exc_info)
            record.exc_text = masker.mask(text)
        return record

    logging.setLogRecordFactory(make_masked)


def _masked(masker: Masker, value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    try:
        text = str(value)
    except Exception:
        return value
    hidden = masker.mask(text)
    return value if hidden == text else hidden
