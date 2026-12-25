"""What changed between two versions of a document, sentence by sentence, and whether that matters to
a question and its answer (MON-7).

No model reads anything here, so the same two texts always give the same result, and a look at a
thousand cases costs nothing. It compares numbers, a “not”, a “must” that became a “may”, and the
words of the answer. It does not understand a text. So whatever it is unsure about goes to a person,
with both passages beside each other.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum
from functools import cached_property, lru_cache
from heapq import nlargest
from math import log

ALIKE = 0.35
"""Two sentences that share this part of their words are the old and the new form of one rule
(proposed)."""
_SUPPORTS = 0.6
"""A sentence stands behind an answer when it shares at least this part of what the best one shares
with the question and its answer (proposed)."""
_BEST_OF = 8
_STEM = 6
_SHORT_LINE = 45
"""A line that is shorter, with no point at its end, is a heading and not the start of a sentence."""
_CHECK, _ANSWER = 1, 2

_BREAK = re.compile(
    r"\n\s*\n"
    r"|\n(?=\s*(?:[•▪‣*–-]\s|\(?\d{1,3}(?:\.\d{1,3})*[.)]\s|\d{1,3}(?:\.\d{1,3})+\s"
    r"|\(?[a-zA-Z]\)\s|§\s*\d))"
    r"|(?<=[.!?])[\"”’)]?\s+(?=[\"“„(§•]?[A-ZÀ-ÖØ-Þ])"
)
_ONLY_A_NUMBER = re.compile(r"^\(?(?:\d{1,3}\.?)+\)?$")
_ENDING = re.compile(r"(?<=.{3})(?:ings?|ed|es|en|ern?|e|s|n)$")
_LEAD = re.compile(
    r"^(?:[•▪‣*–-]\s+|\(?\d{1,3}[.)]\s+|\d{1,3}(?:\.\d{1,3})+\.?\s+|\(?[a-z]\)\s+|§\s*\d+\s+)+"
)
_WORD = re.compile(
    r"\d{1,3}(?:[ .,'’]\d{3})+(?!\d)(?:[.,]\d+)?%?|\d+(?:[.,]\d+)*%?|[^\W\d_]+(?:['’-][^\W\d_]+)*"
)
_GOES_ON = re.compile(r"[.,']\d")
_THOUSANDS = re.compile(r"(?<=\d)[., '’](?=\d{3}(?!\d))")
_SAME_SIGN = str.maketrans(
    {"“": '"', "”": '"', "„": '"', "’": "'", "‘": "'", "–": "-", "—": "-", "‑": "-", "\xad": ""}
)

# Words with a meaning that turns a rule around, in English and German. Numbers and the words of
# the answer count in every language.
_NUMBER_WORDS = {
    **dict.fromkeys(("two", "zwei"), "2"),
    **dict.fromkeys(("three", "drei"), "3"),
    **dict.fromkeys(("four", "vier"), "4"),
    **dict.fromkeys(("five", "fünf"), "5"),
    **dict.fromkeys(("six", "sechs"), "6"),
    **dict.fromkeys(("seven", "sieben"), "7"),
    **dict.fromkeys(("eight", "acht"), "8"),
    **dict.fromkeys(("nine", "neun"), "9"),
    **dict.fromkeys(("ten", "zehn"), "10"),
    **dict.fromkeys(("twelve", "zwölf"), "12"),
    **dict.fromkeys(("fourteen", "vierzehn"), "14"),
    **dict.fromkeys(("fifteen", "fünfzehn"), "15"),
    **dict.fromkeys(("twenty", "zwanzig"), "20"),
    **dict.fromkeys(("thirty", "dreißig"), "30"),
    **dict.fromkeys(("forty", "vierzig"), "40"),
    **dict.fromkeys(("fifty", "fünfzig"), "50"),
    **dict.fromkeys(("sixty", "sechzig"), "60"),
    **dict.fromkeys(("ninety", "neunzig"), "90"),
}
_NOT_A_NO = re.compile(
    r"\b(?:no|not)\s+(?:later|earlier|sooner|more|less|fewer|only)\b"
    r"|\bnicht\s+(?:später|früher|nur|mehr\s+als|weniger)\b"
)
_NO = re.compile(
    r"\b(?:no|not|never|none|nobody|cannot|without|except|unless|nicht|kein\w*|nie|niemals|ohne|"
    r"außer)\b|n't\b"
)
_MUST = re.compile(
    r"\b(?:must|shall|required|requires|mandatory|ha(?:s|ve) to|need(?:s|ed)? to|muss|müssen|"
    r"pflicht|verpflichtet)\b"
)
_MAY = re.compile(r"\b(?:may|can|optional|allowed|permitted|voluntary|darf|dürfen|kann|können)\b")
_LEAST = re.compile(r"\b(?:at least|minimum|not less than|mindestens|wenigstens)\b")
_MOST = re.compile(
    r"\b(?:at most|maximum|up to|no(?:t)? more than|höchstens|maximal|bis zu|nicht mehr als)\b"
)
_UNITS = (
    r"days?|weeks?|months?|years?|hours?|minutes?|percent|tage?n?|arbeitstagen?|werktagen?|wochen?|"
    r"monate?n?|jahre?n?|stunden?|minuten|prozent"
)
_AMOUNT = re.compile(rf"\s+((?:[^\W\d_]+\s+)??(?:{_UNITS}))\b")
_COMMON = frozenset(
    re.findall(
        r"\w+",
        """a an all and any are as at be been but by can for had has he her his if in is it its may
        no not of off on or our out own per she so than the to up us was we who you
        about above after also before below between both could does done each every from have here
        into later more most must only other over shall should some such that their them then there
        these they this those under until upon what when where which while will with within would
        your
        ab am auf aus bis da das er es hat ihr im ist man nur ob sie um uns war wer wie wir wo zu
        aber alle allen aller alles auch bei beim dann dass dein deine dem den der des die dies
        diese diesem diesen dieser dieses durch eine einem einen einer eines für gegen ihre ihrem
        ihren ihrer kann können mit müssen nach oder ohne sein seine sich sind über und unter vom
        von vor wenn werden wird wurde zum zur zwischen""",
    )
)


class Effect(StrEnum):
    """What a change means for one case."""

    NONE = "none"
    """The case still fits. A change beside the sentences behind the answer counts as none."""
    WORDING = "wording"
    """Only the words behind the answer changed, as far as this can be seen."""
    CHECK = "check"
    """Something changed in a sentence that stands behind the answer."""
    ANSWER = "answer"
    """The question or the answer names something that the new text says in another way."""
    GONE = "gone"
    """No sentence that stands behind the answer is there any more."""


@dataclass(frozen=True, slots=True)
class Change:
    """One sentence, or a few that belong together."""

    old: tuple[str, ...]
    new: tuple[str, ...]
    """Empty when nothing in the new text is like it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Judged:
    effect: Effect
    why: tuple[str, ...] = ()
    """For a person, the most important one first."""
    changes: tuple[Change, ...] = ()
    """Only those that matter to this case."""
    swaps: Mapping[str, str] = field(default_factory=dict)
    """Numbers of the old text, each with the one that took its place."""


