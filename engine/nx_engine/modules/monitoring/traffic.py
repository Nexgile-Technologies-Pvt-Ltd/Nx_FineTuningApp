"""Does the live traffic differ from the start? Only counting, without a database.

The numbers marked "proposed" were chosen with simulated traffic, see docs/decisions/E18.2.md.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import blake2b

from nx_engine.contracts.monitoring import InputKind, InputMove
from nx_engine.modules.monitoring.judge import Share, difference

DAY = timedelta(days=1)
WIDTHS = (7, 14, 28)
"""Always whole weeks, because people ask something else on a Sunday than on a Monday. The
shortest one with enough requests is used."""
LONGEST = WIDTHS[-1]
MIN_REQUESTS = 100
"""Fewer requests say too little about what people ask (proposed)."""
MIN_SCORED = 50
"""Fewer scored answers say too little about the quality (proposed)."""
MIN_MOVE = 0.10
"""A task that goes from 20% to 29% of the requests is no news. From 20% to 30% it is (proposed)."""
MIN_DROP = 0.05
"""A smaller change of the quality is no news, however sure it is (proposed)."""
Z_INPUTS = 4.0
"""Wide intervals, because hundreds of words are compared every day (proposed)."""
Z_QUALITY = 3.0
"""Wider than for a check, because the same question is asked every day (proposed)."""
MOST_MOVES = 5
"""Of each kind, the largest ones. A person reads no more."""
_LONGEST_TEXT = 4000
_BUCKETS = 4096

LENGTHS = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768)


@dataclass(frozen=True, slots=True, kw_only=True)
class Profile:
    """What some requests looked like, as counts. No text can be read from it."""

    requests: int = 0
    questions: int = 0
    """Stored questions whose words were counted."""
    counts: Mapping[InputKind, Mapping[str, int]] = field(default_factory=dict)

    def total(self, kind: InputKind) -> int:
        """A question has many words, and a request has one task, one agent and one length."""
        if kind is InputKind.WORDS:
            return self.questions
        return sum(self.counts.get(kind, {}).values())


def merged(profiles: Iterable[Profile]) -> Profile:
    requests = questions = 0
    counts: dict[InputKind, Counter[str]] = {kind: Counter() for kind in InputKind}
    for profile in profiles:
        requests += profile.requests
        questions += profile.questions
        for kind, values in profile.counts.items():
            counts[kind].update(values)
    return Profile(requests=requests, questions=questions, counts=counts)


def length_class(tokens: int) -> str:
    """The largest length that still belongs to the class, or "more"."""
    return next((str(limit) for limit in LENGTHS if tokens <= limit), "more")


def length_words(value: str) -> str:
    if value == "more":
        return f"more than {LENGTHS[-1]:,} tokens"
    at = LENGTHS.index(int(value))
    return f"{LENGTHS[at - 1] + 1:,} to {LENGTHS[at]:,} tokens" if at else f"up to {value} tokens"


_WORD = re.compile(r"[^\W\d_]{3,}")
_WITHOUT_SPACES = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]+"
)
"""Thai, Lao, Burmese, Khmer, Japanese and Chinese are written without spaces between words."""


def words_of(question: str) -> set[str]:
    """Each word once. Languages without spaces give pairs of signs."""
    text = unicodedata.normalize("NFKC", question[:_LONGEST_TEXT]).casefold()
    found: set[str] = set()
    for run in _WITHOUT_SPACES.findall(text):
        found.update(run[at : at + 2] for at in range(len(run) - 1))
    found.update(_WORD.findall(_WITHOUT_SPACES.sub(" ", text)))
    return found


def bucket(word: str) -> str:
    """Only this number is stored, never the word. Several words share one number."""
    digest = blake2b(word.encode("utf-8"), digest_size=4).digest()
    return str(int.from_bytes(digest) % _BUCKETS)


def buckets_of(question: str) -> set[str]:
    return {bucket(word) for word in words_of(question)}


def window(sizes: Mapping[datetime, int], end: datetime, enough: int, since: datetime) -> int:
    """The shortest number of days up to ``end`` with enough requests, and 0 when there is
    none. No day before ``since`` counts."""
    for width in WIDTHS:
        first = end - width * DAY
        if first >= since and sum(_between(sizes, first, end)) >= enough:
            return width
    return 0


def _between(sizes: Mapping[datetime, int], first: datetime, end: datetime) -> Iterator[int]:
    return (size for day, size in sizes.items() if first <= day < end)


def moves(now: Profile, start: Profile) -> list[InputMove]:
    """What is asked clearly more or less often than at the start, the largest first."""
    found = [move for kind in InputKind for move in _largest(_moves_of(kind, now, start))]
    return _largest(found, len(found))


def _largest(found: Iterable[InputMove], most: int = MOST_MOVES) -> list[InputMove]:
    def order(it: InputMove) -> tuple[float, str, str]:
        return (-abs(it.share - it.start_share), it.kind, it.value)

    return sorted(found, key=order)[:most]


def _moves_of(kind: InputKind, now: Profile, start: Profile) -> Iterator[InputMove]:
    size, start_size = now.total(kind), start.total(kind)
    if min(size, start_size) < MIN_REQUESTS:
        return
    counts, start_counts = now.counts.get(kind, {}), start.counts.get(kind, {})
    for value in sorted({*counts, *start_counts}):
        share, start_share = counts.get(value, 0) / size, start_counts.get(value, 0) / start_size
        if abs(share - start_share) < MIN_MOVE - 1e-9:
            continue
        _, low, high = difference(
            Share.of(counts.get(value, 0), size, z=Z_INPUTS),
            Share.of(start_counts.get(value, 0), start_size, z=Z_INPUTS),
        )
        if low > 0 or high < 0:
            yield InputMove(
                kind=kind, value=value, label=value, share=share, start_share=start_share
            )


def name_the_words(found: Sequence[InputMove], questions: Iterable[str]) -> dict[str, str]:
    """The word behind each number: the most frequent one of the questions that can still be
    read. Only a word that at least five questions have, so that it says nothing about one
    person."""
    wanted = {it.value for it in found if it.kind is InputKind.WORDS}
    seen: Counter[str] = Counter()
    for question in questions:
        seen.update(word for word in words_of(question) if bucket(word) in wanted)
    names: dict[str, str] = {}
    for word, count in sorted(seen.items(), key=lambda it: (-it[1], it[0])):
        if count >= 5:
            names.setdefault(bucket(word), word)
    return names


def is_drawn(trace_id: str, rate: float) -> bool:
    return chance(trace_id) < rate


def chance(trace_id: str) -> float:
    """From 0 to 1, and the same each time. So a crash never draws a second sample."""
    digest = blake2b(trace_id.encode("utf-8"), digest_size=8, person=b"nx-live-sample").digest()
    return int.from_bytes(digest) / 2**64
