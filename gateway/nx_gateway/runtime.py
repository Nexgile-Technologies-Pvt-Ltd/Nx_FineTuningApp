"""What the gateway knows while it runs: the settings, the service keys and the counts."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
from pydantic import SecretStr, ValidationError

from nx_gateway.additions import Additions
from nx_gateway.budgets import Tally
from nx_gateway.conversations import Conversations
from nx_gateway.copies import Copies
from nx_gateway.decide import Book
from nx_gateway.errors import KeyRefusedError, model_error
from nx_gateway.fallback import Breaker
from nx_gateway.guard import Guard
from nx_gateway.ids import Digests
from nx_gateway.limits import RateLimits
from nx_gateway.log import EntryLog
from nx_gateway.masking import Masker
from nx_gateway.repeats import Repeats
from nx_gateway.settings import Agent, Bundle, Key, Settings, Target
from nx_gateway.shadow import Shadows
from nx_gateway.timing import AddedTimes

logger = logging.getLogger(__name__)

_BEARER = re.compile(r"bearer +(\S+)\s*", re.IGNORECASE)

#: Shorter than the five seconds after which common model servers close an idle
#: connection, so that a request is not sent into a connection that is closing.
IDLE_CONNECTION_SECONDS = 3
#: So long after a restart, a request waits for the keys of the models (proposed). The engine
#: looks at each gateway every second. Without an engine, nobody waits longer than this.
KEYS_SECONDS = 5.0


class SettingsRefusedError(Exception):
    """The settings are not valid as a whole. The ones before them stay in use."""


class Runtime:
    def __init__(self, token: str = "") -> None:
        """``token`` is the control token. Without it, digests only fit until the stop."""
        self.digests = Digests(token or secrets.token_urlsafe(32))
        self.settings = Settings()
        self.book = Book(self.settings)
        self.log = EntryLog()
        self.added_times = AddedTimes()
        self.in_flight: Counter[str] = Counter()
        self.breaker = Breaker()
        self.limits = RateLimits()
        self.additions = Additions(self.digests.passage)
        self.tally = Tally(self.log.instance)
        self.guard = Guard(self.log.notice)
        self.repeats = Repeats()
        self.copies = Copies()
        self.conversations = Conversations(self.digests)
        self.shadows = Shadows(self)
        self.no_confidence: set[tuple[object, ...]] = set()
        """Models that refuse to say how sure they are. They are asked without that."""
        self.masker = Masker()
        self.masker.know([token])
        self.is_leaving = False
        """Another gateway takes over. Each answer asks its caller to connect anew."""
        self.waits_for_keys = False
        """It started again with the settings of its file, and keys never get to the disk. The
        engine sends them."""
        self._keys_came = asyncio.Event()
        self._keys_until = 0.0
        self._token = token
        self._knows_budgets = False
        self._secrets: dict[str, SecretStr] = {}
        self._agents: dict[str, Agent] = {}
        self._keys: dict[str, Key] = {}
        limits = httpx2.Limits(
            max_connections=None,
            max_keepalive_connections=100,
            keepalive_expiry=IDLE_CONNECTION_SECONDS,
        )
        # A company proxy is for outside addresses. It must never see a local model.
        self._local = httpx2.AsyncClient(limits=limits, trust_env=False)
        self._outside = httpx2.AsyncClient(limits=limits)

    async def close(self) -> None:
        await self.shadows.close()
        await self._local.aclose()
        await self._outside.aclose()

    def apply(self, bundle: Bundle) -> None:
        """Take over new settings as a whole. Open requests keep what they started with."""
        settings = bundle.settings
        if settings.budgets is None and self._knows_budgets:
            settings = settings.model_copy(update={"budgets": self.settings.budgets})
        else:
            self._knows_budgets = settings.budgets is not None
            self.tally.apply(settings.budgets)
        now = {target.id: target for target in settings.targets}
        for target_id, before in self.book.targets.items():
            after = now.get(target_id)
            if after is None or _way(before, self._secrets) != _way(after, bundle.secrets):
                # Somebody changed or replaced it, so its old errors say nothing.
                self.breaker.forget(target_id)
        self.breaker.settings = settings.fallback
        self._agents = {agent.slug: agent for agent in settings.agents}
        self._keys = {key.digest: key for key in settings.keys}
        self.limits.keep(settings.keys)
        self._secrets = dict(bundle.secrets)
        self.waits_for_keys = False
        self._keys_came.set()
        self.masker.know([self._token, *(s.get_secret_value() for s in self._secrets.values())])
        self.settings, self.book = settings, Book(settings)

    def start_from_file(self, settings: Settings) -> None:
        """Go on with the last settings after a restart."""
        self.apply(Bundle(settings=settings))
        if any(target.secret is not None for target in settings.targets):
            self.waits_for_keys = True
            self._keys_came.clear()
            self._keys_until = time.monotonic() + KEYS_SECONDS

    async def wait_for_keys(self) -> None:
        """Right after a restart, the keys come a moment after the settings. A request waits
        for them. Else it would go to the next model, perhaps outside the company, only because
        it came a second too early."""
        left = self._keys_until - time.monotonic()
        if self.waits_for_keys and left > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._keys_came.wait(), left)

    def recover(self) -> None:
        """Called once the entries of earlier starts are back. They may have cost something
        that the budgets do not include yet."""
        starts = self.log.left_behind()
        self.tally.recover(starts, self.book.targets, self.settings.budgets)

    async def let_in(self, slug: str, authorization: str | None, address: str) -> tuple[Agent, Key]:
        """Whose request this is. Raises KeyRefusedError, and later and later when many wrong
        keys come from one ``address``."""
        try:
            return self._authenticate(slug, authorization)
        except KeyRefusedError as error:
            if error.tried:
                await self.guard.wrong_key(address, error.agent_id)
            raise

    def _authenticate(self, slug: str, authorization: str | None) -> tuple[Agent, Key]:
        given = key_in(authorization)
        if given is None:
            raise KeyRefusedError(tried=False)
        key = self._keys.get(hashlib.sha256(given.encode()).hexdigest())
        agent = self._agents.get(slug)
        if key is None or agent is None or key.agent_id != agent.id:
            raise KeyRefusedError(tried=True, agent_id=agent.id if agent is not None else None)
        if key.expires_at is not None and key.expires_at <= datetime.now(UTC):
            raise KeyRefusedError(tried=True, agent_id=agent.id)
        return agent, key

    def client_for(self, target: Target) -> httpx2.AsyncClient:
        return self._local if target.is_local else self._outside

    def service_key(self, target: Target) -> str | None:
        if target.secret is None:
            return None
        secret = self._secrets.get(target.secret)
        if secret is None:
            # After a restart without the engine, the keys of the services are not there.
            raise model_error(
                "router.model_key_missing",
                f"The gateway has no key for the model “{target.name}”.",
                "Open the app, so that it can hand over the key, or enter it again.",
                status=503,
            )
        return secret.get_secret_value()

    @contextlib.contextmanager
    def answering(self, target: Target) -> Iterator[None]:
        self.in_flight[target.id] += 1
        if target.is_local:
            self.shadows.give_way()
        try:
            yield
        finally:
            self.in_flight[target.id] -= 1
            if not self.in_flight[target.id]:
                del self.in_flight[target.id]
            if target.is_local:
                self.shadows.go_on()


class SettingsFile:
    """The last valid settings, for a start without the engine.

    A code made with the control token lies beside them. So a change by hand, or by
    another program, is found, and the file is not used.
    """

    def __init__(self, folder: Path, token: str) -> None:
        self._path = folder / "settings.json"
        self._token = token.encode()

    def save(self, settings: Settings) -> None:
        text = settings.model_dump_json(by_alias=True)
        content = json.dumps({"code": self._code(text), "settings": text})
        temporary = self._path.with_suffix(".new")
        with open(temporary, "w", encoding="utf-8", opener=_private) as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self._path)

    def load(self) -> Settings | None:
        """None when there is no file, or when it cannot be trusted."""
        try:
            content: Any = json.loads(self._path.read_text(encoding="utf-8"))
            text, code = content["settings"], content["code"]
            if not hmac.compare_digest(self._code(text), code):
                logger.error("The stored settings were changed outside the app. Not used.")
                return None
            return Settings.model_validate_json(text)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logger.error("The stored settings cannot be read. Not used.")
            return None

    def _code(self, text: str) -> str:
        return hmac.new(self._token, text.encode(), hashlib.sha256).hexdigest()


def key_in(authorization: str | None) -> str | None:
    match = _BEARER.fullmatch(authorization or "")
    return match[1] if match is not None else None


def read_bundle(data: bytes) -> Bundle:
    try:
        return Bundle.model_validate_json(data)
    except ValidationError as error:
        # Only the place and the rule. The value could be a key.
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'settings'}: {e['msg']}"
            for e in error.errors(include_input=False, include_url=False)[:5]
        )
        raise SettingsRefusedError(problems) from None


def _way(target: Target, secrets: Mapping[str, SecretStr]) -> tuple[object, ...]:
    key = secrets.get(target.secret) if target.secret is not None else None
    return target.base_url, target.upstream_model, key


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)
