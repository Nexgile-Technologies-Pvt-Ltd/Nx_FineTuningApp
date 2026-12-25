"""Compare the two answers of a preference row with simple rules (DAT-2).

The rules find answers that have the same words in another layout, and answers that only repeat
themselves. They cannot tell what a sentence means, so a judge has to look at all others.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from nx_engine.contracts.datasets import Message

# Japanese and Chinese have no spaces, so each character there counts as a word.
_NO_SPACES = r"\u3040-\u30ff\u3400-\u9fff"
# Signs that change what a number says: “< 5 days” is not “> 5 days”. All other signs are layout.
_WORD = re.compile(
    rf"[{_NO_SPACES}]|[^\W_{_NO_SPACES}]+"
    r"|[%‰≤≥≠±$¢-¥\u20a0-\u20cf]"
    r"|[<>]=?(?=\s*\d)|(?<![^\s(])-(?=\d)"
)
_NUMBERED = re.compile(r"^[ \t>*_#-]*\(?(\d{1,3})[.)][ \t]+", re.MULTILINE)
_BETWEEN_SENTENCES = re.compile(r"(?<=[.!?])\s+|(?<=[\u3002\uff01\uff1f])|\n+")
# A shorter sentence can be a step that really has to be done twice.
_LONG = 4


def text_of(answer: Sequence[Message]) -> str:
    """The whole answer, with the calls of tools."""
    parts = []
    for message in answer:
        if message.content:
            parts.append(message.content)
        parts += [f"{call.name} {call.arguments}" for call in message.tool_calls]
    return "\n".join(parts)


def length_of(text: str) -> int:
    """Characters without spaces, because not every language puts spaces between words."""
    return sum(not c.isspace() for c in text)


def words(text: str) -> list[str]:
    """The words, numbers and signs that carry meaning, in order and in lower case."""
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold())


def _without_numbering(text: str) -> str:
    """Take away the numbers of a list, and nothing else that starts with a number."""
    numbers = [int(found) for found in _NUMBERED.findall(text)]
    if len(numbers) > 1 and numbers == list(range(1, len(numbers) + 1)):
        return _NUMBERED.sub("", text)
    return text


def _once(text: str) -> list[str]:
    """The words of the text, with each longer sentence only where it stands first."""
    out: list[str] = []
    seen: set[tuple[str, ...]] = set()
    for sentence in _BETWEEN_SENTENCES.split(text):
        found = tuple(words(sentence))
        if len(found) < _LONG or found not in seen:
            out += found
        seen.add(found)
    return out


def why_same(better: str, worse: str) -> str | None:
    """Why a model can learn nothing from these two answers, or None."""
    if " ".join(better.split()) == " ".join(worse.split()):
        return "Both answers are the same."
    if "```" in better or "```" in worse:
        # In code, every sign has a meaning.
        return None
    a, b = _without_numbering(better), _without_numbering(worse)
    first, second = words(a), words(b)
    if not first and not second:
        return None
    if first == second:
        return "Both answers have the same words. Only their layout differs."
    if _once(a) == _once(b):
        return "One answer only repeats sentences of the other. They differ in length alone."
    return None


def only_adds(better: str, worse: str) -> bool:
    """Whether one answer holds all words of the other in the same order.

    What it adds can be empty words, or the one step that matters.
    """
    short, long = sorted((words(better), words(worse)), key=len)
    rest = iter(long)
    return all(word in rest for word in short)
