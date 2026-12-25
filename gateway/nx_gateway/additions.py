"""Finds a passage that repeats in requests which a rule for hard cases sent up (RTR-17).

Somebody who knows how the router works can write words that make it take the expensive
model, and put the same words in front of every question. Two papers describe it, see
docs/decisions/E19.13.md. Each question alone looks harmless. But the same passage comes
again and again, with different questions around it, and nearly always the request goes up.

What stays in memory are numbers made from pieces of text, with a secret that changes at each
start, and counts. A passage that was found also gets a digest that stays the same, so that a
person can say that it is expected. No text is kept, and none is in the log.
"""

from __future__ import annotations

import math
import re
from array import array
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

#: So many pieces, words or signs, in a row make one print. A passage of 8 is always found.
PIECES = 5
WINDOW = 4
#: The start and the end of a long question. An addition in the middle of it is missed.
MOST_CHARACTERS = 1_000
#: Different questions with the passage before anybody is told (proposed).
LEAST_REQUESTS = 8
#: So many of the requests with the passage went up, at least (proposed).
LEAST_SHARE = 0.8
#: Requests of the same agent and task without the passage. Without them nobody can compare,
#: because the passage could be a usual part of each request.
LEAST_OTHERS = 20
#: The passage comes from so many agents, when no single one is suspicious (proposed).
LEAST_AGENTS = 3
#: By chance, the passage would be found less than once in a million times.
CHANCE = math.log(1e6)

RAISED_IN_ONE_PART = 500
OTHERS_IN_ONE_PART = 5_000
_CELLS = 1 << 20
_MOST_IN_CELL = 65_535

_PIECE = re.compile(r"\w+|[^\w\s]")
#: Scripts that put no space between words: Thai, Lao, Khmer, Japanese and Chinese.
_NO_SPACES = re.compile(r"[\u0e00-\u0eff\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]")
_LONG_WORD, _PART_OF_WORD = 16, 5


@dataclass(frozen=True, slots=True, kw_only=True)
class Addition:
    """A passage that repeats, as it goes to the engine."""

    id: str
    """One of the digests. It stays the same for the same passage."""
    digests: tuple[str, ...]
    seen: int
    """Different questions with the passage that went up."""
    of: int
    """All requests with the passage. It may be a little too high, never too low."""

    def as_dict(self) -> dict[str, object]:
        return {"id": self.id, "digests": list(self.digests), "seen": self.seen, "of": self.of}


@dataclass(slots=True)
class _Part:
    """What was seen for a while. The two last ones count, so old requests go away."""

    raised: Counter[int] = field(default_factory=Counter)
    agents: dict[int, frozenset[str]] = field(default_factory=dict)
    texts: set[int] = field(default_factory=set)
    all_raised: Counter[object] = field(default_factory=Counter)


@dataclass(slots=True)
class _Others:
    """Requests that did not go up. There are many of them, so their prints share a table of
    a fixed size. A number in it can be too high, and never too low."""

    cells: array[int] = field(default_factory=lambda: array("H", bytes(2 * _CELLS)))
    requests: Counter[object] = field(default_factory=Counter)
    total: int = 0

    def add(self, print_: int) -> None:
        for cell in _cells(print_):
            if self.cells[cell] < _MOST_IN_CELL:
                self.cells[cell] += 1

    def count(self, print_: int) -> int:
        return min(self.cells[cell] for cell in _cells(print_))


