"""Checks an answer on its way to the caller, whole or in pieces (SRV-7).

A streamed answer goes on as it came, piece by piece. Only when the end of the text could still
become something forbidden, the pieces with that end wait until the next ones show what it is.
What the model sends to a tool waits until it is complete, because an agent cannot use half of it.

The pieces are read in a task of their own. So the time of the model and the time that the checks
add can be told apart.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from nx_engine.modules.serving.guard.asking import Ask, CheckFailedError, Later
from nx_engine.modules.serving.guard.check import (
    REMOVED,
    Finder,
    Guard,
    Hit,
    Notes,
    StoppedError,
    change_texts,
    merged,
    without,
)
from nx_engine.modules.serving.guard.rules import GuardAction, GuardDirection, GuardRule

SAID = GuardDirection.ANSWER
TEXTS = ("content", "reasoning_content", "reasoning", "refusal", "text")
"""The fields of an answer that hold text. The model servers name reasoning steps differently."""
ASK_AFTER = 300
ASK_AT_LATEST = 800
"""A small model reads the answer in parts of about this many characters: a part ends with a
sentence, or at the latest here (proposed)."""
CONTEXT = 200
"""So many characters before a part are read with it."""
_SENTENCE = re.compile(r"[.!?。！？]\s|\n")
_MOST_WAITING = 2_000
"""Pieces that wait while the caller reads slowly."""

type _Place = tuple[int, str, int | None]
"""The number of the choice, the field, and the number of the call of a tool."""


@dataclass(slots=True)
class Added:
    """The time that the checks added to one answer, in milliseconds."""

    first_ms: float | None = None
    """To the first word. None for an answer in one piece."""
    total_ms: float | None = None
    """To the end. None when the answer did not come to its end."""


class AnswerCheck:
    """For one answer."""

    def __init__(
        self,
        guard: Guard,
        notes: Notes,
        ask: Ask,
        later: Later = lambda *_: None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        """`later` gets the texts for rules that only log. They are asked when nobody waits."""
        self._guard = guard
        self._notes = notes
        self._ask = ask
        self._later = later
        self._clock = clock
        self._finders = guard.finders(SAID)
        askers = guard.askers(SAID)
        self._stoppers = [rule for rule in askers if guard.does(rule, GuardAction.BLOCK)]
        self._warners = [rule for rule in askers if guard.does(rule, GuardAction.WARN)]
        self._loggers = [
            rule for rule in askers if not guard.does(rule, GuardAction.BLOCK, GuardAction.WARN)
        ]
        self.added = Added()

    # --- in one piece ---

    async def whole(self, data: bytes) -> bytes:
        """The answer as the caller gets it."""
        started = self._clock()
        try:
            answer = json.loads(data)
            choices = [it for it in answer["choices"] if isinstance(it, dict)]
        except (ValueError, KeyError, TypeError):
            return data  # Not an answer, such as an error of the model server.
        changed = False
        for choice in choices:
            try:
                changed |= await self._whole_choice(choice)
            except StoppedError as stopped:
                _stop(choice, str(stopped))
                changed = True
        if warnings := self._notes.warnings():
            answer["nx_warnings"] = warnings
            changed = True
        self.added.total_ms = (self._clock() - started) * 1000
        return json.dumps(answer).encode() if changed else data

    async def _whole_choice(self, choice: dict[str, Any]) -> bool:
        changed = False
        read: list[str] = []
        stops = False
        for inside, key, call in _texts_of(choice, "message"):
            text = inside[key]
            read.append(text)
            new, stopping = self._check_text(text, is_call=call is not None)
            stops |= stopping
            if new != text:
                inside[key], changed = new, True
        if stops:
            raise self._guard.stopped()
        text = "\n\n".join(read)
        if text.strip():
            await self._ask_all(text)
        if changed and choice.get("logprobs") is not None:
            choice["logprobs"] = None  # It repeats the text, word by word.
        return changed

    def _check_text(self, text: str, *, is_call: bool) -> tuple[str, bool]:
        """The text without what was removed, and whether the answer has to stop."""
        stops = False

        def change(part: str) -> str:
            nonlocal stops
            hits = self._guard.find(part, SAID, self._notes)
            stops |= any(self._guard.does(hit.rule, GuardAction.BLOCK) for hit in hits)
            removed = [hit for hit in hits if self._guard.does(hit.rule, GuardAction.REDACT)]
            return without(part, removed) if removed else part

        if is_call:
            # What a tool gets is JSON. There, "\u0062omb" is the same word as "bomb".
            with contextlib.suppress(ValueError):
                before = json.loads(text)
                after = change_texts(before, change)
                return (text if after == before else json.dumps(after, ensure_ascii=False)), stops
        return change(text), stops

    async def _ask_all(self, text: str) -> None:
        """Rules that ask a small model, about a whole text."""
        for rule in self._loggers:
            self._later(rule, SAID, text)
        waiting = [self._applies(rule, text) for rule in (*self._stoppers, *self._warners)]
        for result in await asyncio.gather(*waiting, return_exceptions=True):
            if isinstance(result, BaseException):
                raise result
            if result is not None and self._guard.does(result, GuardAction.BLOCK):
                raise self._guard.stopped()

    async def _applies(self, rule: GuardRule, text: str) -> GuardRule | None:
        try:
            applies = await self._ask(rule, self._guard.line_id, text)
        except CheckFailedError:
            self._guard.failed(rule, self._notes, SAID)
            return None
        if not applies:
            return None
        self._notes.add(rule, SAID)
        return rule

    # --- in pieces ---

    async def stream(self, pieces: AsyncIterator[bytes]) -> AsyncGenerator[bytes]:
        """The pieces for the caller. It ends early when a rule stops the answer."""
        queue: asyncio.Queue[_Piece | _Asked | BaseException | None] = asyncio.Queue(_MOST_WAITING)
        reader = asyncio.create_task(self._read(pieces, queue))
        text = _Text(self, queue)
        try:
            while True:
                item = await queue.get()
                if isinstance(item, BaseException):
                    raise item  # The model server broke off. What still waits is not checked.
                out = await text.take(item)
                if out:
                    yield out
                if text.is_over:
                    return
        finally:
            for task in (reader, *text.tasks):
                task.cancel()
            await asyncio.gather(reader, *text.tasks, return_exceptions=True)

    async def _read(self, pieces: AsyncIterator[bytes], queue: asyncio.Queue[Any]) -> None:
        try:
            buffer = b""
            async for data in pieces:
                arrived = self._clock()
                buffer += data
                while found := _END_OF_EVENT.search(buffer):
                    raw, buffer = buffer[: found.end()], buffer[found.end() :]
                    await queue.put(_Piece(raw, arrived))
            if buffer:
                await queue.put(_Piece(buffer, self._clock()))
            await queue.put(None)
        except Exception as error:
            await queue.put(error)


_END_OF_EVENT = re.compile(rb"\r?\n\r?\n|\r\r")


@dataclass(slots=True)
class _Piece:
    """One event of the stream."""

    raw: bytes
    arrived: float
    data: dict[str, Any] | None = None
    parts: list[_Part] = field(default_factory=list)
    ends: list[int] = field(default_factory=list)
    """The choices that end with this piece."""


@dataclass(slots=True)
class _Part:
    """A bit of text in a piece."""

    channel: _Channel
    start: int
    end: int
    choice: dict[str, Any]
    inside: dict[str, Any]
    key: str


@dataclass(slots=True)
class _Asked:
    """A small model has read a part of the answer."""

    channel: _Channel
    rule: GuardRule
    end: int
    applies: bool
    failure: StoppedError | None = None


@dataclass(slots=True, eq=False)
class _Channel:
    """A text that grows. The places in it count from its beginning."""

    choice: int
    is_call: bool = False
    """It goes to a tool, so it is checked as a whole."""
    text: str = ""
    offset: int = 0
    """So much of the beginning is not kept any more."""
    is_done: bool = False
    is_checked: bool = False
    """It is done, and all of it was looked at."""
    sure: list[int] = field(default_factory=list)
    """For each rule that knows places: up to where it is sure."""
    asked: dict[str, int] = field(default_factory=dict)
    passed: dict[str, int] = field(default_factory=dict)
    """For each rule that asks a model and can stop: up to where it was asked, and said no."""
    removed: list[tuple[int, int]] = field(default_factory=list)
    """Places where something else stands now."""
    instead: str | None = None
    """What a tool gets instead of all of it."""

    @property
    def end(self) -> int:
        return self.offset + len(self.text)

    @property
    def safe(self) -> int:
        """Everything before this place can go out."""
        if self.is_call and not self.is_checked:
            return -1
        return min([self.end, *self.sure, *self.passed.values()])


class _Text:
    """All that is known about one streamed answer."""

    def __init__(self, check: AnswerCheck, queue: asyncio.Queue[Any]) -> None:
        self._check = check
        self._guard = check._guard
        self._notes = check._notes
        self._queue = queue
        self._waiting: deque[_Piece] = deque()
        self._open: dict[_Place, _Channel] = {}
        self._channels: list[_Channel] = []
        self._read: dict[int, list[str]] = {}
        """All that each choice has said, for the rules that ask a model at the end."""
        self._keeps_all = bool(check._warners or check._loggers)
        self._last: dict[str, Any] = {}
        self._arrived = 0.0
        self._came_to_end = False
        self._has_said = False
        self.tasks: set[asyncio.Task[None]] = set()
        self.is_over = False

    async def take(self, item: _Piece | _Asked | None) -> bytes:
        """What can go to the caller now."""
        try:
            if isinstance(item, _Asked):
                self._hear(item)
            elif item is None:
                self._came_to_end = True
                self._finish(None)
            else:
                self._arrived = item.arrived
                self._add(item)
            for channel in list(self._channels):
                self._look(channel)
            if self._has_ended(item):
                await self._ask_at_the_end()
        except StoppedError as stopped:
            return self._stop(stopped)
        out = self._release()
        if self._came_to_end and not self._waiting:
            self.is_over = True
            self._check.added.total_ms = (self._check._clock() - self._arrived) * 1000
        return out

    # --- what comes in ---

    def _add(self, piece: _Piece) -> None:
        self._waiting.append(piece)
        text = _data_of(piece.raw)
        if text is None:
            return
        if text.strip() == b"[DONE]":
            self._finish(None)
            return
        with contextlib.suppress(ValueError):
            found = json.loads(text)
            piece.data = found if isinstance(found, dict) else None
        if piece.data is None:
            return
        self._last = piece.data
        for choice in piece.data.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            index = int(choice.get("index") or 0)
            for inside, key, call in _texts_of(choice, "delta"):
                channel = self._channel((index, key, call), is_call=call is not None)
                start = channel.end
                channel.text += inside[key]
                if self._keeps_all:
                    self._read.setdefault(index, []).append(inside[key])
                piece.parts.append(_Part(channel, start, channel.end, choice, inside, key))
            if choice.get("finish_reason") is not None:
                piece.ends.append(index)
                self._finish(index)

    def _channel(self, place: _Place, *, is_call: bool) -> _Channel:
        """When the model goes on in another field, the text before is complete."""
        if place not in self._open:
            self._finish(place[0])
            channel = _Channel(place[0], is_call)
            channel.sure = [0] * len(self._check._finders)
            if not is_call:
                channel.passed = {rule.id: 0 for rule in self._check._stoppers}
            self._open[place] = channel
            self._channels.append(channel)
        return self._open[place]

    def _finish(self, choice: int | None) -> None:
        for place, channel in list(self._open.items()):
            if choice is None or channel.choice == choice:
                channel.is_done = True
                del self._open[place]

    # --- looking at it ---

    def _look(self, channel: _Channel) -> None:
        if channel.is_checked:
            return
        if channel.is_call:
            if channel.is_done:
                self._look_at_call(channel)
            return
        hits: list[Hit] = []
        for at, finder in enumerate(self._check._finders):
            hits += self._scan(channel, at, finder)
        removed = [
            (it.start, it.end) for it in hits if self._guard.does(it.rule, GuardAction.REDACT)
        ]
        channel.removed = merged([*channel.removed, *removed])
        stops = [hit.start for hit in hits if self._guard.does(hit.rule, GuardAction.BLOCK)]
        if stops:
            channel.sure.append(min(stops))
            raise self._guard.stopped()
        for rule in self._check._stoppers:
            self._send_part(channel, rule)
        channel.is_checked = channel.is_done
        self._forget(channel)

    def _scan(self, channel: _Channel, at: int, finder: Finder) -> list[Hit]:
        start = channel.sure[at] - channel.offset
        found, sure = self._guard.scan(
            finder, channel.text, start, channel.is_done, self._notes, SAID
        )
        channel.sure[at] = channel.offset + sure
        return [
            Hit(hit.rule, channel.offset + hit.start, channel.offset + hit.end) for hit in found
        ]

    def _look_at_call(self, channel: _Channel) -> None:
        new, stops = self._check._check_text(channel.text, is_call=True)
        if stops:
            raise self._guard.stopped()
        if new != channel.text:
            channel.instead = new
        channel.sure = [channel.end]
        for rule in self._check._stoppers:
            channel.passed[rule.id] = 0
            self._send(channel, rule, channel.end)
        channel.is_checked = True

    def _forget(self, channel: _Channel) -> None:
        """The beginning is not needed any more. Long answers stay quick to check like this."""
        keep = min([*channel.sure, *channel.asked.values(), channel.end]) - CONTEXT
        if keep - channel.offset > 1_000:
            channel.text = channel.text[keep - channel.offset :]
            channel.offset = keep

    # --- asking a small model on the way ---

    def _send_part(self, channel: _Channel, rule: GuardRule) -> None:
        asked = channel.asked.setdefault(rule.id, 0)
        if channel.passed[rule.id] < asked:
            return  # It still reads the part before.
        new = channel.text[asked - channel.offset :]
        if channel.is_done or len(new) >= ASK_AT_LATEST:
            length = len(new)
        else:
            ends = [it.end() for it in _SENTENCE.finditer(new) if it.end() >= ASK_AFTER]
            length = ends[-1] if ends else 0
        if length:
            self._send(channel, rule, asked + length)

    def _send(self, channel: _Channel, rule: GuardRule, end: int) -> None:
        start = max(0, channel.asked.get(rule.id, 0) - channel.offset - CONTEXT)
        text = channel.text[start : end - channel.offset]
        channel.asked[rule.id] = end
        if not text.strip():
            channel.passed[rule.id] = end
            return

        async def ask() -> None:
            asked = _Asked(channel, rule, end, applies=False)
            try:
                asked.applies = await self._check._applies(rule, text) is not None
            except StoppedError as stopped:
                asked.failure = stopped
            await self._queue.put(asked)

        task = asyncio.create_task(ask())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _hear(self, asked: _Asked) -> None:
        if asked.failure is not None:
            raise asked.failure
        if asked.applies:
            raise self._guard.stopped()
        channel = asked.channel
        channel.passed[asked.rule.id] = asked.end
        if channel.end > asked.end and channel.is_checked:
            self._send_part(channel, asked.rule)

    def _has_ended(self, item: _Piece | _Asked | None) -> bool:
        return isinstance(item, _Piece) and bool(item.ends) and self._keeps_all

    async def _ask_at_the_end(self) -> None:
        for index in self._waiting[-1].ends:
            text = "".join(self._read.pop(index, []))
            for rule in self._check._loggers:
                self._check._later(rule, SAID, text)
            if text.strip():
                await asyncio.gather(
                    *(self._check._applies(rule, text) for rule in self._check._warners)
                )

    # --- what goes out ---

    def _release(self) -> bytes:
        out = bytearray()
        while self._waiting and all(
            self._guard.is_test or part.end <= part.channel.safe for part in self._waiting[0].parts
        ):
            piece = self._waiting.popleft()
            if any(part.end > part.start for part in piece.parts):
                self._note_first(piece)
            out += self._written(piece)
        return bytes(out)

    def _note_first(self, piece: _Piece) -> None:
        if self._check.added.first_ms is None:
            self._check.added.first_ms = (self._check._clock() - piece.arrived) * 1000

    def _written(self, piece: _Piece, until: int | None = None) -> bytes:
        """The piece as it came, or without what was removed from it."""
        changed = False
        for part in piece.parts:
            text = part.inside[part.key]
            new = _left_of(text, part, until)
            self._has_said |= bool(new)
            if new != text:
                part.inside[part.key] = new
                if part.choice.get("logprobs") is not None:
                    part.choice["logprobs"] = None  # It repeats the text, word by word.
                changed = True
        if piece.data is not None and piece.ends and (warnings := self._notes.warnings()):
            piece.data["nx_warnings"] = warnings
            changed = True
        return _event(piece.data) if changed and piece.data is not None else piece.raw

    def _stop(self, stopped: StoppedError) -> bytes:
        """What is certain still goes out. Then the caller reads why there is no more."""
        out = bytearray(self._release())
        if self._waiting:
            first = self._waiting[0]
            if len(first.parts) == 1 and not first.parts[0].channel.is_call:
                part = first.parts[0]
                if part.start < (safe := part.channel.safe):
                    first.ends.clear()
                    part.choice["finish_reason"] = None
                    out += self._written(first, safe)
        self.is_over = True
        frame = {name: self._last[name] for name in _FRAME if name in self._last}
        index = min((channel.choice for channel in self._channels), default=0)
        message = f"\n\n{stopped}" if self._has_said else str(stopped)
        is_chat = "chat" in str(self._last.get("object", "chat"))
        for text, reason in ((message, None), ("", "content_filter")):
            said: dict[str, Any] = {"text": text}
            if is_chat:
                said = {"delta": {"content": text} if text else {}}
            choice = {"index": index, **said, "finish_reason": reason}
            out += _event(frame | {"choices": [choice]})
        out += b"data: [DONE]\n\n"
        return bytes(out)


_FRAME = ("id", "object", "created", "model", "system_fingerprint")


def _left_of(text: str, part: _Part, until: int | None) -> str:
    """What stands in this part now. "[removed]" comes where the removed place begins."""
    channel = part.channel
    if channel.is_call:
        if channel.instead is None:
            return text
        instead, channel.instead = channel.instead, ""  # The first part has all of it.
        return instead
    out, at = [], part.start
    for start, end in channel.removed:
        if end <= part.start or start >= part.end:
            continue
        if start >= part.start:
            out += [text[at - part.start : start - part.start], REMOVED]
        at = max(at, min(end, part.end))
    last = part.end if until is None else max(at, until)
    return "".join(out) + text[at - part.start : last - part.start]


def _event(data: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(data).encode() + b"\n\n"


def _data_of(event: bytes) -> bytes | None:
    """None for a comment, which only keeps the line open."""
    lines = [
        line[5:].removeprefix(b" ") for line in event.splitlines() if line.startswith(b"data:")
    ]
    return b"\n".join(lines) if lines else None


def _texts_of(
    choice: dict[str, Any], message: str
) -> Iterator[tuple[dict[str, Any], str, int | None]]:
    """Each text of an answer: where it stands, and for a tool the number of the call."""
    if choice.get("text") and isinstance(choice["text"], str):
        yield choice, "text", None
    inside = choice.get(message)
    if not isinstance(inside, dict):
        return
    for key in TEXTS:
        if inside.get(key) and isinstance(inside[key], str):
            yield inside, key, None
    calls = inside.get("tool_calls")
    for at, call in enumerate(calls if isinstance(calls, list) else []):
        if not isinstance(call, dict):
            continue
        for kind, key in (("function", "arguments"), ("custom", "input")):
            asked = call.get(kind)
            # Also without any text yet: the agent must not see half of a call.
            if isinstance(asked, dict) and isinstance(asked.setdefault(key, ""), str):
                yield asked, key, int(call.get("index") or at)
    old = inside.get("function_call")
    if isinstance(old, dict) and isinstance(old.setdefault("arguments", ""), str):
        yield old, "arguments", -1


def _stop(choice: dict[str, Any], message: str) -> None:
    """Nothing of the answer is left, only why."""
    if isinstance(choice.get("message"), dict):
        choice["message"] = {"role": "assistant", "content": message}
    else:
        choice["text"] = message
    choice["finish_reason"] = "content_filter"
    if choice.get("logprobs") is not None:
        choice["logprobs"] = None
