"""Puts what the model said about single passages together to one draft.

The app does not ask the model how sure it is, because such numbers say little. It counts instead: of the
passages that have both ends of a link, in how many did the model find the link? One of one gives 0.67,
three of three 0.8, and one of five 0.29 (the rule of succession by Laplace).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .ask import Said
from .matching import Finder, Meaning, choose_meaning
from .terms import LinkKind, fold

type Words = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Passage:
    chunk_id: str
    document_id: str
    text: str
    said: Said


@dataclass(slots=True)
class DraftEntry:
    """What the draft says, with the passages in which the model found it."""

    passages: list[Passage]
    asked: int
    """In so many of the passages that the model read, this could have been found."""

    @property
    def confidence(self) -> float:
        return confidence(len(self.passages), self.asked)


@dataclass(slots=True)
class DraftTerm(DraftEntry):
    label: str = ""
    meaning: str = ""
    synonyms: dict[str, DraftEntry] = field(default_factory=dict)
    same_name: int = 0
    """How many other terms of the draft have this name with another meaning."""


@dataclass(slots=True)
class DraftLink(DraftEntry):
    source: int = 0
    kind: LinkKind = LinkKind.RELATED
    target: int = 0


@dataclass(frozen=True, slots=True)
class Draft:
    terms: tuple[DraftTerm, ...]
    links: tuple[DraftLink, ...]


type Split = Callable[[str, Sequence[str]], list[list[int]]]
"""Gets a name and what it means in each passage, and puts the places with the same meaning into one group."""


def confidence(found: int, asked: int) -> float:
    return (found + 1) / (max(found, asked) + 2)


@dataclass(slots=True)
class _Name:
    """All that was said about one name."""

    forms: Counter[str] = field(default_factory=Counter)
    seen: dict[str, tuple[Passage, str]] = field(default_factory=dict)
    """By chunk: the passage, and what the name means there."""


type _Pairs = defaultdict[tuple[Words, Words], dict[str, Passage]]
"""For a name and another name of the same thing: the passages that say so, by chunk."""


def _collect(passages: Iterable[Passage]) -> tuple[defaultdict[Words, _Name], _Pairs]:
    names: defaultdict[Words, _Name] = defaultdict(_Name)
    pairs: _Pairs = defaultdict(dict)
    for passage in passages:
        for term in passage.said.terms:
            words = fold(term.name)
            names[words].forms[term.name] += 1
            names[words].seen.setdefault(passage.chunk_id, (passage, term.meaning))
            for text in term.synonyms:
                pairs[words, fold(text)][passage.chunk_id] = passage
                names[fold(text)].forms[text] += 1
    return names, pairs


def names_in(passages: Sequence[Passage]) -> dict[str, list[str]]:
    """The terms that stand in each chunk, also those that the model called a term only in another one.

    Those that it named for this chunk come first.
    """
    names, pairs = _collect(passages)
    main = _main_names(names, pairs)
    there = _where(passages, names, main)
    terms = [words for words, name in names.items() if words not in main and name.seen]
    found: dict[str, list[str]] = {}
    for passage in passages:
        named = {main.get(words, words) for words in (fold(it.name) for it in passage.said.terms)}
        here = [words for words in terms if passage.chunk_id in there[words]]
        here.sort(key=lambda words: words not in named)
        found[passage.chunk_id] = [_form(names[words].forms) for words in here]
    return found


def put_together(passages: Sequence[Passage], split: Split) -> Draft:
    names, pairs = _collect(passages)
    main = _main_names(names, pairs)
    there = _where(passages, names, main)

    terms: list[DraftTerm] = []
    #: The terms of a name, each with the chunks in which it has this meaning.
    of_name: defaultdict[Words, list[tuple[int, set[str]]]] = defaultdict(list)
    for words, name in names.items():
        if words in main:
            continue
        seen = dict(name.seen)
        others = [other for other, owner in main.items() if owner == words]
        for other in others:
            seen |= {key: it for key, it in names[other].seen.items() if key not in seen}
        if not seen:
            continue
        label = _form(name.forms)
        listed = list(seen.values())
        groups = split(label, [meaning for _, meaning in listed]) if len(listed) > 1 else [[0]]
        for group in groups:
            mine = [listed[place][0] for place in group]
            made = DraftTerm(
                passages=mine,
                # With two meanings, nobody can say which of the other passages belongs to which one.
                asked=len(there[words]) if len(groups) == 1 else len(mine),
                label=label,
                meaning=max((listed[place][1] for place in group), key=len, default=""),
                same_name=len(groups) - 1,
            )
            chunks = {it.chunk_id for it in mine}
            for other in others:
                said = {**pairs.get((words, other), {}), **pairs.get((other, words), {})}
                found = [it for key, it in said.items() if len(groups) == 1 or key in chunks]
                if found:
                    both = there[words] & there[other]
                    made.synonyms[_form(names[other].forms)] = DraftEntry(found, len(both))
            of_name[words].append((len(terms), chunks))
            terms.append(made)
    return Draft(tuple(terms), _links(passages, main, there, of_name))


def _main_names(
    names: Mapping[Words, _Name], pairs: Mapping[tuple[Words, Words], Mapping[str, Passage]]
) -> dict[Words, Words]:
    """Which name is only another name of a term. The one that more passages call a term is the main one."""
    counted: Counter[tuple[Words, Words]] = Counter()
    for (one, two), found in pairs.items():
        counted[min(one, two), max(one, two)] += len(found)
    main: dict[Words, Words] = {}
    owners: set[Words] = set()
    for (one, two), _ in sorted(counted.items(), key=lambda it: (-it[1], it[0])):
        first, second = sorted(
            (one, two), key=lambda it: (-len(names[it].seen), -sum(map(len, it)), it)
        )
        # No chains: the synonym of a synonym is seldom the same thing any more.
        if second in main or second in owners or first in main:
            continue
        main[second] = first
        owners.add(first)
    return main


def _where(
    passages: Iterable[Passage], names: Iterable[Words], main: Mapping[Words, Words]
) -> defaultdict[Words, set[str]]:
    """The chunks in which each name stands, also when the model did not call it a term there.

    A term is also where one of its other names stands.
    """
    by_key = {" ".join(words): words for words in names}
    finder = Finder((key, key) for key in by_key)
    there: defaultdict[Words, set[str]] = defaultdict(set)
    for passage in passages:
        for place in finder.find(passage.text):
            there[by_key[place.key]].add(passage.chunk_id)
    for other, words in main.items():
        there[words] |= there[other]
    return there


def _form(forms: Counter[str]) -> str:
    """How most passages write it. A capital letter at the start of a sentence says nothing."""
    return min(forms, key=lambda it: (-forms[it], it != it.lower(), len(it), it))


def _texts(
    options: Sequence[tuple[int, set[str]]], passages: Iterable[Passage]
) -> dict[str, Meaning]:
    text = {it.chunk_id: it.text for it in passages}
    return {str(number): Meaning.of(text[key] for key in chunks) for number, chunks in options}


def _links(
    passages: Sequence[Passage],
    main: Mapping[Words, Words],
    there: defaultdict[Words, set[str]],
    of_name: Mapping[Words, Sequence[tuple[int, set[str]]]],
) -> tuple[DraftLink, ...]:
    found: dict[tuple[int, LinkKind, int], DraftLink] = {}

    texts = {words: _texts(options, passages) for words, options in of_name.items() if options}

    def term_in(words: Words, passage: Passage) -> int | None:
        options = of_name.get(words, ())
        if len(options) < 2:
            return options[0][0] if options else None
        for number, chunks in options:
            if passage.chunk_id in chunks:
                return number
        # The model said nothing about this word here. The words around it have to tell the meaning.
        keys = choose_meaning(texts[words].keys(), passage.text, texts[words])
        return int(keys[0]) if len(keys) == 1 else None

    for passage in passages:
        for link in passage.said.links:
            one, two = (main.get(it, it) for it in (fold(link.source), fold(link.target)))
            source, target = term_in(one, passage), term_in(two, passage)
            if source is None or target is None or source == target:
                continue
            if link.kind is LinkKind.RELATED and source > target:
                source, target = target, source
            both = there[one] & there[two]
            entry = found.setdefault(
                (source, link.kind, target),
                DraftLink([], len(both), source=source, kind=link.kind, target=target),
            )
            if passage not in entry.passages:
                entry.passages.append(passage)
    exact = {frozenset((a, b)) for a, kind, b in found if kind is not LinkKind.RELATED}
    # "Related" adds nothing where the model also says how.
    return tuple(
        it
        for (a, kind, b), it in found.items()
        if kind is not LinkKind.RELATED or frozenset((a, b)) not in exact
    )
