"""Finding names in texts, links that go round, and putting a draft together. All texts are made up."""

from __future__ import annotations

import time

import pytest

from nx_engine.modules.curation.chunking.sentences import split_sentences
from nx_engine.modules.curation.concepts.ask import (
    Said,
    SaidLink,
    SaidTerm,
    read_groups,
    read_links,
    read_terms,
)
from nx_engine.modules.curation.concepts.draft import (
    Draft,
    Passage,
    confidence,
    names_in,
    put_together,
)
from nx_engine.modules.curation.concepts.loops import Link, find_loops, loop_with
from nx_engine.modules.curation.concepts.matching import (
    Finder,
    Meaning,
    best_sentence,
    choose_meaning,
)
from nx_engine.modules.curation.concepts.terms import LinkKind, fold


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("Dental claims", "dental claim"),
        ("policies", "Policy"),
        ("the insurer's form", "The insurer form"),
        ("FNOL", "fnol"),
        ("claim-form", "claim form"),
    ],
)
def test_the_same_name(one: str, two: str) -> None:
    assert fold(one) == fold(two)


def test_other_names_stay_apart() -> None:
    assert len({fold(it) for it in ("claim", "claimant", "loss", "status", "analysis", "gas")}) == 6
    assert fold("loss") == ("loss",)


def test_all_names_are_found_in_one_go() -> None:
    finder = Finder(
        [("a", "claim"), ("b", "claim form"), ("c", "保険金"), ("d", "form"), ("e", "...")]
    )
    text = "Claims need the claim forms. 保険金を払う。"
    found = [(it.key, text[it.start : it.end]) for it in finder.find(text)]
    assert sorted(found) == [
        ("a", "Claims"), ("a", "claim"), ("b", "claim forms"), ("c", "保険金"), ("d", "forms"),
    ]  # fmt: skip
    many = Finder((str(n), f"term {n} of the list") for n in range(20_000))
    began = time.perf_counter()
    assert len(many.find("We speak of term 77 of the list. " * 200)) == 200
    assert time.perf_counter() - began < 5


def test_the_words_around_choose_between_two_meanings() -> None:
    meanings = {
        "contract": Meaning.of(["The contract with a customer", "premium", "insurer"]),
        "rule": Meaning.of(["A rule for the staff", "password"]),
    }
    keys = ["contract", "rule"]
    assert choose_meaning(keys, "The policy has a premium.", meanings) == ["contract"]
    assert choose_meaning(keys, "The policy for each password.", meanings) == ["rule"]
    assert choose_meaning(keys, "Read the policy.", meanings) == keys
    assert choose_meaning(["rule"], "Read the policy.", meanings) == ["rule"]


def link(name: str, kind: LinkKind = LinkKind.PART_OF) -> Link:
    return Link(name, name[0], kind, name[1])


def test_loops_are_found_for_each_kind_alone() -> None:
    assert find_loops([link("ab"), link("bc"), link("ac")]) == []
    assert find_loops([link("ab"), link("ba", LinkKind.IS_A)]) == []
    assert find_loops([link("ab", LinkKind.RELATED), link("ba", LinkKind.RELATED)]) == []
    [loop] = find_loops([link("ab"), link("ba"), link("xa")])
    assert [it.id for it in loop] == ["ab", "ba"]
    [one, two] = find_loops(
        [link("ab"), link("bc"), link("cd"), link("da"), link("ca"), link("xx")]
    )
    assert {len(one), len(two)} == {3, 1}, "the shortest way round"
    chain = [Link(str(n), f"t{n}", LinkKind.IS_A, f"t{n + 1}") for n in range(20_000)]
    assert find_loops(chain) == []
    assert len(find_loops([*chain, Link("last", "t20000", LinkKind.IS_A, "t0")])[0]) == 20_001


