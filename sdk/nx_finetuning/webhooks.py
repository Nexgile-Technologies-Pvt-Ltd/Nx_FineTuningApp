"""For a program that receives the webhooks of the app: is this message real, and is it new?

    message = webhooks.check(body, headers, key)

The app follows Standard Webhooks, so every library for that standard does the same:
https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ._http import NxError

TOLERANCE = 300
"""Seconds that a message may be old, or that two clocks may differ. The standard proposes it."""
_PREFIX = "whsec_"


class WebhookRefused(NxError):
    """Do not believe this message. Answer with the status 400, and do nothing else."""


@dataclass(frozen=True)
class Message:
    id: str
    """The same when a message comes a second time. Keep it, and leave out what you know already."""
    sent_at: datetime
    type: str
    data: dict[str, Any]


def check(
    body: bytes,
    headers: Mapping[str, str],
    key: str | Sequence[str],
    *,
    tolerance: float = TOLERANCE,
    now: float | None = None,
) -> Message:
    """Return the message when the app sent it, nobody changed it, and it is new.

    `body` is what arrived, byte by byte. Do not read it as JSON and write it again before this.
    `key` is the signing key that the app showed once. While you replace it, give the old and the
    new one. Raises `WebhookRefused` for everything else.
    """
    given = {name.lower(): value for name, value in headers.items()}
    try:
        message_id = given["webhook-id"]
        moment = int(given["webhook-timestamp"])
        signatures = given["webhook-signature"].split()
        sent_at = datetime.fromtimestamp(moment, timezone.utc)
    except KeyError as missing:
        raise WebhookRefused(f"The header {missing.args[0]} is missing.") from None
    except (ValueError, OverflowError, OSError):
        raise WebhookRefused("The header webhook-timestamp is not a time.") from None
    text = b".".join([message_id.encode(), str(moment).encode(), body])
    for one in [key] if isinstance(key, str) else key:
        right = hmac.new(_raw(one), text, hashlib.sha256).digest()
        if any(_same(signature, right) for signature in signatures):
            break
    else:
        raise WebhookRefused(
            "The signature is wrong.",
            next_step="Check the signing key. If it is right, somebody else sent or changed this.",
        )
    age = (time.time() if now is None else now) - moment
    if abs(age) > tolerance:
        raise WebhookRefused(
            f"The message is {age:.0f} seconds old."
            if age > 0
            else f"The message is {-age:.0f} seconds in the future.",
            next_step="Check the clock of this computer. If it is right, somebody sent an old message again.",
        )
    try:
        content = json.loads(body)
        return Message(message_id, sent_at, content["type"], content["data"])
    except (ValueError, KeyError, TypeError):
        raise WebhookRefused("The message is not one of Nx FineTuningApp.") from None


def _raw(key: str) -> bytes:
    try:
        raw = base64.b64decode(key.strip().removeprefix(_PREFIX), validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) < 24:  # the shortest that the standard allows
        raise NxError(
            "This is not a signing key.",
            next_step=f"It begins with {_PREFIX}. The app shows it once.",
        )
    return raw


def _same(signature: str, right: bytes) -> bool:
    version, _, value = signature.partition(",")
    if version != "v1":
        return False
    try:
        return hmac.compare_digest(base64.b64decode(value, validate=True), right)
    except (binascii.Error, ValueError):
        return False