def flat(text: str) -> str:
    """The same for two texts that a reader would call the same."""
    text = unicodedata.normalize("NFKC", text).translate(_SAME_SIGN).casefold()
    return " ".join(text.split())


def sentences(text: str) -> list[str]:
    """Sentences, headings, points of a list and rows of a table, each on one line."""
    found: list[str] = []
    lead = ""
    for part in _BREAK.split(text):
        for piece in _lines_of(part):
            line = " ".join(f"{lead} {piece}".split())
            lead = line if _ONLY_A_NUMBER.match(line) else ""  # “2.” belongs to what follows it
            if not lead and any(sign.isalnum() for sign in line):
                found.append(line)
    return [*found, lead] if lead else found


def _lines_of(part: str) -> list[str]:
    lines = [it.strip() for it in part.strip().split("\n")]
    if len(lines) == 1:
        return lines
    if "|" in part or "\t" in part:
        return lines
    first, *rest = lines
    is_heading = len(first) < _SHORT_LINE and first[-1:].isalnum() and rest[0][:1].isupper()
    return [first, *_lines_of("\n".join(rest))] if is_heading else [" ".join(lines)]


class Wording:
    """One text with what is needed to compare it. Made once for each version of a document."""

    def __init__(self, text: str) -> None:
        self.flat = flat(text)
        self.sentences = tuple(sentences(text))

    def says(self, sentence: str) -> bool:
        """Also when it stands elsewhere now, or has another number in a list."""
        key = _key(sentence)
        start = self.flat.find(key)
        while start >= 0:
            before, after = self.flat[:start][-1:], self.flat[start + len(key) :][:2]
            # “Limit: 5” does not stand in “Limit: 5,000”.
            if not before.isalnum() and not after[:1].isalnum() and not _GOES_ON.match(after):
                return True
            start = self.flat.find(key, start + 1)
        return False

    @cached_property
    def weights(self) -> Mapping[str, float]:
        """A word that stands in every sentence says little about one of them."""
        count = Counter(stem for it in self.sentences for stem in _stems(it))
        total = max(len(self.sentences), 1)
        return {stem: log(1 + total / found) for stem, found in count.items()}


