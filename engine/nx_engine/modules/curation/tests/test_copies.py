"""Finding copies: fingerprints, pairs, groups and marked differences."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from nx_engine.modules.curation.copies import clusters, pairs
from nx_engine.modules.curation.copies.clusters import Candidate, KeepReason, Pair
from nx_engine.modules.curation.copies.difference import Side, difference
from nx_engine.modules.curation.copies.fingerprint import (
    Fingerprint,
    Hashes,
    estimated_likeness,
    fingerprint,
    likeness,
    normal_number,
    plain,
)

VOCABULARY = [f"word{number}" for number in range(3000)]


def text_of(chance: random.Random, length: int = 300) -> list[str]:
    return chance.choices(VOCABULARY, k=length)


def changed(words: list[str], count: int, chance: random.Random) -> list[str]:
    """The same words with some of them replaced."""
    words = list(words)
    for place in chance.sample(range(len(words)), count):
        words[place] = chance.choice(VOCABULARY)
    return words


def of(words: list[str]) -> tuple[Fingerprint, Hashes]:
    return fingerprint([" ".join(words)])


def test_layout_does_not_make_a_text_different() -> None:
    one = fingerprint([plain("The  limit\nis 5 ﬁles.")])[0]
    two = fingerprint([plain("The limit is 5\u00a0files. ")])[0]
    assert one.text_digest == two.text_digest


def test_the_estimate_is_close_to_the_exact_likeness() -> None:
    chance = random.Random(1)
    errors = []
    for count in (0, 2, 5, 10, 20, 40):
        first = text_of(chance)
        one, two = of(first), of(changed(first, count, chance))
        exact = likeness(one[1], two[1])
        errors.append(abs(exact - estimated_likeness(one[0].signature, two[0].signature)))
    assert max(errors) < 0.12
    assert sum(errors) / len(errors) < 0.05


def test_numbers_are_compared_apart_from_the_text() -> None:
    first = fingerprint(["The limit is 5,000 euros for two people."])[0]
    same = fingerprint(["For two people the limit is 5.000 euros."])[0]
    other = fingerprint(["The limit is 500 euros for two people."])[0]
    in_words = fingerprint(["The limit is 5,000 euros for three people."])[0]
    assert first.numbers_digest == same.numbers_digest
    assert len({first.numbers_digest, other.numbers_digest, in_words.numbers_digest}) == 3
    assert [normal_number(n) for n in ("1,234,567", "3,5", "3.50")] == ["1234567", "3.5", "3.50"]


def test_a_negation_is_noticed() -> None:
    first = fingerprint(["You must not open the valve."])[0]
    other = fingerprint(["You must now open the valve."])[0]
    assert first.negations_digest != other.negations_digest
    assert fingerprint(["Don't do it."])[0].negations_digest != first.negations_digest


@pytest.mark.parametrize("text", ["", "two words", "日本語の文書です。東京の規則", "ein"])
def test_short_and_unusual_texts_work(text: str) -> None:
    found, groups = fingerprint([text])
    assert estimated_likeness(found.signature, found.signature) == 1.0
    assert likeness(groups, groups) == (1.0 if len(groups) else 0.0)


def test_near_copies_are_found_among_many_documents() -> None:
    chance = random.Random(2)
    texts = [text_of(chance) for _ in range(400)]
    planted = {}
    for number in range(100):
        # Each changed word takes about five of the 300 groups away.
        texts.append(changed(texts[number], chance.randint(1, 9), chance))
        planted[number, 400 + number] = True
    prints = [of(words) for words in texts]
    signatures = np.stack([item[0].signature for item in prints])
    candidates = pairs.near_candidates(signatures)
    guesses = pairs.estimates(signatures, candidates)
    found = {
        (int(a), int(b)) for (a, b), guess in zip(candidates, guesses, strict=True) if guess > 0.5
    }
    alike = {pair for pair in planted if likeness(prints[pair[0]][1], prints[pair[1]][1]) >= 0.6}
    assert len(alike) > 90
    assert alike <= found
    assert found <= set(planted)


def test_thousands_of_equal_signatures_do_not_give_millions_of_pairs() -> None:
    signatures = np.zeros((3000, 128), dtype=np.uint32)
    candidates = pairs.near_candidates(signatures)
    assert len(candidates) <= 3000 * 12
    links = [Pair(f"{a:05}", f"{b:05}", False, 1.0, None) for a, b in candidates.tolist()]
    assert len(clusters.groups(links)) == 1


def test_no_pair_with_the_same_meaning_is_missed() -> None:
    chance = np.random.default_rng(3)
    vectors = pairs.unit(chance.normal(size=(2500, 32)).tolist())
    vectors[2400] = vectors[7]
    likes = vectors @ vectors.T
    wanted = {
        (int(a), int(b)) for a, b in np.argwhere(np.triu(likes, k=1) >= 0.7) if int(a) != int(b)
    }
    everything = lambda row, others: np.ones(len(others), dtype=np.bool_)  # noqa: E731
    found = {(a, b) for a, b, _ in pairs.meaning_pairs(vectors, everything)}
    assert (7, 2400) in found
    assert found == wanted


def test_groups_and_links() -> None:
    a_b = Pair("a", "b", False, 0.9, None)
    b_c = Pair("b", "c", False, 0.8, 0.95)
    d_e = Pair("d", "e", True, None, None)
    links = [pair for pair in (a_b, b_c, d_e) if clusters.is_link(pair, 0.85, None)]
    assert clusters.groups(links) == [["a", "b"], ["d", "e"]]
    links = [pair for pair in (a_b, b_c, d_e) if clusters.is_link(pair, 0.85, 0.9)]
    assert clusters.groups(links) == [["a", "b", "c"], ["d", "e"]]


def candidate(document_id: str, name: str = "a.pdf", **changes: Any) -> Candidate:
    values: dict[str, object] = {
        "document_id": document_id,
        "path": name,
        "name": name,
        "word_count": 100,
        "modified_at": None,
        "has_category": False,
        "kept_by_hand": False,
    }
    return Candidate(**(values | changes))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"kept_by_hand": True}, KeepReason.BY_HAND),
        ({"has_category": True}, KeepReason.HAS_CATEGORY),
        ({"modified_at": datetime(2026, 1, 1, tzinfo=UTC)}, KeepReason.NEWEST),
        ({"word_count": 120}, KeepReason.LONGEST),
        ({"path": "a"}, KeepReason.FIRST),
    ],
)
def test_the_document_to_keep(changes: dict[str, Any], reason: KeepReason) -> None:
    best = candidate("z", **changes)
    others = [candidate("a", "Report (2).pdf"), candidate("b"), candidate("c")]
    assert clusters.choose_keeper([*others, best]) == ("z", reason)


def test_a_name_that_says_copy_comes_last() -> None:
    chosen = clusters.choose_keeper([candidate("a", "Plan - Copy.pdf"), candidate("b", "Plan.pdf")])
    assert chosen == ("b", KeepReason.NAME_SAYS_COPY)


def test_groups_keep_their_numbers() -> None:
    before = {"a": "one", "b": "one", "c": "one", "d": "two"}
    assert clusters.old_names([["a"], ["b", "c", "d"], ["x"]], before) == {1: "one"}
    assert clusters.old_names([["a", "b"], ["c", "d"]], before) == {0: "one", 1: "two"}


def test_the_difference_marks_a_changed_number() -> None:
    same = "The rules hold for everybody. " * 20
    found, cut = difference([same, "The limit is 500 euros."], [same, "The limit is 5,000 euros."])
    assert not cut
    different = [(item.side, item.text, item.matters) for item in found if item.side != Side.BOTH]
    assert different == [(Side.ONE, "500", True), (Side.TWO, "5,000", True)]
    assert found[0].text.startswith("… ") and len(found[0].text) < 200


def test_the_difference_of_whole_paragraphs() -> None:
    found, _ = difference(["A", "B", "C"], ["A", "C", "Never again"])
    assert [(item.side, item.text.strip(), item.matters) for item in found] == [
        (Side.BOTH, "A", False),
        (Side.ONE, "B", False),
        (Side.BOTH, "C", False),
        (Side.TWO, "Never again", True),
    ]
    assert difference(["A"], ["A"])[0][0].side is Side.BOTH