def test_the_loop_that_a_link_would_close() -> None:
    there = [link("ab"), link("bc")]
    assert [it.id for it in loop_with(link("ca"), there) or ()] == ["ca", "ab", "bc"]
    assert loop_with(link("ac"), there) is None
    assert loop_with(link("ca", LinkKind.IS_A), there) is None
    assert loop_with(link("aa"), there) == (link("aa"),)


TEXT = "The first notice of loss (FNOL) starts a claim. The claim form has a cover sheet."


def test_only_what_stands_in_the_passage_is_used() -> None:
    said = read_terms(
        {
            "terms": [
                {"name": "first notice of loss", "meaning": "It  starts a claim.", "synonyms": ["FNOL", "report"]},
                {"name": "claim form", "meaning": "A paper.", "synonyms": ["Claim Forms"]},
                {"name": "cover sheets", "meaning": "", "synonyms": []},
                {"name": "deductible", "meaning": "Made up.", "synonyms": []},
                {"name": "the first notice of loss FNOL starts a claim", "meaning": "", "synonyms": []},
            ],
        },
        TEXT,
    )  # fmt: skip
    assert said.terms == (
        SaidTerm("first notice of loss", "It starts a claim.", ("FNOL",)),
        SaidTerm("claim form", "A paper.", ()),
        SaidTerm("cover sheets", "", ()),
    )
    assert said.not_there == 2


def test_goes_with_counts_only_where_the_model_says_nothing_more() -> None:
    nothing = {"kind_of": "none", "part_of": "none", "goes_with": []}
    assert read_links(
        {
            "cover sheet": {**nothing, "part_of": "claim form", "goes_with": ["claim form"]},
            "claim form": {**nothing, "goes_with": ["cover sheet", "claim"]},
            "claim": {**nothing, "goes_with": ["claim form"]},
            "dental claim": {**nothing, "kind_of": "claim"},
        }
    ) == (
        SaidLink("cover sheet", LinkKind.PART_OF, "claim form"),
        SaidLink("dental claim", LinkKind.IS_A, "claim"),
        SaidLink("claim", LinkKind.RELATED, "claim form"),
    )


def test_every_meaning_ends_up_in_one_group() -> None:
    assert read_groups({"groups": [[1, 3], [2, 3], [9]]}, 4) == [[0, 2, 3], [1]]
    assert read_groups({"groups": []}, 2) == [[0, 1]]


def said(number: int, text: str, *terms: str, links: tuple[SaidLink, ...] = ()) -> Passage:
    """`name:meaning=synonym` for each term."""
    found = []
    for term in terms:
        rest, _, synonym = term.partition("=")
        name, _, meaning = rest.partition(":")
        found.append(SaidTerm(name, meaning, (synonym,) if synonym else ()))
    return Passage(f"c{number}", f"d{number}", text, Said(tuple(found), links))


def one_meaning(name: str, meanings: object) -> list[list[int]]:
    return [list(range(len(meanings)))]  # type: ignore[arg-type]


def test_a_draft_counts_in_how_many_passages_the_model_found_something() -> None:
    part = SaidLink("cover sheet", LinkKind.PART_OF, "claim form")
    turned = SaidLink("claim form", LinkKind.PART_OF, "cover sheet")
    related = SaidLink("claim form", LinkKind.RELATED, "cover sheet")
    draft = put_together(
        [
            said(1, "The cover sheet of a claim form.", "cover sheet:first", "claim form", links=(part,)),
            said(2, "A Claim form has a cover sheet.", "Claim forms", "cover sheet:the first page", links=(part, related)),
            said(3, "A claim form without a cover sheet.", "claim form"),
            said(4, "The FNOL, or first notice of loss.", "first notice of loss=FNOL"),
            said(5, "Write the FNOL. Or the first notice of loss.", "FNOL"),
            said(6, "The cover sheet holds the claim form.", "claim form", "cover sheet", links=(turned,)),
        ],
        one_meaning,
    )  # fmt: skip
    terms = {term.label: term for term in draft.terms}
    assert set(terms) == {"claim form", "cover sheet", "first notice of loss"}
    assert (len(terms["claim form"].passages), terms["claim form"].asked) == (4, 4)
    assert (len(terms["cover sheet"].passages), terms["cover sheet"].asked) == (3, 4)
    assert terms["cover sheet"].meaning == "the first page"
    assert terms["cover sheet"].confidence == pytest.approx(4 / 6)
    notice = terms["first notice of loss"]
    assert [it.chunk_id for it in notice.passages] == ["c4", "c5"]
    assert (len(notice.synonyms["FNOL"].passages), notice.synonyms["FNOL"].asked) == (1, 2)
    names = [term.label for term in draft.terms]
    assert {(names[it.source], names[it.target], len(it.passages), it.asked) for it in draft.links} == {
        ("cover sheet", "claim form", 2, 4),
        ("claim form", "cover sheet", 1, 4),
    }  # fmt: skip