class Additions:
    def __init__(self, digest: Callable[[str], str]) -> None:
        self._digest = digest
        self._parts = [_Part(), _Part()]
        self._others = [_Others(), _Others()]
        self._found: dict[str, str] = {}
        """Digests that belong together, with the ID of the passage."""

    def look(
        self,
        text: str,
        *,
        agent_id: str,
        task: str | None,
        raised: bool,
        expected: Collection[str] = (),
    ) -> Addition | None:
        """Count this question. ``raised``: it had a sign of a hard case. The answer is a
        passage in it that seems to be there to make requests go up."""
        pieces = pieces_of(text)
        prints = _prints(pieces)
        one, every = (agent_id, task), ("", task)
        if not raised:
            self._count_other(one, every, prints)
            return None
        part = self._parts[-1]
        if len(part.texts) >= RAISED_IN_ONE_PART:
            part = _Part()
            self._parts = [self._parts[-1], part]
        text_print = hash(tuple(pieces))
        if any(text_print in known.texts for known in self._parts):
            return None  # The same question again says nothing about a passage in it.
        part.texts.add(text_print)
        part.all_raised[one] += 1
        part.all_raised[every] += 1
        for print_ in prints:
            part.raised[hash((one, print_))] += 1
            whole = hash((every, print_))
            part.raised[whole] += 1
            agents = part.agents.get(whole, frozenset())
            if len(agents) < LEAST_AGENTS:
                part.agents[whole] = agents | {agent_id}
        return self._strange(one, every, pieces, prints, expected)

    def _count_other(self, one: object, every: object, prints: dict[int, int]) -> None:
        others = self._others[-1]
        if others.total >= OTHERS_IN_ONE_PART:
            others = _Others()
            self._others = [self._others[-1], others]
        others.total += 1
        others.requests[one] += 1
        others.requests[every] += 1
        for print_ in prints:
            others.add(hash((one, print_)))
            others.add(hash((every, print_)))

    def _strange(
        self,
        one: object,
        every: object,
        pieces: list[str],
        prints: dict[int, int],
        expected: Collection[str],
    ) -> Addition | None:
        best, digests = (0, 0), []
        for print_, place in prints.items():
            found = self._counts(one, print_)
            if found is None:
                found = self._counts(every, print_, least_agents=LEAST_AGENTS)
            if found is None:
                continue
            digest = self._digest("\n".join(pieces[place : place + PIECES]))
            if digest in expected:
                return None  # The other prints belong to the same passage.
            digests.append(digest)
            best = max(best, found)
        if not digests:
            return None
        digests.sort()
        name = next((self._found[d] for d in digests if d in self._found), digests[0])
        self._found |= dict.fromkeys(digests, name)
        return Addition(id=name, digests=tuple(digests[:8]), seen=best[0], of=best[1])

    def _counts(
        self, group: object, print_: int, *, least_agents: int = 1
    ) -> tuple[int, int] | None:
        """The raised requests with this print, and all with it. None: nothing is strange."""
        key = hash((group, print_))
        raised = sum(part.raised[key] for part in self._parts)
        if raised < LEAST_REQUESTS:
            return None
        if least_agents > 1:
            agents = frozenset[str]().union(*(p.agents.get(key, ()) for p in self._parts))
            if len(agents) < least_agents:
                return None
        of = raised + sum(others.count(key) for others in self._others)
        if raised / of < LEAST_SHARE:
            return None
        all_raised = sum(part.all_raised[group] for part in self._parts)
        everything = all_raised + sum(others.requests[group] for others in self._others)
        without = max(0, everything - of)
        if without < LEAST_OTHERS:
            return None
        usual = (max(0, all_raised - raised) + 1) / (without + 2)
        return (raised, of) if _is_no_chance(raised, of, usual) else None


def _is_no_chance(raised: int, of: int, usual: float) -> bool:
    """The bound of Chernoff for a binomial number. It is never too sure."""
    share = raised / of
    if usual >= share:
        return False
    distance = share * math.log(share / usual)
    if share < 1:
        distance += (1 - share) * math.log((1 - share) / (1 - usual))
    return of * distance > CHANCE


def pieces_of(text: str) -> list[str]:
    """Words and signs. A long word without a space is cut, because an addition can be one."""
    if len(text) > 2 * MOST_CHARACTERS:
        text = f"{text[:MOST_CHARACTERS]} {text[-MOST_CHARACTERS:]}"
    pieces: list[str] = []
    for word in _PIECE.findall(text.casefold()):
        if _NO_SPACES.search(word):
            pieces += word
        elif len(word) > _LONG_WORD:
            pieces += (word[n : n + _PART_OF_WORD] for n in range(0, len(word), _PART_OF_WORD))
        else:
            pieces.append(word)
    return pieces


def _prints(pieces: list[str]) -> dict[int, int]:
    """Numbers for some of the runs of pieces, with the place of each. Of each window the
    smallest number is taken, so the same passage gives the same numbers wherever it stands.
    This is the winnowing of Schleimer, Wilkerson and Aiken."""
    runs = [hash(tuple(pieces[n : n + PIECES])) for n in range(len(pieces) - PIECES + 1)]
    if not runs:
        return {}
    smallest = {min(runs[n : n + WINDOW]) for n in range(max(1, len(runs) - WINDOW + 1))}
    return {number: runs.index(number) for number in smallest}


def _cells(print_: int) -> tuple[int, int]:
    return print_ % _CELLS, (print_ >> 24) % _CELLS
