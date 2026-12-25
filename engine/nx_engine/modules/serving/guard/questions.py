"""Checks a request before the model gets it.

Only messages from outside are checked: those with the roles "user" and "tool". The instructions
of the agent itself often name what the model should not talk about, so a rule would always find
something there.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from nx_engine.modules.serving.guard.asking import Ask, CheckFailedError, Later
from nx_engine.modules.serving.guard.check import Guard, Notes, StoppedError, without
from nx_engine.modules.serving.guard.rules import GuardAction, GuardDirection, GuardRule

ASKED = GuardDirection.QUESTION

FROM_OUTSIDE = ("user", "tool", "function")
LONG = 20_000
"""A longer text is checked in a thread, so that other answers are not held up."""


def refusal(stopped: StoppedError) -> bytes:
    """In the format of OpenAI's errors. "content_filter" is their name for it."""
    code = "guardrail_check_failed" if stopped.failed else "content_filter"
    error = {"message": str(stopped), "type": "invalid_request_error", "code": code}
    return json.dumps({"error": error}).encode()


class NotTextError(Exception):
    """The request holds numbers of tokens. Nobody can read them here."""


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a text stands in the request."""

    inside: Any
    key: Any
    is_new: bool = True
    """Said after the last answer. A small model only looks at these."""

    @property
    def text(self) -> str:
        return str(self.inside[self.key])


async def check(
    guard: Guard, notes: Notes, ask: Ask, body: dict[str, Any], later: Later = lambda *_: None
) -> None:
    """Changes `body` where a rule removes something. Raises StoppedError. `later` gets the text
    for rules that only log. They are asked when nobody waits."""
    places = list(_places(body))
    if guard.finders(ASKED):
        if sum(len(place.text) for place in places) > LONG:
            await asyncio.to_thread(_find, guard, notes, places)
        else:
            _find(guard, notes, places)
    askers = guard.askers(ASKED)
    if askers and (new := "\n\n".join(place.text for place in places if place.is_new).strip()):
        waiting = []
        for rule in askers:
            if guard.does(rule, GuardAction.BLOCK, GuardAction.WARN):
                waiting.append(_ask(guard, notes, ask, rule, new))
            else:
                later(rule, ASKED, new)
        for result in await asyncio.gather(*waiting, return_exceptions=True):
            if result is not None:
                raise result


def _find(guard: Guard, notes: Notes, places: list[_Place]) -> None:
    stops = False
    for place in places:
        hits = guard.find(place.text, ASKED, notes)
        stops |= any(guard.does(hit.rule, GuardAction.BLOCK) for hit in hits)
        if removed := [hit for hit in hits if guard.does(hit.rule, GuardAction.REDACT)]:
            place.inside[place.key] = without(place.text, removed)
    if stops:
        raise guard.stopped()


async def _ask(guard: Guard, notes: Notes, ask: Ask, rule: GuardRule, text: str) -> None:
    try:
        applies = await ask(rule, guard.line_id, text)
    except CheckFailedError:
        guard.failed(rule, notes, ASKED)
        return
    if applies:
        notes.add(rule, ASKED)
        if guard.does(rule, GuardAction.BLOCK):
            raise guard.stopped()


def _places(body: dict[str, Any]) -> Iterator[_Place]:
    messages = body.get("messages")
    if isinstance(messages, list):
        said = [m for m in messages if isinstance(m, dict)]
        last_answer = max(
            (at for at, m in enumerate(said) if m.get("role") == "assistant"), default=-1
        )
        for at, message in enumerate(said):
            if message.get("role") in FROM_OUTSIDE:
                yield from _texts(message, "content", at > last_answer)
    for name in ("prompt", "suffix", "input"):
        if name in body:
            yield from _texts(body, name, True)


def _texts(inside: dict[str, Any], key: str, is_new: bool) -> Iterator[_Place]:
    value = inside.get(key)
    if isinstance(value, str):
        yield _Place(inside, key, is_new)
    elif isinstance(value, list):
        for at, part in enumerate(value):
            if isinstance(part, str):
                yield _Place(value, at, is_new)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                yield _Place(part, "text", is_new)
            elif isinstance(part, (int, list)):
                raise NotTextError
