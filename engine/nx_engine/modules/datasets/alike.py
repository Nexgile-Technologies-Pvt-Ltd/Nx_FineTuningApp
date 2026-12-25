"""Which rows ask the same, and how their answers stand to each other (DAT-6). No database here.

Rows that ask the same form a **group**. In a group, rows with the same answer form one
**answer**. Answers that contradict each other, or that nobody has compared, make a conflict. Rows
with the same answer are copies.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from nx_engine.modules.datasets import answers, similar
from nx_engine.modules.datasets.facts import dates, numbers
from nx_engine.modules.datasets.split import Union

# From this share of common words on, two questions may ask the same (proposed). A judge decides.
MAY_ASK_THE_SAME = 0.6
# A word in more questions than this says nothing about what one of them asks.
_COMMON = 500
# So many answers of one group are compared with each other.
MOST_ANSWERS = 20

_YES = {"yes", "ja", "oui", "sí", "si", "sì", "sim", "はい"}
_NO = {"no", "nein", "nee", "non", "não", "いいえ"}


class Relation(StrEnum):
    """How two answers to the same question stand to each other."""

    SAME = "same_answer"
    CONTRADICTION = "contradiction"
    DETAIL = "adds_detail"
    """Both can be true. One says more than the other."""
    OTHER_QUESTION = "other_question"
    """The questions only look alike."""
    UNCLEAR = "unclear"


# Nothing is wrong between two such answers, and they are no copies either.
FINE = frozenset({Relation.DETAIL, Relation.OTHER_QUESTION})


def content_key(question: str, answer: str) -> bytes:
    """Names a question with its answer. Layout, case and punctuation do not matter."""
    return hashlib.sha256(similar.text_key(question) + answer_key(answer)).digest()[:16]


def answer_key(answer: str) -> bytes:
    words = "\n".join(answers.words(answer))
    return hashlib.sha256(words.encode("utf-8", "surrogatepass")).digest()[:16]


def pair_key(first: bytes, second: bytes) -> bytes:
    """Names two texts together, in either order."""
    return hashlib.sha256(b"".join(sorted((first, second)))).digest()[:16]


def _values(text: str) -> dict[object, str]:
    """The numbers of an answer by value, as they are written. A date counts as a whole."""
    found: dict[object, str] = {}
    rest = list(text)
    for written, start, end, days in dates(text):
        found[days] = written
        rest[start:end] = " " * (end - start)
    for number in numbers("".join(rest)):
        found.setdefault(number.value, number.text)
    return found


def by_rules(first: str, second: str) -> tuple[Relation, str]:
    """Compare two answers to the same question without a model.

    The rules know when two answers have the same words, when each one has a number that the other
    one does not have, and when one says yes and the other one no. All else is unclear.
    """
    if same := answers.why_same(first, second):
        return Relation.SAME, same
    a, b = _values(first), _values(second)
    only_a, only_b = [a[k] for k in a if k not in b], [b[k] for k in b if k not in a]
    if only_a and only_b:
        return (
            Relation.CONTRADICTION,
            f"One answer says {only_a[0]}, the other one says {only_b[0]}.",
        )
    starts = [next(iter(similar.normalise(t).split()), "") for t in (first, second)]
    if (starts[0] in _YES and starts[1] in _NO) or (starts[0] in _NO and starts[1] in _YES):
        return Relation.CONTRADICTION, "One answer says yes, the other one says no."
    return Relation.UNCLEAR, "The answers use different words, and nobody has compared them."


@dataclass(frozen=True, slots=True, kw_only=True)
class Member:
    """One row that takes part."""

    rev: int
    content: bytes
    answer: bytes
    # What stands before the question, such as an instruction. Rows with another one ask
    # something else, for example “Summarise the text above.”
    context: bytes
    # In the version, and not left out as a copy.
    active: bool = True
    # The decision that said to keep this answer, and which of its answers it is.
    kept_by: tuple[int, int] | None = None


@dataclass(slots=True)
class Answer:
    """The rows of a group that answer the same."""

    revs: list[int] = field(default_factory=list)


@dataclass(frozen=True, slots=True, kw_only=True)
class Copies:
    revs: tuple[int, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Conflict:
    answers: tuple[tuple[int, ...], ...]
    # False when a rule or a judge could not say it, so a judge or a person has to look.
    certain: bool
    reason: str
    # Pairs of rows that a judge can compare.
    unclear: tuple[tuple[int, int], ...]


@dataclass(slots=True)
class Groups:
    copies: list[Copies] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    # False when a group had too many different answers to compare all of them.
    complete: bool = True


def find_groups(
    members: Mapping[int, Member],
    pairs: Iterable[tuple[int, int]],
    judged: Mapping[bytes, tuple[Relation, str]],
    texts: Callable[[Sequence[int]], Mapping[int, str]],
) -> Groups:
    """Group the rows of a version.

    `pairs` are rows that ask nearly the same. `judged` holds what a judge said about two texts, by
    their `pair_key`. `texts` gives the answers of rows, and is only asked for those that differ.
    """
    union = Union()
    for one, two in pairs:
        a, b = members.get(one), members.get(two)
        if a is not None and b is not None and a.context == b.context:
            union.join(one, two)
    together: dict[object, list[int]] = defaultdict(list)
    for rev in sorted(members):
        together[union.find(rev)].append(rev)
    out = Groups()
    for revs in together.values():
        if len(revs) > 1:
            _one_group([members[rev] for rev in revs], judged, texts, out)
    return out


def _one_group(
    rows: Sequence[Member],
    judged: Mapping[bytes, tuple[Relation, str]],
    texts: Callable[[Sequence[int]], Mapping[int, str]],
    out: Groups,
) -> None:
    by_answer: dict[bytes, list[Member]] = defaultdict(list)
    for row in rows:
        by_answer[row.answer].append(row)
    found = [some for some in by_answer.values() if any(r.active for r in some)]
    if len(found) > MOST_ANSWERS:
        out.complete = False
    looked_at, rest = found[:MOST_ANSWERS], found[MOST_ANSWERS:]
    said: dict[tuple[int, int], tuple[Relation, str]] = {}
    same = Union()
    if len(looked_at) > 1:
        written = texts([some[0].rev for some in looked_at])
        for i in range(len(looked_at)):
            for j in range(i + 1, len(looked_at)):
                relation, why = _relation(looked_at[i], looked_at[j], judged, written)
                said[i, j] = relation, why
                if relation is Relation.SAME:
                    same.join(i, j)
    classes: dict[object, list[int]] = defaultdict(list)
    for index in range(len(looked_at)):
        classes[same.find(index)].append(index)

    def revs(indexes: Sequence[int], *, all_rows: bool) -> tuple[int, ...]:
        return tuple(sorted(r.rev for i in indexes for r in looked_at[i] if all_rows or r.active))

    for indexes in classes.values():
        copies = revs(indexes, all_rows=True)
        if len(copies) > 1:
            out.copies.append(Copies(revs=copies))
    for some in rest:
        if len(some) > 1:
            out.copies.append(Copies(revs=tuple(r.rev for r in some)))

    # Answers that contradict each other or that nobody has compared are shown together.
    names = {index: name for name, indexes in classes.items() for index in indexes}
    tied = Union()
    trouble: list[tuple[object, tuple[int, int], Relation, str]] = []
    for (i, j), (relation, why) in said.items():
        if names[i] != names[j] and relation in (Relation.CONTRADICTION, Relation.UNCLEAR):
            tied.join(("answer", names[i]), ("answer", names[j]))
            trouble.append((names[i], (i, j), relation, why))
    conflicts: dict[object, list[tuple[tuple[int, int], Relation, str]]] = defaultdict(list)
    for name, pair, relation, why in trouble:
        conflicts[tied.find(("answer", name))].append((pair, relation, why))
    for root, edges in conflicts.items():
        members = [n for n in classes if tied.find(("answer", n)) == root]
        sure = [why for _, relation, why in edges if relation is Relation.CONTRADICTION]
        out.conflicts.append(
            Conflict(
                answers=tuple(revs(classes[n], all_rows=False) for n in members),
                certain=bool(sure),
                reason=(sure or [why for _, _, why in edges])[0],
                unclear=tuple(
                    (looked_at[i][0].rev, looked_at[j][0].rev)
                    for (i, j), _, _ in edges
                    if pair_key(looked_at[i][0].content, looked_at[j][0].content) not in judged
                ),
            )
        )


def _relation(
    first: Sequence[Member],
    second: Sequence[Member],
    judged: Mapping[bytes, tuple[Relation, str]],
    written: Mapping[int, str],
) -> tuple[Relation, str]:
    kept = [{r.kept_by for r in some if r.kept_by is not None} for some in (first, second)]
    if any(one[0] == two[0] and one[1] != two[1] for one in kept[0] for two in kept[1]):
        return Relation.DETAIL, "A person said that both can stay."
    for a in first[:MOST_ANSWERS]:
        for b in second[:MOST_ANSWERS]:
            if said := judged.get(pair_key(a.content, b.content)):
                return said
    return by_rules(written[first[0].rev], written[second[0].rev])


def close_questions(questions: Sequence[str]) -> Iterator[tuple[int, int, float]]:
    """Pairs of questions with many common words, also in another order, for a judge.

    Rare words count more. The share is what both have in common, out of all that they have. Words
    count by their start, so that “claim” and “claims” are the same. Questions with different
    numbers, such as two years, ask something different.
    """
    amounts = [similar.numbers_key(q) for q in questions]
    sets = [{w[:6] for w in similar.normalise(q).split()} for q in questions]
    known = Counter(word for words in sets for word in words)
    total = len(sets)
    weight = {word: math.log(1 + total / count) for word, count in known.items()}
    sizes = [sum(weight[w] for w in words) for words in sets]
    places: dict[str, list[int]] = defaultdict(list)
    for index, words in enumerate(sets):
        common: dict[int, float] = defaultdict(float)
        for word in words:
            if known[word] <= _COMMON:
                for other in places[word]:
                    common[other] += weight[word]
        often = [w for w in words if known[w] > _COMMON]
        for other, shared in common.items():
            if amounts[other] != amounts[index]:
                continue
            shared += sum(weight[w] for w in often if w in sets[other])
            share = 2 * shared / (sizes[index] + sizes[other])
            if share >= MAY_ASK_THE_SAME:
                yield other, index, share
        for word in words:
            places[word].append(index)