class Difference:
    """What became of the sentences of a document."""

    def __init__(self, old: Wording, new: Wording) -> None:
        self.old, self.new = old, new
        lost = [it for it in dict.fromkeys(old.sentences) if not new.says(it)]
        fresh = [it for it in dict.fromkeys(new.sentences) if not old.says(it)]
        self._became, taken = _pair(lost, fresh, {**old.weights, **new.weights})
        self.added = tuple(it for it in fresh if it not in taken)
        """New rules: nothing in the old text is like them."""

    def before(self, sentence: str) -> tuple[str, ...]:
        """The old form of a sentence of the new text."""
        return tuple(old for old, new in self._became.items() if sentence in new)

    def of(self, passage: str) -> list[Change]:
        """The sentences of a passage that the new text does not have any more."""
        found = []
        for it in sentences(passage):
            if self.new.says(it):
                continue
            if it in self._became:
                found.append(Change((it,), self._became[it]))
            elif self.old.says(it):
                # The passage was cut in the middle of a sentence.
                whole = next((s for s in self._became if _key(it) in flat(s)), None)
                found.append(Change((it,), self._became[whole] if whole else ()))
            elif (whole := closest(it, self.old.sentences)) in self._became:
                # Personal data was taken out of the passage. What is like no sentence of the old
                # text was typed by a person, so nothing says that it changed.
                found.append(Change((it,), self._became[whole]))
        return found


def judge(question: str, answer: str, passage: str, changes: Sequence[Change]) -> Judged:
    """What the changes in the passage behind a case mean for its question and its answer."""
    if not changes:
        return Judged(effect=Effect.NONE)
    lines = sentences(passage)
    behind = _behind(lines, f"{question} {answer}")
    lost = {it for change in changes for it in change.old}
    vanished = {it for change in changes if not change.new for it in change.old}
    in_case, in_answer = _numbers(f"{question} {answer}"), _numbers(answer)
    stays = {number for it in lines if it in behind and it not in lost for number in _numbers(it)}
    reasons: list[tuple[int, str]] = []
    swaps: dict[str, str] = {}
    counting: list[Change] = []
    for change in changes:
        before, after = " ".join(change.old), " ".join(change.new)
        supports = any(it in behind for it in change.old)
        if not change.new:
            if supports:
                counting.append(change)
                said = f"This is not in the document any more: “{_short(before)}”"
                reasons.append((_CHECK, said))
            continue
        less = _numbers(before) - _numbers(after)
        more = _numbers(after) - _numbers(passage)  # two sentences that became one bring none
        named = (less & in_case) - stays
        if not supports and not named:
            continue
        counting.append(change)
        swaps |= _swapped(before, after)
        if named:
            place = "answer" if named & in_answer else "question"
            now = f"The new text says {_listed(more, after)}." if more else "The new text does not."
            reasons.append((_ANSWER, f"The {place} says {_listed(named, before)}. {now}"))
        elif supports and (less or more):
            said = f"{_listed(less, before)} before, {_listed(more, after)} now"
            reasons.append((_CHECK, f"A number behind the answer changed: {said}."))
        if supports:
            reasons += [(_ANSWER, it) for it in _turned(before, after)]
            reasons += [
                (_ANSWER if number in in_case else _CHECK, f"“{one}” is now “{other}”.")
                for number, one, other in _other_units(before, after)
            ]
            if words := _missing_words(question, answer, before, after):
                verb = "stands" if len(words) == 1 else "stand"
                said = _and([f"“{it}”" for it in words])
                reasons.append((_CHECK, f"{said} {verb} in the answer, and not in the new text."))
    if not counting:
        return Judged(effect=Effect.NONE)
    reasons.sort(key=lambda it: -it[0])
    effect = (Effect.WORDING, Effect.CHECK, Effect.ANSWER)[reasons[0][0] if reasons else 0]
    return Judged(
        effect=Effect.GONE if behind <= vanished else effect,
        why=tuple(dict.fromkeys(it for _, it in reasons)),
        changes=tuple(counting),
        swaps=swaps,
    )