def test_one_word_with_two_meanings_gives_two_terms_with_their_own_passages() -> None:
    adds = SaidLink("premium", LinkKind.RELATED, "policy")

    def split(name: str, meanings: object) -> list[list[int]]:
        return [[0, 2], [1]] if name == "policy" else one_meaning(name, meanings)

    draft: Draft = put_together(
        [
            said(1, "The policy has a premium.", "policy:the contract", "premium", links=(adds,)),
            said(2, "Sign the policy for passwords.", "policy:a rule for staff"),
            said(3, "A policy lasts a year.", "policy:a contract with a customer"),
        ],
        split,
    )
    [contract, rule] = [term for term in draft.terms if term.label == "policy"]
    assert [it.chunk_id for it in contract.passages] == ["c1", "c3"]
    assert [it.chunk_id for it in rule.passages] == ["c2"]
    assert (contract.same_name, rule.same_name) == (1, 1)
    [found] = draft.links
    assert draft.terms[found.source if found.target == 1 else found.target].meaning in (
        "a contract with a customer",
        "",
    )


def test_more_evidence_makes_the_app_more_certain() -> None:
    assert confidence(1, 1) < confidence(3, 3) < confidence(30, 30) < 1
    assert confidence(1, 5) < confidence(1, 1)


def test_the_second_question_gets_every_term_that_stands_in_the_passage() -> None:
    passages = [
        said(1, "A claim has a cover sheet.", "claim", "cover sheet=front page"),
        said(2, "The front page of the claims file is red.", "file"),
    ]
    # The model named two of them only in the first passage, and one by another name.
    assert names_in(passages) == {
        "c1": ["claim", "cover sheet"],
        "c2": ["file", "claim", "cover sheet"],
    }


def test_a_link_finds_the_right_one_of_two_terms_with_the_same_name() -> None:
    texts = (
        "A policy is a contract with a customer.",
        "A policy is a rule for the staff.",
        "The rider changes the contract of the customer, which is the policy.",
    )
    passages = [
        said(1, texts[0], "policy:contract"),
        said(2, texts[1], "policy:rule"),
        # Here the model did not explain the word again.
        said(3, texts[2], "rider:change", links=(SaidLink("rider", LinkKind.PART_OF, "policy"),)),
    ]
    draft = put_together(passages, lambda _, meanings: [[0], [1]])
    [link] = draft.links
    assert draft.terms[link.target].meaning == "contract"


def test_the_sentence_that_explains_a_term_is_its_source() -> None:
    text = "Riders\n\nEvery rider needs a signature. A rider is a change of the contract."
    places = Finder([("r", "rider")]).find(text)
    sentences = split_sentences(text)
    assert best_sentence(text, places, sentences) == "Every rider needs a signature."
    said = best_sentence(text, places, sentences, "A change of a contract")
    assert said == "A rider is a change of the contract."
    assert best_sentence("Riders", places[:1], [(0, 6)]) == "Riders"
    assert best_sentence(text, [], sentences) == ""
