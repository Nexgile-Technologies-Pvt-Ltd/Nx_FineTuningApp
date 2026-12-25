"""What is kept of a document so that it can be compared without its text.

- a digest of its text, for exact copies;
- a MinHash signature of its word groups, for near copies (Broder, "On the resemblance and
  containment of documents", 1997). The share of equal places in two signatures estimates
  the share of word groups that two texts have in common;
- digests of its numbers and of its negations. A limit of 500 and one of 5,000 look like a
  small difference to every measure of likeness, and are not one.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import numpy.typing as npt

from nx_engine.contracts.sources import Passage

from ..chunking.tokens import DENSE
from ..privacy.redact import RedactedText
from ..privacy.wordlists import words

type Hashes = npt.NDArray[np.uint32]

#: Words in one group. Lee et al., "Deduplicating Training Data Makes Language Models Better"
#: (2022), use five words and count texts from 0.8 on as near copies.
GROUP = 5
#: Places in a signature. The estimate is off by about 0.03 near 85% likeness.
PLACES = 128

_WORD = re.compile(rf"[{DENSE}]|[^\W_{DENSE}]+")
_NUMBER = re.compile(r"\d{1,3}(?:[.,'\u2019\u00a0\u202f]\d{3})+(?!\d)|\d+(?:[.,]\d+)?")
_NOT_DIGIT = re.compile(r"\D")

NUMBER_WORDS = words(
    """
    two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty
    sixty seventy eighty ninety hundred thousand million billion half double
    zwei drei vier fünf sechs sieben acht neun zehn elf zwölf fünfzehn zwanzig dreißig vierzig
    fünfzig sechzig siebzig achtzig neunzig hundert tausend million millionen hälfte doppelt
    deux trois quatre cinq sept huit neuf dix onze douze quinze vingt trente quarante cinquante
    soixante cent mille moitié
    dos tres cuatro cinco seis siete ocho nueve diez once doce quince veinte treinta cuarenta
    cincuenta sesenta setenta ochenta noventa cien ciento mil mitad
    """
)
NEGATIONS = words(
    """
    not no never without cannot none neither nor nicht kein keine keinen keiner keinem keines nie
    niemals ohne weder pas jamais sans aucun aucune ni nunca sin ningún ninguna ninguno jamás tampoco
    """
)

_random = np.random.Generator(np.random.PCG64(20260114))
_FACTORS = _random.integers(0, 2**63, PLACES, dtype=np.uint64) * np.uint64(2) + np.uint64(1)
_SHIFTS = _random.integers(0, 2**63, PLACES, dtype=np.uint64)
_POWERS = np.array([pow(0x9E3779B97F4A7C15, n, 2**64) for n in range(GROUP)], dtype=np.uint64)


@dataclass(frozen=True, slots=True)
class Fingerprint:
    text_digest: str
    word_count: int
    #: One row of `PLACES` numbers.
    signature: Hashes
    numbers_digest: str
    negations_digest: str


def paragraphs_of(redacted: RedactedText, passages: Sequence[Passage]) -> list[str]:
    """The redacted paragraphs, without page headers and footers, in one way of writing."""
    found = [
        plain(redacted.text[redacted.from_source(p.start) : redacted.from_source(p.end)])
        for p in passages
        if not p.repeated
    ]
    if not passages:
        found = [plain(redacted.text)]
    return [text for text in found if text]


def plain(text: str) -> str:
    """The same characters and single spaces. A file and its export then have equal texts."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def paragraph_digest(paragraph: str) -> str:
    return hashlib.sha256(paragraph.casefold().encode()).hexdigest()[:24]


def fingerprint(paragraphs: Iterable[str]) -> tuple[Fingerprint, Hashes]:
    """The fingerprint of a text, and its word groups for an exact comparison."""
    text = "\n".join(paragraphs)
    found = _WORD.findall(text.casefold())
    groups = _groups(found)
    return (
        Fingerprint(
            text_digest=hashlib.sha256(text.encode()).hexdigest(),
            word_count=len(found),
            signature=_signature(groups),
            numbers_digest=_digest(numbers_in(text, found)),
            negations_digest=_digest(_negations_in(text, found)),
        ),
        groups.astype(np.uint32),
    )


def numbers_in(text: str, found: Iterable[str]) -> Counter[str]:
    """Numbers in digits and in words. `5,000` and `5.000` are the same number."""
    numbers = Counter(normal_number(match) for match in _NUMBER.findall(text))
    numbers.update(word for word in found if word in NUMBER_WORDS)
    return numbers


def normal_number(text: str) -> str:
    if re.fullmatch(r"\d{1,3}(?:\D\d{3})+", text):
        return _NOT_DIGIT.sub("", text)
    return text.replace(",", ".")


def _negations_in(text: str, found: Iterable[str]) -> Counter[str]:
    negations = Counter(word for word in found if word in NEGATIONS)
    negations["n't"] = len(re.findall(r"n['\u2019]t\b", text.casefold()))
    return +negations


def _digest(counts: Counter[str]) -> str:
    content = "\n".join(f"{word}\t{count}" for word, count in sorted(counts.items()))
    return hashlib.sha256(content.encode()).hexdigest()[:16]


@lru_cache(maxsize=500_000)
def _hash(word: str) -> int:
    # Python's own hash changes with each start.
    return int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "little")


def _groups(found: Sequence[str]) -> npt.NDArray[np.uint64]:
    """A number for each group of words that stands in the text, each once."""
    if not found:
        return np.empty(0, dtype=np.uint64)
    hashes = np.fromiter(map(_hash, found), dtype=np.uint64, count=len(found))
    size = min(GROUP, len(found))
    mixed = np.zeros(len(found) - size + 1, dtype=np.uint64)
    for place in range(size):
        mixed += hashes[place : len(found) - size + 1 + place] * _POWERS[place]
    mixed ^= mixed >> np.uint64(31)
    mixed *= np.uint64(0xBF58476D1CE4E5B9)
    mixed ^= mixed >> np.uint64(32)
    return np.unique(mixed)


def _signature(groups: npt.NDArray[np.uint64]) -> Hashes:
    smallest = np.full(PLACES, np.iinfo(np.uint32).max, dtype=np.uint32)
    for first in range(0, len(groups), 2048):
        values = groups[first : first + 2048, None] * _FACTORS + _SHIFTS
        smallest = np.minimum(smallest, (values >> np.uint64(32)).min(axis=0).astype(np.uint32))
    return smallest


def likeness(one: Hashes, two: Hashes) -> float:
    """The share of word groups that two texts have in common, exactly."""
    if len(one) == 0 or len(two) == 0:
        return 0.0
    common = len(np.intersect1d(one, two))
    return common / (len(np.unique(one)) + len(np.unique(two)) - common)


def estimated_likeness(one: Hashes, two: Hashes) -> float:
    """The same from two signatures, off by about 0.03."""
    return float(np.count_nonzero(one == two)) / PLACES