def is_more_than_wording(changes: Iterable[Change]) -> bool:
    """For a case whose question nobody may read."""
    for it in changes:
        before, after = " ".join(it.old), " ".join(it.new)
        if not after or _numbers(before) != _numbers(after):
            return True
        if _turned(before, after) or _other_units(before, after):
            return True
    return False


def closest(sentence: str, others: Sequence[str]) -> str | None:
    """The one that says the same, for example with the names taken out."""
    best = max(others, key=lambda it: _alike(sentence, it, {}), default=None)
    return best if best is not None and _alike(sentence, best, {}) >= ALIKE else None


def has_facts(lines: Iterable[str]) -> bool:
    return any(_numbers(it) or _NO.search(flat(it)) or _MUST.search(flat(it)) for it in lines)


def put_in(text: str, swaps: Mapping[str, str]) -> str:
    """The text with the new numbers, each in the way in which the new document writes it."""

    def other(found: re.Match[str]) -> str:
        old = found.group()
        new = swaps.get(_number(old) or "")
        if new is None:
            return old
        return f"{new}%" if old.endswith("%") and not new.endswith("%") else new

    return _WORD.sub(other, text)


def numbers_not_in(text: str, source: str) -> list[str]:
    """Numbers of a text that its source does not have. A model may have made them up."""
    return sorted(_numbers(text) - _numbers(source))


# Small pieces


def _key(sentence: str) -> str:
    return _LEAD.sub("", flat(sentence)).rstrip(".;:, ")


def _words(text: str) -> list[str]:
    return [it.strip() for it in _WORD.findall(flat(text))]


@lru_cache(maxsize=50_000)
def _stems(text: str) -> frozenset[str]:
    """The words that say something. A number is one of them, but not which number it is."""
    return frozenset(
        "#" if _number(it) is not None else _stem(it) for it in _words(text) if it not in _COMMON
    )


def _stem(word: str) -> str:
    return _ENDING.sub("", word)[:_STEM]


@lru_cache(maxsize=50_000)
def _numbers(text: str) -> frozenset[str]:
    return frozenset(it for word in _words(text) if (it := _number(word)) is not None)


def _number(word: str) -> str | None:
    """“5,000”, “5.000” and “5 000” are the same number."""
    word = word.strip().casefold()
    if not word[:1].isdigit():
        return _NUMBER_WORDS.get(word)
    whole = _THOUSANDS.sub("", word).rstrip("%")
    return whole.replace(",", ".")


def _pair(
    lost: Sequence[str], fresh: Sequence[str], weights: Mapping[str, float]
) -> tuple[dict[str, tuple[str, ...]], set[str]]:
    """The new form of each old sentence. One can become two, and two can become one."""
    links: dict[str, set[int]] = {it: set() for it in lost}
    for ones, others, is_old in ((lost, fresh, True), (fresh, lost, False)):
        having: dict[str, list[int]] = defaultdict(list)
        for place, it in enumerate(others):
            for stem in _stems(it):
                having[stem].append(place)
        for number, it in enumerate(ones):
            shared: defaultdict[int, float] = defaultdict(float)
            for stem in _stems(it):
                for place in having.get(stem, ()):
                    shared[place] += weights.get(stem, 1.0)
            near = nlargest(_BEST_OF, shared, key=shared.__getitem__)
            best = max(near, key=lambda place: _alike(it, others[place], weights), default=None)
            if best is None or _alike(it, others[best], weights) < ALIKE:
                continue
            if is_old:
                links[it].add(best)
            else:
                links[others[best]].add(number)
    became = {it: tuple(fresh[place] for place in sorted(places)) for it, places in links.items()}
    return became, {it for new in became.values() for it in new}


