"""Digests that stand for people, conversations and IDs from outside.

An ID of a tool or an app can be an e-mail address. With a secret key, nobody can find out by
trying which address a digest stands for.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from nx_engine.contracts.security import SecretNeedsEntryError, SecretNotFoundError, Security
from nx_engine.contracts.traces import TraceMessage
from nx_engine.modules.traces.shape import Said, to_row

KEY_NAME = "traces/digest-key"


@dataclass(frozen=True, slots=True)
class Trail:
    """Ties the requests of a conversation together when nobody gave it an ID: the next request
    repeats the messages of the one before, with its answer."""

    before: Sequence[str]
    """What was said up to each earlier answer, the last one first."""
    after: str
    """What was said up to the new answer. Empty without one."""


class Digests:
    def __init__(self, security: Security) -> None:
        self._security = security
        self._key = lru_cache(maxsize=1)(self._find_key)

    def of(self, *parts: str) -> str:
        """The same parts give the same digest, in this workspace only."""
        return hmac.new(self._key(), json.dumps(parts).encode(), hashlib.sha256).hexdigest()

    def trail(self, said: Said) -> Trail:
        """Without the orders to the model, because agents often write the time into them."""
        so_far = hmac.new(self._key(), digestmod=hashlib.sha256)
        found: list[str] = []

        def add(message: TraceMessage) -> None:
            so_far.update(json.dumps(to_row(message)).encode() + b"\n")

        for message in said.messages:
            if message.role == "system":
                continue
            add(message)
            if message.role == "assistant":
                found.append(so_far.hexdigest())
        if said.answer is None or not said.answer.parts:
            return Trail(found[::-1], "")
        add(said.answer)
        return Trail(found[::-1], so_far.hexdigest())

    def _find_key(self) -> bytes:
        store = self._security.secrets
        try:
            return store.get(KEY_NAME).reveal().encode()
        except (SecretNotFoundError, SecretNeedsEntryError):
            # Nobody can type it in again. With a new one, later requests of the same person
            # only no longer fit to the earlier ones.
            key = secrets.token_hex(32)
            store.put(KEY_NAME, key, label="Key for the digests of people in traces")
            return key.encode()
