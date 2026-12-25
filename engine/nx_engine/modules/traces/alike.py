"""Finds out whether two conversations ask the same, without keeping their texts.

Each text gets a ``Mark``:

* a **key**: a digest of the text without differences in case, spaces and punctuation.
* a **sketch**: 64 numbers (MinHash over groups of five characters). The share of equal numbers
  estimates how much two texts have in common. Two texts are only compared when one of the 16
  **bands** of four numbers is the same, which finds 99.9% of the pairs with 80% in common.
* a digest of its **numbers**, and one byte for each longer **word**. "A water damage claim" and
  "a fire damage claim" have most characters in common, and are two questions.

No mark can be turned back into the text. ``datasets`` compares questions by the same rules
(docs/decisions/E11.8.md), but no module may use the code of another one.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

SIZE = 5
NUMBERS = 64
BANDS = NUMBERS // 4
NEAR_COPY = 0.8
"""From this share of the same groups of characters on, two texts are near copies (proposed)."""
LONG_ENOUGH = 20
"""Letters and digits (proposed). A shorter beginning of a conversation, such as "Hello, can you
help me?", says nothing about the rest of it."""
MOST_PROMPTS = 12
"""Beginnings of one conversation that are compared (proposed), and the whole of it."""

_NOT_A_WORD = re.compile(r"[\W_]+")
_NO_SPACES = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]")
"""Thai, Lao, Burmese, Khmer, Japanese and Chinese are written without spaces between words."""
_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
# Fixed, so that a stored mark stays comparable with a new one.
_random = np.random.Generator(np.random.PCG64(20261225))
_FACTORS = _random.integers(1, 2**63, NUMBERS, dtype=np.uint64) * np.uint64(2) + np.uint64(1)
_OFFSETS = _random.integers(0, 2**63, NUMBERS, dtype=np.uint64)
_POWERS = _random.integers(1, 2**63, SIZE, dtype=np.uint64) * np.uint64(2) + np.uint64(1)


@dataclass(frozen=True, slots=True)
class Mark:
    key: str
    numbers: bytes
    sketch: bytes
    words: bytes

    def bands(self) -> list[int]:
        """Two near copies have at least one of these in common. It includes the numbers."""
        cut = np.frombuffer(self.sketch, dtype="<u8")
        code = np.frombuffer(self.numbers, dtype="<u8")[0]
        places = np.arange(BANDS, dtype=np.uint64)
        mixed = (cut ^ code) * _FACTORS[0] + places * _FACTORS[1]
        # A database knows whole numbers with a sign only.
        found: list[int] = mixed.astype("<u8").view("<i8").tolist()
        return found


def normalise(text: str) -> str:
    """Lower case, one space between words, no punctuation, one form for each character."""
    return _NOT_A_WORD.sub(" ", unicodedata.normalize("NFKC", text).casefold()).strip()


def is_long_enough(text: str) -> bool:
    return len(normalise(text).replace(" ", "")) >= LONG_ENOUGH


def key_of(project_id: str, text: str) -> str:
    """Differs by project, so that nobody can look it up in a list of common texts."""
    data = normalise(text).encode("utf-8", "surrogatepass")
    return hmac.new(project_id.encode(), data, hashlib.sha256).hexdigest()[:32]


def mark(project_id: str, text: str) -> Mark:
    plain = normalise(text)
    return Mark(key_of(project_id, text), _numbers(text), _sketch(plain), _words(plain))


def are_copies(first: Mark, second: Mark) -> bool:
    return bool(copies_among(first, [second]))


def copies_among(it: Mark, others: Sequence[Mark]) -> list[str]:
    """The keys of those that say the same or nearly the same."""
    if not others:
        return []
    data = b"".join(other.sketch for other in others)
    sketches = np.frombuffer(data, dtype="<u2").reshape(len(others), NUMBERS)
    shares = (sketches == np.frombuffer(it.sketch, dtype="<u2")).mean(axis=1).tolist()
    return [
        other.key
        for other, share in zip(others, shares, strict=True)
        if other.key == it.key
        or (
            share >= NEAR_COPY
            and other.numbers == it.numbers
            and _same_words(it.words, other.words)
        )
    ]


def _numbers(text: str) -> bytes:
    found = sorted(_DIGITS.findall(unicodedata.normalize("NFKC", text)))
    return hashlib.sha256(" ".join(found).encode()).digest()[:8]


def _sketch(plain: str) -> bytes:
    # A short text is filled up, so that it has at least one group.
    data = plain.ljust(SIZE, "\0").encode("utf-32-le", "surrogatepass")
    wide = np.frombuffer(data, dtype="<u4").astype(np.uint64)
    total = len(wide) - SIZE + 1
    hashes: NDArray[np.uint64] = np.zeros(total, dtype=np.uint64)
    for place in range(SIZE):
        hashes += wide[place : place + total] * _POWERS[place]
    hashes = np.unique(hashes ^ (hashes >> np.uint64(31)))
    smallest = np.full(NUMBERS, np.iinfo(np.uint64).max, dtype=np.uint64)
    # In pieces, because a long text would need 64 times its own size in memory.
    for start in range(0, len(hashes), 4096):
        some = hashes[start : start + 4096, None]
        mixed = (some * _FACTORS + _OFFSETS) >> np.uint64(24)
        smallest = np.minimum(smallest, mixed.min(axis=0))
    return (smallest & np.uint64(0xFFFF)).astype("<u2").tobytes()


def _words(plain: str) -> bytes:
    """One byte for each longer word, in a fixed order. Only the start of a word counts, so
    "claim" and "claims" are the same. One byte is too little to find the word again."""
    return bytes(
        sorted(
            hashlib.sha256(word[:5].encode("utf-8", "surrogatepass")).digest()[0]
            for word in plain.split()
            if 3 < len(word) <= 24 and not _NO_SPACES.search(word)
        )
    )


def _same_words(first: bytes, second: bytes) -> bool:
    """Words may be added on one side. A word that was replaced makes another question."""
    if first == second:
        return True
    a, b = Counter(first), Counter(second)
    return not ((a - b) and (b - a))


def prompts_of(said: Sequence[str]) -> list[str]:
    """What the user had said so far, at each of their messages."""
    texts = [text for text in said if text]
    return ["\n".join(texts[: end + 1]) for end in range(len(texts))]


def prompts_of_requests(requests: Sequence[Sequence[str]]) -> list[str]:
    """What the user had said up to each request of a conversation, the first one first.

    Most agents send the whole talk with each request. Some send only the newest message, and
    then it is read together with the ones before it.
    """
    found: list[str] = []
    before: list[str] = []
    for said in requests:
        before = [*before, *said] if before and len(said) == 1 else list(said)
        found.append("\n".join(before))
    return found


def texts_to_compare(prompts: Sequence[str]) -> list[str]:
    """What of a conversation is compared: everything that its user had said up to each request.

    So a copy is found when only its beginning is the same, and an ordinary question in the
    middle of two different talks, such as "Can you make it shorter?", does not tie them. A
    beginning that is too short counts only when it is the whole conversation.
    """
    long = [text for text in dict.fromkeys(prompts) if is_long_enough(text)]
    if long or not prompts:
        return long if len(long) <= MOST_PROMPTS else [*long[:MOST_PROMPTS], long[-1]]
    whole = max(prompts, key=len)
    return [whole] if normalise(whole) else []


__all__ = [
    "BANDS",
    "Mark",
    "are_copies",
    "copies_among",
    "is_long_enough",
    "key_of",
    "mark",
    "normalise",
    "prompts_of",
    "prompts_of_requests",
    "texts_to_compare",
]