def _alike(one: str, other: str, weights: Mapping[str, float]) -> float:
    """1 for the same words. A part of a longer sentence counts almost as much."""
    a, b = _stems(one), _stems(other)
    both, first, second = (sum(weights.get(it, 1.0) for it in some) for some in (a & b, a, b))
    if not both:
        return 0.0
    whole = 2 * both / (first + second)
    inside = both / min(first, second) if min(len(a), len(b)) >= 4 else 0.0
    return max(whole, 0.7 * inside)


def _behind(lines: Sequence[str], case: str) -> frozenset[str]:
    """The sentences of a passage that a case rests on. All of them when nothing tells them apart,
    for example because the question is in another language."""
    whole = Wording("\n\n".join(lines))
    wanted = _stems(case) | _numbers(case)
    share = {
        it: sum(whole.weights.get(stem, 1.0) for stem in _stems(it) & wanted if stem != "#")
        + 2 * len(_numbers(it) & _numbers(case))
        for it in lines
    }
    best = max(share.values(), default=0.0)
    if best <= 0:
        return frozenset(lines)
    return frozenset(it for it, value in share.items() if value >= _SUPPORTS * best)


def _swapped(before: str, after: str) -> dict[str, str]:
    """Only where one number stands exactly in the place of one other."""
    old, new = _words(before), _words(after)
    found: dict[str, str] = {}
    for tag, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "replace":
            continue
        ones = [it for word in old[a:b] if (it := _number(word)) is not None]
        others = [word for word in new[c:d] if _number(word) is not None]
        if len(ones) != 1 or len(others) != 1 or ones[0] == _number(others[0]):
            continue
        if found.setdefault(ones[0], others[0]) != others[0]:
            return {}
    return found


def _turned(before: str, after: str) -> list[str]:
    old, new = flat(before), flat(after)
    found = []
    if (
        len(_NO.findall(_NOT_A_NO.sub(" ", old))) % 2
        != len(_NO.findall(_NOT_A_NO.sub(" ", new))) % 2
    ):
        found.append("A word such as “not” or “except” came in or went away.")
    if _changed_side(old, new, _MUST, _MAY):
        found.append("What people must do is now what they may do, or the other way round.")
    if _changed_side(old, new, _LEAST, _MOST):
        found.append("A smallest value is now a largest one, or the other way round.")
    return found


def _other_units(before: str, after: str) -> list[tuple[str, str, str]]:
    """The same number of something else, such as 30 days that are now 30 working days."""
    old, new = _amounts(before), _amounts(after)
    return [
        (number, f"{number} {old[number]}", f"{number} {new[number]}")
        for number in old
        if number in new and old[number].rstrip("s") != new[number].rstrip("s")
    ]


def _amounts(text: str) -> dict[str, str]:
    said = flat(text)
    found = {}
    for word in _WORD.finditer(said):
        number = _number(word.group())
        unit = _AMOUNT.match(said, word.end())
        if number is not None and unit is not None:
            found[number] = unit.group(1)
    return found


def _changed_side(old: str, new: str, one: re.Pattern[str], other: re.Pattern[str]) -> bool:
    before = bool(one.search(old)), bool(other.search(old))
    after = bool(one.search(new)), bool(other.search(new))
    return {before, after} == {(True, False), (False, True)}


def _missing_words(question: str, answer: str, before: str, after: str) -> list[str]:
    """What the answer tells, beyond the question, and the new sentence does not say any more."""
    known, now, then = _stems(question), _stems(after), _stems(before)
    found = [
        it
        for it in _words(answer)
        if len(it) > 3
        and it not in _COMMON
        and _number(it) is None
        and _stem(it) in then
        and _stem(it) not in now | known
    ]
    return list(dict.fromkeys(found))[:3]


def _listed(numbers: Collection[str], text: str) -> str:
    """As the text writes them."""
    written = {_number(it): it for it in reversed(_words(text))}
    return _and([written[it] for it in sorted(numbers)]) or "none"


def _and(items: Iterable[str]) -> str:
    *first, last = [*items] or [""]
    return f"{', '.join(first)} and {last}" if first else last


def _short(text: str, limit: int = 160) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"
