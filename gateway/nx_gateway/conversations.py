"""Which model a conversation is with (RTR-16).

Another model would have to read the whole conversation again, because the prompt cache is
with the first one, and a tool loop could break. So a conversation stays with its model until
this link ends, or until there is a reason that goes into the log.

An agent can name its conversations. Without a name, a conversation is known by its texts: the
next question repeats everything before it, with the last answer. Only a digest of that is kept,
never a text.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from nx_gateway.decide import CONVERSATION_ENDED, CONVERSATION_OTHER_TASK, Bond
from nx_gateway.ids import Digests
from nx_gateway.settings import Target
from nx_gateway.signals import Signal

logger = logging.getLogger(__name__)

#: A conversation gets a fresh choice after this time, however busy it is (proposed).
MOST_HOURS = 24
#: For all agents together (proposed). About 25 MB. The one that was used longest ago goes first.
MOST_LINKS = 50_000
#: A gateway that stops without a warning forgets the changes of this time.
SAVE_SECONDS = 30.0


class Its(NamedTuple):
    """The model of a conversation, for one task."""

    target_id: str
    version_id: str | None = None
    move_id: str | None = None
    """The move that gave this model its share."""
    raised_by: str | None = None
    """The rule for hard cases that chose this model."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Link:
    """One conversation, as it was after its last answer."""

    conversation: str
    """The digest in the log, the same for the whole conversation."""
    seed: str | None
    """Decides on which side of a move it is: the ID of its first request. None for a name of
    the agent, which comes with each request and could say who the user is."""
    started_at: datetime
    used_at: datetime
    models: Mapping[str, Its]
    """The model for each task that the conversation had. "" is no task."""
    last_task: str
    tokens: int | None = None
    """How long the conversation was then, counted by the model."""
    waiting: Signal | None = None
    """A sign that the last question was a hard case. It counts at the next one."""

    def bond(self, task: str | None, now: datetime, minutes: int) -> Bond:
        """The model that the next question belongs to, and whether that still counts."""
        model = self.models.get(task or "")
        ended = None
        if now - self.used_at > timedelta(minutes=minutes) or now - self.started_at > timedelta(
            hours=MOST_HOURS
        ):
            ended = CONVERSATION_ENDED
        elif model is None:
            ended = CONVERSATION_OTHER_TASK
        model = model or self.models[self.last_task]
        return Bond(
            target_id=model.target_id,
            ended=ended,
            version_id=model.version_id,
            move_id=model.move_id,
            raised_by=model.raised_by,
            tokens=self.tokens,
        )


class Trail:
    """A digest of the texts of a conversation, up to any answer in it."""

    def __init__(self, agent_id: str) -> None:
        self._sum = hashlib.sha256(agent_id.encode())

    def copy(self) -> Trail:
        other = Trail("")
        other._sum = self._sum.copy()
        return other

    def message(self, message: Mapping[str, Any]) -> None:
        self.begin(str(message.get("role")))
        content = message.get("content")
        for part in content if isinstance(content, list) else (content,):
            text = part.get("text") if isinstance(part, dict) else part
            if isinstance(text, str):
                self.text(text)
            elif part is not None:
                self._sum.update(json.dumps(part, sort_keys=True).encode())
        calls = message.get("tool_calls")
        for call in calls if isinstance(calls, list) else ():
            if isinstance(call, dict):
                self.call(call.get("id"))
        if message.get("role") == "tool":
            self.call(message.get("tool_call_id"))

    def begin(self, role: str) -> None:
        self._sum.update(f"\0{role}\0".encode())

    def text(self, text: str) -> None:
        """Without white space, because programs like to trim an answer."""
        self._sum.update("".join(text.split()).encode("utf-8", "surrogatepass"))

    def call(self, call_id: object) -> None:
        if isinstance(call_id, str):
            self._sum.update(f"\1{call_id}".encode("utf-8", "surrogatepass"))

    def end(self) -> str:
        return self._sum.hexdigest()


class Reading:
    """The trail of one request, and later of its answer."""

    def __init__(self, agent_id: str, messages: object) -> None:
        self.after_last_answer: str | None = None
        self._trail = Trail(agent_id)
        for message in messages if isinstance(messages, list) else ():
            if isinstance(message, dict):
                self._trail.message(message)
                if message.get("role") == "assistant":
                    self.after_last_answer = self._trail.copy().end()
        self._answer = self._new_answer()

    def _new_answer(self) -> Trail:
        answer = self._trail.copy()
        answer.begin("assistant")
        self._calls: list[object] = []
        return answer

    def again(self) -> None:
        """Another model answers instead."""
        self._answer = self._new_answer()

    def kept(self) -> tuple[Trail, list[object]]:
        return self._answer, self._calls

    def back_to(self, kept: tuple[Trail, list[object]]) -> None:
        """An earlier answer is the one that counts."""
        self._answer, self._calls = kept

    def hear(self, part: Mapping[str, Any]) -> None:
        """A whole answer, or a piece of one."""
        if isinstance(text := part.get("content"), str):
            self._answer.text(text)
        calls = part.get("tool_calls")
        self._calls += [
            call["id"]
            for call in (calls if isinstance(calls, list) else ())
            if isinstance(call, dict) and call.get("id")
        ]

    def after_this_answer(self) -> str:
        trail = self._answer.copy()
        for call in self._calls:
            trail.call(call)
        return trail.end()


