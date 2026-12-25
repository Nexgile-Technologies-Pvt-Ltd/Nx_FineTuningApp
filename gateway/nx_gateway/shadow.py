"""A second model answers some requests too, and nobody gets to see its answer.

Everything here begins when the caller has the whole real answer, so nobody waits for it. A
model on this computer shares the processor or the GPU with the real ones. So its shadow gives
way as soon as a real request comes, and tries again later.

No tool ever runs for a shadow. The agent runs its own tools, and it does not know of this
answer. A request for which the service itself would run a tool gets no shadow.

The answers never get to the disk. When the engine wants to score them, they wait in memory
until it has fetched them. The same place keeps a sample of the answers of a new model while
its task moves in steps.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from nx_gateway.attempt import CHAT, Attempt, Message, Reply
from nx_gateway.decide import (
    Book,
    Moving,
    Request,
    Verdict,
    for_shadow,
    is_drawn,
    stays_here,
)
from nx_gateway.errors import GatewayError
from nx_gateway.fallback import service_runs_tools
from nx_gateway.ids import new_id
from nx_gateway.log import Entry
from nx_gateway.settings import Shadow, Target
from nx_gateway.signals import Answer
from nx_gateway.timing import Stopwatch

if TYPE_CHECKING:
    from nx_gateway.runtime import Runtime

logger = logging.getLogger(__name__)

#: All numbers here are proposed.
MOST_AT_ONCE = 4
MOST_WAITING = 100
MOST_WAITING_BYTES = 50 * 1024 * 1024
#: A shadow on this computer that had to give way this often is given up.
MOST_TRIES = 3
#: Answers that the engine has not fetched for this long are thrown away.
KEEP_TEXTS_SECONDS = 600.0
MOST_TEXTS = 200
MOST_TEXTS_BYTES = 50 * 1024 * 1024

#: Fields that mean nothing for an answer that nobody gets, or that would leave traces of it.
_NOT_FOR_SHADOWS = (
    "stream",
    "stream_options",
    "store",
    "metadata",
    "n",
    "logprobs",
    "top_logprobs",
)

RUNS_A_TOOL = "router.shadow_runs_a_tool"
TOO_BUSY = "router.shadow_too_busy"
STOPPED = "router.shadow_stopped"


class ShadowResult(StrEnum):
    ANSWERED = "answered"
    FAILED = "failed"
    SKIPPED = "skipped"
    """The model was not asked."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Drawn:
    """A request that a shadow answers too, once the caller has the real answer."""

    shadow: Shadow
    task: str
    request: Request
    payload: Mapping[str, Any]
    size: int
    stays_here: bool
    """See ``Texts.local_only``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Sample:
    """A request that the new model of a move got. The engine scores the answer."""

    move_id: str
    target_id: str
    messages: object
    stays_here: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Texts:
    """For the engine only, which scores the answers: two of them for a shadow, and the real
    one alone for a move."""

    id: str
    shadow_id: str | None = None
    rollout_id: str | None = None
    messages: Sequence[Mapping[str, str]]
    real: str
    shadow: str | None = None
    local_only: bool
    """A hard limit counted for this request, so its texts must stay on this computer."""

    @property
    def size(self) -> int:
        texts = (message["content"] for message in self.messages)
        return sum(map(len, (self.real, self.shadow or "", *texts)))


@dataclass(slots=True, kw_only=True)
class _Work:
    drawn: Drawn
    target: Target
    real: Entry
    real_text: str | None
    entry: Entry
    tries: int = 0


@dataclass(slots=True)
class Shadows:
    runtime: Runtime
    _waiting: deque[_Work] = field(default_factory=deque)
    _running: dict[asyncio.Task[None], _Work] = field(default_factory=dict)
    _texts: deque[Texts] = field(default_factory=deque)
    _is_closed: bool = False

    def draw(
        self, book: Book, request: Request, task: str | None, payload: Mapping[str, Any], size: int
    ) -> Drawn | None:
        """Decides nothing for the real request."""
        shadow = next((s for s in book.settings.shadows if s.task == task), None)
        if shadow is None or task is None or request.id is None:
            return None
        if not is_drawn(shadow.id, shadow.percent, request.id):
            return None
        return Drawn(
            shadow=shadow,
            task=task,
            request=request,
            payload=payload,
            size=size,
            stays_here=stays_here(book, request, task),
        )

    def begin(self, drawn: Drawn, real: Entry, answer: Answer | None) -> None:
        """The caller has the whole real answer now."""
        target = self.runtime.book.targets.get(drawn.shadow.target_id)
        if self._is_closed or target is None or real.target_id == target.id:
            return
        entry = Entry(
            id=new_id(),
            at=datetime.now(UTC),
            operation=CHAT,
            project_id=real.project_id,
            task=drawn.task,
        )
        text = _plain(answer) if drawn.shadow.keeps_texts else None
        work = _Work(drawn=drawn, target=target, real=real, real_text=text, entry=entry)
        waiting = sum(one.drawn.size for one in self._waiting) + drawn.size
        if service_runs_tools(drawn.payload):
            self._end(work, ShadowResult.SKIPPED, RUNS_A_TOOL)
        elif len(self._waiting) >= MOST_WAITING or waiting > MOST_WAITING_BYTES:
            self._end(work, ShadowResult.SKIPPED, TOO_BUSY)
        else:
            self._waiting.append(work)
            self.go_on()

    def go_on(self) -> None:
        """Start what may run now. Called again whenever something has ended."""
        blocked = []
        while self._waiting and len(self._running) < MOST_AT_ONCE and not self._is_closed:
            work = self._waiting.popleft()
            if work.target.is_local and self._real_work_here():
                blocked.append(work)
                continue
            task = asyncio.create_task(self._run(work))
            self._running[task] = work
            task.add_done_callback(self._ended)
        self._waiting.extendleft(reversed(blocked))

    def _real_work_here(self) -> bool:
        targets = self.runtime.book.targets
        return any(t in targets and targets[t].is_local for t in self.runtime.in_flight)

    def give_way(self) -> None:
        """A real request comes to a model on this computer."""
        for task, work in self._running.items():
            if work.target.is_local:
                task.cancel()

    def _ended(self, task: asyncio.Task[None]) -> None:
        work = self._running.pop(task)
        if task.cancelled():
            work.tries += 1
            if self._is_closed:
                self._end(work, ShadowResult.FAILED, STOPPED)
            elif work.tries >= MOST_TRIES:
                self._end(work, ShadowResult.SKIPPED, TOO_BUSY)
            else:
                self._waiting.appendleft(work)
        elif (error := task.exception()) is not None:
            # Its message could hold text.
            logger.error("A shadow could not run: %s", type(error).__name__)
            self._end(work, ShadowResult.FAILED, "router.internal_error")
        self.go_on()

    async def _run(self, work: _Work) -> None:
        runtime, entry, drawn = self.runtime, work.entry, work.drawn
        book, now = runtime.book, datetime.now(UTC)
        target = book.targets.get(work.target.id)
        if target is None or all(one.id != drawn.shadow.id for one in book.settings.shadows):
            self._end(work, ShadowResult.SKIPPED, STOPPED)  # Somebody has ended it.
            return
        work.target = target
        counted = work.real.input_tokens or drawn.request.input_tokens
        request = replace(drawn.request, at=now, input_tokens=counted, counted_tokens=counted)
        used = runtime.tally.used(now)
        allowed = for_shadow(book, request, drawn.task, drawn.shadow, used=used)
        if allowed.verdict is Verdict.REFUSED:
            self._end(work, ShadowResult.SKIPPED, allowed.reason_code)
            return
        entry.at = now
        entry.details["request_tokens"] = counted
        runtime.tally.hold(entry, target, allowed.cost_picos or 0, shadow_id=drawn.shadow.id)
        watch, answer = Stopwatch(), Answer()
        result, code = ShadowResult.FAILED, "router.internal_error"
        try:
            attempt = Attempt(
                settings=book.settings,
                target=target,
                key=runtime.service_key(target),
                client=runtime.client_for(target),
                payload={k: v for k, v in drawn.payload.items() if k not in _NOT_FOR_SHADOWS},
                entry=entry,
                reply=Reply(_nobody, entry.id, watch, runtime.masker),
                watch=watch,
                looks=True,
                holds=True,
                answer=answer,
            )
            async with asyncio.timeout(book.settings.timeouts.total_seconds):
                await attempt.run()
        except asyncio.CancelledError:
            runtime.tally.release(entry.id)
            raise
        except TimeoutError:
            code = "router.time_limit"
        except GatewayError as error:
            code = error.code
        else:
            result = ShadowResult.ANSWERED
        entry.total_ms = watch.elapsed_ms()
        self._end(work, result, code if result is ShadowResult.FAILED else None, answer)

    def _end(
        self, work: _Work, result: ShadowResult, code: str | None, answer: Answer | None = None
    ) -> None:
        entry, real, drawn, target = work.entry, work.real, work.drawn, work.target
        texts = self._to_score(work, answer) if result is ShadowResult.ANSWERED else None
        if texts is not None:
            self._keep(texts)
        names = ("input_tokens", "cached_input_tokens", "output_tokens", "total_ms")
        number = self.runtime.log.add_shadow(
            entry.id,
            entry.at,
            {
                "shadow_id": drawn.shadow.id,
                "request_id": real.id,
                "task": drawn.task,
                "project_id": entry.project_id,
                "agent_id": real.agent_id,
                "target_id": target.id,
                "line_id": target.line_id,
                "version_id": target.version_id,
                "endpoint_id": target.endpoint_id,
                "kind": target.kind.value,
                **{name: getattr(entry, name) for name in names},
                "usage_estimated": entry.usage_estimated,
                "result": result,
                "error_code": code,
                "calls_tools": bool(answer.calls) if answer is not None else False,
                "waits_for_score": texts is not None,
                "real": {
                    name: getattr(real, name)
                    for name in ("target_id", "version_id", "kind", *names)
                },
            },
        )
        self.runtime.tally.add(
            entry, target, self.runtime.log.instance, number, shadow_id=drawn.shadow.id
        )

    def _to_score(self, work: _Work, answer: Answer | None) -> Texts | None:
        """None when one of the answers, or the question, is more than plain text."""
        text, messages = _plain(answer), plain_messages(work.drawn.payload.get("messages"))
        if not work.drawn.shadow.keeps_texts or messages is None:
            return None
        if text is None or work.real_text is None:
            return None
        return Texts(
            id=work.entry.id,
            shadow_id=work.drawn.shadow.id,
            messages=messages,
            real=work.real_text,
            shadow=text,
            local_only=work.drawn.stays_here,
        )

    # The answers of the new model of a move

    def sample(
        self, book: Book, request: Request, moving: Moving, task: str | None, messages: object
    ) -> Sample | None:
        """Decides nothing for the request."""
        move = next((m for m in book.settings.moves if m.id == moving.id), None)
        if move is None or not moving.to_new or request.id is None:
            return None
        if not is_drawn(move.id, move.sample_percent, request.id):
            return None
        return Sample(
            move_id=move.id,
            target_id=move.to_target_id,
            messages=messages,
            stays_here=stays_here(book, request, task),
        )

    def keep_sample(self, sample: Sample, real: Entry, answer: Answer | None) -> None:
        """The caller has the whole answer now. The entry says whether anybody can score it."""
        text, messages = _plain(answer), plain_messages(sample.messages)
        real.details["sample"] = "kept" if text is not None and messages is not None else "no_text"
        if text is not None and messages is not None:
            self._keep(
                Texts(
                    id=real.id,
                    rollout_id=sample.move_id,
                    messages=messages,
                    real=text,
                    local_only=sample.stays_here,
                )
            )

    # For the engine

    def _keep(self, texts: Texts) -> None:
        self._texts.append(texts)
        while len(self._texts) > MOST_TEXTS or self._size_of_texts() > MOST_TEXTS_BYTES:
            self._texts.popleft()
        asyncio.get_running_loop().call_later(KEEP_TEXTS_SECONDS, self._forget, texts)

    def take_texts(self, most: int = MOST_TEXTS) -> list[Texts]:
        """Each of them once, the oldest first. From now on, only the engine has them."""
        return [self._texts.popleft() for _ in range(min(most, len(self._texts)))]

    def _forget(self, texts: Texts) -> None:
        if texts in self._texts:
            self._texts.remove(texts)

    def _size_of_texts(self) -> int:
        return sum(texts.size for texts in self._texts)

    def in_flight(self) -> Counter[str]:
        """The open requests of each model, so that nobody stops it now."""
        return Counter(work.target.id for work in self._running.values())

    def counts(self) -> dict[str, int]:
        return {"running": len(self._running), "waiting": len(self._waiting)}

    async def close(self) -> None:
        """Nobody waits for these answers, so the gateway does not either."""
        self._is_closed = True
        self._texts.clear()
        while self._waiting:
            self._end(self._waiting.popleft(), ShadowResult.SKIPPED, STOPPED)
        running = list(self._running)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


def _plain(answer: Answer | None) -> str | None:
    """The text of a whole answer. A call of a tool, or half an answer, cannot be scored."""
    if answer is None or answer.calls or answer.refused:
        return None
    return answer.text if answer.finish_reason == "stop" and answer.text.strip() else None


def plain_messages(messages: object) -> list[dict[str, str]] | None:
    """None when there is a picture, a tool or anything else that is no text."""
    if not isinstance(messages, list) or not messages:
        return None
    found = []
    for message in messages:
        if not isinstance(message, dict) or message.get("tool_calls"):
            return None
        role, content = message.get("role"), message.get("content")
        if isinstance(content, list):
            parts = [p.get("text") if isinstance(p, dict) else None for p in content]
            if not all(isinstance(part, str) for part in parts):
                return None
            content = "".join(str(part) for part in parts)
        role = "system" if role == "developer" else role
        if role not in ("system", "user", "assistant") or not isinstance(content, str):
            return None
        found.append({"role": role, "content": content})
    return found if found[-1]["role"] == "user" else None


async def _nobody(message: Message) -> None:
    raise AssertionError("Nobody may get the answer of a shadow.")
