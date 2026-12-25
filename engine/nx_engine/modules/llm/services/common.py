"""What the HTTP errors of all services have in common."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from nx_engine.modules.llm.wire import Trouble

_SHORT_CODE = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")

#: Codes behind an HTTP 429 that waiting does not cure: the money or the quota is used up.
#: https://developers.openai.com/api/docs/guides/error-codes
_MONEY = re.compile(r"credit_balance|insufficient_quota|spend_limit|usage_limit|billing")

_TOO_LONG = re.compile(r"context_length|exceed_context|request_too_large|too_long")


def short(value: Any) -> str:
    """A code is safe to show and to log. A sentence could repeat the prompt, so it is dropped."""
    return value if isinstance(value, str) and _SHORT_CODE.fullmatch(value) else ""


def as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def number(value: Any) -> int | None:
    """A token count, or None when the service did not send a usable one."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return int(value)


def wait_from(headers: httpx.Headers) -> float | None:
    """How long the service asks us to wait, from `retry-after`: seconds or a date."""
    text = headers.get("retry-after", "").strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        until = parsedate_to_datetime(text)
    except ValueError:
        return None
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return max(0.0, (until - datetime.now(UTC)).total_seconds())


def trouble_from(
    status: int, headers: httpx.Headers, *, service_code: str, setting: str = ""
) -> Trouble:
    """Turn an HTTP error into one of our own codes, and say whether asking again can help."""
    hint = headers.get("x-should-retry", "").strip().lower()

    def make(code: str, *, may_retry: bool = False, is_busy: bool = False) -> Trouble:
        return Trouble(
            code,
            http_status=status,
            service_code=service_code,
            setting=setting,
            may_retry=(may_retry or hint == "true") and hint != "false",
            is_busy=is_busy,
            wait_seconds=wait_from(headers),
        )

    if status == 402 or _MONEY.search(service_code):
        return make("money_used_up")
    if _TOO_LONG.search(service_code) or status == 413:
        return make("text_too_long")
    if status in (401, 403):
        return make("key_not_accepted")
    if status == 404:
        return make("model_not_found")
    if status in (429, 503, 529):
        return make("service_busy", may_retry=True, is_busy=True)
    if status in (408, 409, 504):
        return make("service_too_slow", may_retry=True)
    if status >= 500:
        return make("service_failed", may_retry=True)
    return make("request_not_accepted")