@dataclass(slots=True)
class Conversations:
    digests: Digests
    changed: bool = False
    _links: OrderedDict[str, Link] = field(default_factory=OrderedDict)

    def __len__(self) -> int:
        return len(self._links)

    def key_for_name(self, agent_id: str, name: str) -> str:
        return self.digests.conversation(f"{agent_id}\n{name}")

    def key_for_trail(self, trail: str) -> str:
        return self.digests.conversation(f"trail {trail}")

    def find(self, key: str | None) -> Link | None:
        return self._links.get(key) if key is not None else None

    def keep(self, key: str, link: Link) -> None:
        self._links[key] = link
        self._links.move_to_end(key)
        while len(self._links) > MOST_LINKS:
            self._links.popitem(last=False)
        self.changed = True

    def forget_old(self, now: datetime) -> None:
        """A named conversation that comes back later the same day still gets the reason why
        its model is another one."""
        while self._links:
            key, oldest = next(iter(self._links.items()))
            if now - oldest.used_at <= timedelta(hours=MOST_HOURS):
                return
            del self._links[key]
            self.changed = True

    # On the disk

    def snapshot(self) -> dict[str, Link]:
        self.changed = False
        return dict(self._links)

    def restore(self, links: Mapping[str, Link]) -> None:
        for key, link in sorted(links.items(), key=lambda item: item[1].used_at):
            self._links.setdefault(key, link)


class Talk:
    """What one request belongs to."""

    def __init__(
        self,
        conversations: Conversations,
        *,
        agent_id: str,
        name: str | None,
        messages: object,
        request_id: str,
        now: datetime,
        minutes: int,
    ) -> None:
        self.named = name is not None
        self.reading: Reading | None = None
        self._all = conversations
        self._now, self._minutes = now, minutes
        if name is not None:
            self._key: str | None = conversations.key_for_name(agent_id, name)
        else:
            self.reading = Reading(agent_id, messages)
            before = self.reading.after_last_answer
            self._key = conversations.key_for_trail(before) if before is not None else None
        self.link = conversations.find(self._key)
        self.seed = name or (self.link.seed if self.link is not None else None) or request_id
        if name is None and self.link is not None:
            self.digest = self.link.conversation
        else:
            self.digest = conversations.digests.conversation(self.seed)

    @property
    def bond_for(self) -> Callable[[str | None], Bond] | None:
        link = self.link
        if link is None:
            return None
        return lambda task: link.bond(task, self._now, self._minutes)

    @property
    def waiting(self) -> Signal | None:
        """The sign of a hard case in the last answer, unless that was too long ago."""
        bond_for = self.bond_for
        if self.link is None or bond_for is None:
            return None
        return None if bond_for(None).ended == CONVERSATION_ENDED else self.link.waiting

    def answered(
        self,
        target: Target,
        *,
        task: str | None,
        is_whole: bool,
        now: datetime,
        move_id: str | None,
        tokens: int | None,
        raised_by: str | None = None,
        waiting: Signal | None = None,
    ) -> None:
        """The conversation is with this model from now on."""
        if not self.named:
            if not is_whole or self.reading is None:
                return  # Nobody can go on after half an answer in the same words.
            self._key = self._all.key_for_trail(self.reading.after_this_answer())
        assert self._key is not None
        link = self.link
        if link is not None and link.bond(task, self._now, self._minutes).ended == (
            CONVERSATION_ENDED
        ):
            link = None
        model = Its(target.id, target.version_id, move_id, raised_by)
        self._all.keep(
            self._key,
            Link(
                conversation=self.digest,
                seed=None if self.named else self.seed,
                started_at=link.started_at if link is not None else now,
                used_at=now,
                models={**(link.models if link is not None else {}), task or "": model},
                last_task=task or "",
                tokens=tokens,
                waiting=waiting,
            ),
        )


class ConversationsFile:
    """Lets the links survive a restart. It holds digests, IDs and times."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "conversations.json"

    def load(self) -> dict[str, Link]:
        try:
            content: Any = json.loads(self._path.read_text(encoding="utf-8"))
            return {str(key): _link(values) for key, values in content["links"].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logger.warning("The links of the conversations cannot be read. They start again.")
            return {}

    def save(self, links: Mapping[str, Link]) -> None:
        content = {key: asdict(link) for key, link in links.items()}
        temporary = self._path.with_suffix(".new")
        text = json.dumps({"links": content}, default=datetime.isoformat)
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(self._path)

    async def keep_saving(self, conversations: Conversations) -> None:
        while True:
            await asyncio.sleep(SAVE_SECONDS)
            conversations.forget_old(datetime.now(UTC))
            await self.save_changes(conversations)

    async def save_changes(self, conversations: Conversations) -> None:
        if conversations.changed:
            links = conversations.snapshot()
            try:
                await asyncio.to_thread(self.save, links)
            except OSError:
                conversations.changed = True
                logger.warning("The links of the conversations could not be stored.")


def _link(values: Mapping[str, Any]) -> Link:
    times = {name: datetime.fromisoformat(values[name]) for name in ("started_at", "used_at")}
    if any(time.tzinfo is None for time in times.values()):
        raise ValueError("a time without a zone")
    models = {str(task): Its(*its) for task, its in values["models"].items()}
    waiting = Signal.read(values["waiting"]) if values.get("waiting") else None
    return Link(**{**values, **times, "models": models, "waiting": waiting})
