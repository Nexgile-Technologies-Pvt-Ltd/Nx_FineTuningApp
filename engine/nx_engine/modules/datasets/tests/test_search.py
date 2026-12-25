"""The search for the passages closest to a question."""

from __future__ import annotations

import pytest
from nx_engine.modules.datasets import search
from nx_engine.modules.datasets.search import Index, words

RULES = {
    "claims": "A branch may approve a water damage claim of up to 5,000 euros.",
    "travel": "Employees book train tickets with the travel desk, second class only.",
    "leave": "A request for parental leave has to arrive seven weeks before the first day.",
    "storage": "Files of closed claims are kept for ten years in the central archive.",
}


def index(*questions: str, passages: dict[str, str] = RULES) -> Index:
    found = Index(questions)
    for name, text in passages.items():
        found.add(name, text)
    return found


@pytest.mark.parametrize(
    ("question", "name"),
    [
        ("How long are the files of a closed claim kept?", "storage"),
        ("Which amount may a branch approve?", "claims"),
        ("When must requests for parental leave arrive?", "leave"),
        ("Who books a train ticket?", "travel"),
    ],
)
def test_the_passage_with_the_answer_comes_first(question: str, name: str) -> None:
    assert index(question).nearest(question, 2)[0].name == name


def test_a_question_without_a_common_word_finds_nothing() -> None:
    assert index("Zebra?").nearest("Zebra?", 5) == []
    assert index("Zebra?", passages={}).nearest("Zebra?", 5) == []


def test_a_passage_can_be_asked_for_in_any_case() -> None:
    question = "How long are the files of a closed claim kept?"
    found = index(question).nearest(question, 2, first=["travel"])
    assert [hit.name for hit in found] == ["travel", "storage"]


def test_a_script_without_spaces_is_searched_by_pairs_of_characters() -> None:
    assert words("出張費 2024") == ["出張", "張費", "2024"]
    texts = {
        "travel": "出張費は翌月末までに精算してください。",
        "leave": "育児休暇は七週間前までに申請します。",
    }
    question = "育児休暇の申請はいつまでですか"
    assert index(question, passages=texts).nearest(question, 1)[0].name == "leave"


def test_a_word_that_nearly_all_passages_share_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search, "COMMON", 3)
    texts = {f"{n}": f"the rule {n}" for n in range(8)}
    found = index("the rule 7", passages=texts)
    assert [hit.name for hit in found.nearest("the rule 7", 5)] == ["7"]


def test_the_same_question_always_gives_the_same_order() -> None:
    texts = dict.fromkeys("abcdef", "the same words")
    found = index("same words", passages=texts)
    assert [hit.name for hit in found.nearest("same words", 3)] == ["a", "b", "c"]
