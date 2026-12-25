"""Whether a question looks like the training data of a model (RTR-17).

A tuned model knows one kind of text. The engine learns once which words its training data
used, and how many unknown words an ordinary question has. The gateway then only counts.

No word is stored. The profile is a Bloom filter: a word sets a few bits, and unknown words
find most of them unset. It can call an unknown word known (1 in 100), never the other way
round. Who has the profile can still try out whether one certain word was in the data.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from itertools import chain
from typing import Any

from nx_gateway.settings import Familiar

#: Shorter questions, such as "Yes, please", say nothing (proposed).
LEAST_WORDS = 5
#: Only the start of a very long question is looked at. It takes about 3 ms.
MOST_WORDS_READ = 2_000
_MOST_SIGNS_READ = 100_000
#: Fewer questions than this are no profile (proposed).
LEAST_QUESTIONS = 50
#: A profile with more words than this would make the settings too large (proposed).
MOST_WORDS_KNOWN = 200_000
#: One question in 100 of the training data itself would count as unfamiliar (proposed), and a
#: limit is never below 10%, because each new name or product is an unknown word.
ORDINARY_PERCENT = 99
LEAST_LIMIT = 0.1
#: A question may be this much longer than the longest one in the training data (proposed).
LONGER = 1.5

_BITS_FOR_EACH_WORD = 10
_PROBES = 7

_WORD = re.compile(r"[^\W_]+")
_DIGITS = re.compile(r"\d+")
#: Scripts that put no space between words: Thai, Lao, Khmer, Japanese and Chinese.
_NO_SPACES = re.compile(r"[\u0e00-\u0eff\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]")


def words_of(text: str) -> list[str]:
    """All numbers are the same word, and a script without spaces gives single characters."""
    text = _DIGITS.sub("0", text[:_MOST_SIGNS_READ].casefold())
    words: list[str] = _WORD.findall(text)
    if _NO_SPACES.search(text):
        words = list(chain.from_iterable(w if _NO_SPACES.search(w) else (w,) for w in words))
    return words[:MOST_WORDS_READ]


def last_question(messages: object) -> str:
    """The text of the last message that comes from the user."""
    for message in reversed(messages) if isinstance(messages, list) else ():
        if isinstance(message, dict) and message.get("role") == "user":
            return _text_of(message)
    return ""


def _text_of(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    parts = content if isinstance(content, list) else (content,)
    texts = (part.get("text") if isinstance(part, dict) else part for part in parts)
    return "\n".join(text for text in texts if isinstance(text, str))


def word_hash(word: str) -> int:
    digest = hashlib.blake2b(word.encode("utf-8", "surrogatepass"), digest_size=8).digest()
    return int.from_bytes(digest)


def hashes_of(words: Iterable[str]) -> dict[str, int]:
    return {word: word_hash(word) for word in set(words)}


def _places(word: int, bits: int) -> Iterable[int]:
    """Double hashing: two halves of one digest give every place."""
    first, second = word >> 32, (word & 0xFFFF_FFFF) | 1
    return ((first + n * second) % bits for n in range(_PROBES))


@lru_cache(maxsize=64)
def _bits_of(words: str) -> bytes:
    return base64.b64decode(words)


def unknown_share(
    profile: Familiar, words: Sequence[str], hashes: Mapping[str, int] | None = None
) -> float:
    bits = _bits_of(profile.words)
    size = len(bits) * 8
    unknown = set()
    for word, value in (hashes_of(words) if hashes is None else hashes).items():
        # The same places as in ``_places``, written out because this runs for each request.
        at, step = value >> 32, (value & 0xFFFF_FFFF) | 1
        for _ in range(_PROBES):
            place = at % size
            if not bits[place >> 3] >> (place & 7) & 1:
                unknown.add(word)
                break
            at += step
    return sum(word in unknown for word in words) / len(words)


def learn(questions: Iterable[str]) -> Familiar | None:
    """The profile of the training data. None when there are too few questions, or too many
    different words. Every fifth question only tells how many new words are ordinary."""
    known: set[int] = set()
    others: list[tuple[int, ...]] = []
    longest = 0
    for number, question in enumerate(q for q in map(words_of, questions) if len(q) >= LEAST_WORDS):
        hashes = tuple(map(word_hash, question))
        longest = max(longest, len(hashes))
        if number % 5 == 4:
            others.append(hashes)
        else:
            known.update(hashes)
            if len(known) > MOST_WORDS_KNOWN:
                return None
    if len(others) * 5 < LEAST_QUESTIONS:
        return None
    shares = sorted(sum(word not in known for word in words) / len(words) for words in others)
    ordinary = shares[max(0, math.ceil(len(shares) * ORDINARY_PERCENT / 100) - 1)]
    known.update(word for words in others for word in words)
    size = (len(known) * _BITS_FOR_EACH_WORD + 7) // 8
    bits = bytearray(size)
    for word in known:
        for at in _places(word, size * 8):
            bits[at >> 3] |= 1 << (at & 7)
    return Familiar(
        words=base64.b64encode(bits).decode(),
        most_unknown=round(max(ordinary, LEAST_LIMIT), 3),
        most_words=math.ceil(longest * LONGER),
    )
