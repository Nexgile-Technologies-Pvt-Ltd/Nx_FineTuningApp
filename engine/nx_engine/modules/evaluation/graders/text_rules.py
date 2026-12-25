"""Rules that can be checked by looking at an answer, such as "no commas" (EVL-12).

They follow what IFEval describes, see docs/decisions/E16.10.md. Each rule can say in words
what it asks for and what it found, because a person has to be able to follow the result.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from nx_engine.modules.evaluation.cases import How, TextRule

type _Count = Callable[[str, Sequence[str]], int]
type _Holds = Callable[[str, Sequence[str]], bool]


@dataclass(frozen=True, slots=True)
class _Counting:
    """A rule about how often something is in the answer."""

    count: _Count
    one: str
    many: str


@dataclass(frozen=True, slots=True)
class _Having:
    """A rule that holds or does not. `asks` follows "The answer"."""

    holds: _Holds
    asks: str


def describe(rule: TextRule) -> str:
    """For example "The answer has at least 3 bullet points."."""
    found = _RULES[rule.kind]
    if isinstance(found, _Having):
        return f"The answer {found.asks.format(words=_quoted(rule.words))}."
    noun = (found.one if rule.amount == 1 else found.many).format(words=_quoted(rule.words))
    return f"The answer has {_HOW[rule.how or How.AT_LEAST]} {rule.amount} {noun}."


def broken(rule: TextRule, answer: str) -> str | None:
    """What is wrong with the answer, or None when it follows the rule."""
    found = _RULES[rule.kind]
    if isinstance(found, _Having):
        if found.holds(answer, rule.words):
            return None
        return f"This does not hold: {describe(rule)}"
    count, amount = found.count(answer, rule.words), rule.amount or 0
    holds = {
        How.AT_LEAST: count >= amount,
        How.LESS_THAN: count < amount,
        How.EXACTLY: count == amount,
    }[rule.how or How.AT_LEAST]
    return None if holds else f"{describe(rule)[:-1]}, but it has {count}."


def problem(rule: TextRule) -> str | None:
    """Why this rule could never be checked. It follows the words "Case 3"."""
    found = _RULES.get(rule.kind)
    if found is None:
        return (
            f"has the rule “{rule.kind}”, which does not exist. Use one of these: "
            f"{', '.join(_RULES)}."
        )
    if isinstance(found, _Counting) and (rule.amount is None or rule.amount < 0):
        return f"has the rule “{rule.kind}” without an amount."
    if rule.kind in _NEED_WORDS and not any(word.strip() for word in rule.words):
        return f"has the rule “{rule.kind}” without a word to look for."
    return None


_HOW = {How.AT_LEAST: "at least", How.LESS_THAN: "fewer than", How.EXACTLY: "exactly"}


def _quoted(words: Sequence[str]) -> str:
    return ", ".join(f"“{word}”" for word in words)


def _whole(word: str) -> str:
    return rf"(?<!\w){re.escape(word.strip())}(?!\w)"


def _has(text: str, word: str) -> bool:
    return re.search(_whole(word), text, re.IGNORECASE) is not None


def _words(text: str, _: Sequence[str]) -> int:
    return len(re.findall(r"\w+(?:['’-]\w+)*", text))


_SHORT = re.compile(r"\b(?:mr|mrs|ms|dr|prof|st|vs|etc|no|e\.g|i\.e)\.\s", re.IGNORECASE)
_END = re.compile(r"[.!?…]+[\"'”’)\]*_]*(?=\s|$)")


def _sentences(text: str, _: Sequence[str]) -> int:
    """Whatever stands between two ends of a sentence and holds a word."""
    text = _SHORT.sub(lambda found: found[0].replace(".", ""), text)
    return sum(re.search(r"\w", part) is not None for part in _END.split(text))


def _occurrences(text: str, words: Sequence[str]) -> int:
    return len(re.findall(_whole(words[0]), text, re.IGNORECASE))


def _letters(text: str, words: Sequence[str]) -> int:
    return text.lower().count(words[0].lower())


def _capital_words(text: str, _: Sequence[str]) -> int:
    return sum(word.isupper() for word in re.findall(r"\w+(?:['’-]\w+)*", text))


def _highlights(text: str, _: Sequence[str]) -> int:
    """Both *one* and **two** stars, and never the star of a bullet point."""
    found = re.findall(r"(\*{1,3})(?![\s*])([^*\n]+?)(?<!\s)\1(?!\*)", text)
    return len(found)


def _bullets(text: str, _: Sequence[str]) -> int:
    return len(re.findall(r"^[ \t]*(?:[*•+-])[ \t]+\S", text, re.MULTILINE))


def _placeholders(text: str, _: Sequence[str]) -> int:
    return len(re.findall(r"\[[^\[\]\n]+\]", text))


def _paragraphs(text: str, _: Sequence[str]) -> int:
    """They are parted by a line with three stars, as the questions ask for."""
    return sum(bool(part.strip()) for part in re.split(r"\*{3}", text))


def _sections(text: str, words: Sequence[str]) -> int:
    return len(re.findall(rf"(?<!\w){re.escape(words[0].strip())}\s?(?:\d+|[IVX]+)\b", text))


def _is_json(text: str, _: Sequence[str]) -> bool:
    inside = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n?\s*```\s*", text, re.DOTALL | re.IGNORECASE)
    try:
        json.loads(inside[1] if inside else text)
    except ValueError:
        return False
    return True


def _in_quotes(text: str, _: Sequence[str]) -> bool:
    text = text.strip()
    return len(text) > 1 and text[0] in '"“„«' and text[-1] in '"”“»'


def _ends_with(text: str, words: Sequence[str]) -> bool:
    end = " ".join(words[0].split()).casefold()
    return " ".join(text.split()).strip('"“”*_ ').casefold().endswith(end)


def _postscript(text: str, words: Sequence[str]) -> bool:
    mark = r"\.?\s?".join(re.escape(letter) for letter in re.findall(r"\w", words[0]))
    return re.search(rf"^\W*{mark}\b", text, re.MULTILINE | re.IGNORECASE) is not None


_RULES: Mapping[str, _Counting | _Having] = {
    "words": _Counting(_words, "word", "words"),
    "sentences": _Counting(_sentences, "sentence", "sentences"),
    "paragraphs": _Counting(_paragraphs, "paragraph, parted by ***", "paragraphs, parted by ***"),
    "sections": _Counting(
        _sections, "section marked with {words}", "sections, each marked with {words}"
    ),
    "bullets": _Counting(_bullets, "bullet point", "bullet points"),
    "highlights": _Counting(_highlights, "part between stars", "parts between stars"),
    "placeholders": _Counting(
        _placeholders, "placeholder in square brackets", "placeholders in square brackets"
    ),
    "capital_words": _Counting(_capital_words, "word in capitals", "words in capitals"),
    "word_count": _Counting(_occurrences, "time the word {words}", "times the word {words}"),
    "letter_count": _Counting(_letters, "time the sign {words}", "times the sign {words}"),
    "with": _Having(lambda text, words: all(_has(text, w) for w in words), "contains {words}"),
    "without": _Having(
        lambda text, words: not any(_has(text, w) for w in words), "does not contain {words}"
    ),
    "one_of": _Having(
        lambda text, words: any(w.casefold() in text.casefold() for w in words),
        "contains one of these: {words}",
    ),
    "no_commas": _Having(lambda text, _: "," not in text, "has no commas"),
    "lower_case": _Having(lambda text, _: text == text.lower(), "has no capital letters"),
    "capitals": _Having(lambda text, _: text == text.upper(), "is all in capital letters"),
    "in_quotes": _Having(_in_quotes, "stands between double quotation marks"),
    "title": _Having(
        lambda text, _: re.search(r"<<[^\n]+?>>", text) is not None,
        "has a title in double angle brackets, such as <<title>>",
    ),
    "ends_with": _Having(_ends_with, "ends with {words}"),
    "postscript": _Having(_postscript, "has a postscript that starts with {words}"),
    "json": _Having(_is_json, "is valid JSON and nothing else"),
}
_NEED_WORDS = {
    "sections",
    "word_count",
    "letter_count",
    "with",
    "without",
    "one_of",
    "ends_with",
    "postscript",
}
KINDS: Sequence[str] = tuple(_RULES)
