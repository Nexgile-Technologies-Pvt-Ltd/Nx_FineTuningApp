"""What a model line has for each term of the concept map (CUR-11). All texts are made up."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

import pytest

from nx_engine.contracts.datasets import NewRow
from nx_engine.contracts.evaluation import CaseChange
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core.errors import AppError, ConflictError, InvalidError, NotFoundError
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.curation.concept_map import EntryState
from nx_engine.modules.curation.concepts.conflicts import NEAREST, Pair, alike
from nx_engine.modules.curation.coverage import LineSettings, MapGap, TermCount, Wanted
from nx_engine.modules.curation.service import CurationService

from .a_line import EXCESS, LINE, OTHER, RIDER, TEST_SET, ALine
from .conftest import PROJECT, AddDocument, logged
from .test_classification import catalogue, llm

__all__ = ["catalogue", "llm"]


@pytest.fixture
def line(service: CurationService, add: AddDocument) -> ALine:
    return ALine(service, add)


def term(line: ALine, name: str) -> TermCount:
    return next(it for it in line.service.lines.view(LINE).terms if it.term.label == name)


# ---- Pairs and cases ------------------------------------------------------------------------


def test_each_term_has_its_pairs_and_its_test_cases(line: ALine) -> None:
    version = line.ready()
    # "excess" stands in what the system says and in a row that is kept for a test. Neither counts.
    assert line.numbers() == {"excess": (0, 1), "rider": (1, 0), "office": (6, 1)}
    found = line.service.lines.view(LINE)
    assert found.version == version
    assert found.line.totals == {"pairs": 7, "cases": 2, "blind_cases": 3}
    assert not found.is_old
    # The terms with the least come first.
    assert [(it.term.label, it.gaps) for it in found.terms] == [
        ("excess", (MapGap.PAIRS, MapGap.CASES)),
        ("rider", (MapGap.PAIRS, MapGap.CASES)),
        ("office", (MapGap.CASES,)),
    ]


def test_another_name_of_a_term_counts_for_the_term(line: ALine) -> None:
    line.dataset(*line.pairs("How high is the deductible?", "Is the excess the deductible?"))
    line.count()
    assert line.numbers()["excess"] == (2, 1)


def test_a_name_with_two_meanings_counts_for_the_one_that_the_text_speaks_of(line: ALine) -> None:
    here = line.service.concept_map
    here.add_term(PROJECT, "policy", "The contract with a customer about a damage")
    here.add_term(PROJECT, "policy", "A rule for the staff in the building")
    line.dataset(
        *line.pairs(
            "Which customer has a contract, a policy?",
            "Does the policy pay the damage of the customer?",
            "Is there a policy for staff who park at the building?",
        )
    )
    line.count()
    found = {
        it.term.definition: it.pairs
        for it in line.service.lines.view(LINE).terms
        if it.term.label == "policy"
    }
    assert found == {
        "The contract with a customer about a damage": 2,
        "A rule for the staff in the building": 1,
    }


def test_only_confirmed_terms_count(line: ALine) -> None:
    line.ready()
    line.service.concept_map.decide(PROJECT, [line.terms["rider"]], EntryState.REJECTED)
    assert [it.term.label for it in line.service.lines.view(LINE).terms] == ["excess", "office"]


def test_before_somebody_counts_there_is_no_gap_and_no_dataset_is_needed(line: ALine) -> None:
    found = line.service.lines.view(LINE)
    assert found.version is None and found.line.counted_at is None
    assert [it.gaps for it in found.terms] == [(), (), ()]
    line.count()
    assert line.numbers() == {"excess": (0, 1), "rider": (0, 0), "office": (0, 1)}


def test_blind_cases_are_counted_but_nobody_learns_what_they_ask(line: ALine) -> None:
    line.ready()
    assert line.service.lines.view(LINE).line.totals["blind_cases"] == 3
    assert "blind" not in json.dumps(line.service.lines.view(LINE).line.counts)


def test_new_rows_and_new_terms_make_the_numbers_old(line: ALine) -> None:
    line.ready()
    line.service.concept_map.add_term(PROJECT, "caretaker", "Opens the office")
    assert line.service.lines.view(LINE).is_old
    line.count()
    assert not line.service.lines.view(LINE).is_old


def test_somebody_can_choose_an_older_dataset(line: ALine) -> None:
    old = line.dataset(*line.pairs(EXCESS[0]), name="Old pairs")
    line.dataset(*line.pairs(RIDER[0]), name="New pairs")
    line.count()
    assert line.numbers()["excess"][0] == 0
    line.want(Wanted.COUNT, version_id=old.id)
    assert line.numbers()["excess"][0] == 1
    line.dataset(*line.pairs(EXCESS[1]), name="Newer pairs")
    assert not line.service.lines.view(LINE).is_old
    line.count()  # Without a choice it is the newest one again.
    line.dataset(*line.pairs(OTHER[1]), name="Newest pairs")
    assert line.service.lines.view(LINE).is_old
    with pytest.raises(NotFoundError):
        line.service.lines.want(LINE, [Wanted.COUNT], "0" * 36)


# ---- Settings and marks -----------------------------------------------------------------------


def test_the_limits_can_be_changed(line: ALine) -> None:
    line.ready()
    lines = line.service.lines
    lines.save_settings(LINE, LineSettings(fewest_pairs=1, fewest_cases=1))
    assert {it.term.label: it.gaps for it in lines.view(LINE).terms} == {
        "excess": (MapGap.PAIRS,),
        "rider": (MapGap.CASES,),
        "office": (),
    }
    assert logged()[0].action == "curation.map_line_settings_changed"
    for wrong in (LineSettings(fewest_pairs=0), LineSettings(fewest_cases=1001)):
        with pytest.raises(InvalidError):
            lines.save_settings(LINE, wrong)


def test_a_rare_term_can_be_marked_as_not_needed_and_is_no_gap_then(line: ALine) -> None:
    line.ready()
    lines = line.service.lines
    lines.mark(LINE, line.terms["rider"], needed=False)
    lines.mark(LINE, line.terms["rider"], needed=False)
    assert term(line, "rider").not_needed and term(line, "rider").gaps == ()
    assert lines.view(LINE).terms[-1].term.label == "rider"
    assert logged()[0].action == "curation.map_term_marked"
    lines.mark(LINE, line.terms["rider"], needed=True)
    assert term(line, "rider").gaps == (MapGap.PAIRS, MapGap.CASES)
    with pytest.raises(NotFoundError):
        lines.mark(LINE, "0" * 36, needed=False)


def test_a_test_case_can_be_added_for_a_term(line: ALine) -> None:
    line.ready()
    case = CaseChange(question="What does a rider change?", reference="The contract")
    line.service.lines.add_case(LINE, line.terms["rider"], TEST_SET, case)
    line.count()
    assert line.numbers()["rider"] == (1, 1)
    assert "curation.map_case_added" in [it.action for it in logged()]


# ---- Answers that contradict each other -----------------------------------------------------


class Judge:
    """Calls it a contradiction when both answers say how many days, and the numbers differ."""

    def __init__(self) -> None:
        self.fact = "How long can somebody report the excess?"
        self.questions: list[str] = []

    def __call__(self, request: GenerateRequest) -> str:
        text = request.messages[1].content
        self.questions.append(text)
        first, second = re.findall(r"Answer: (.*)", text)
        both = "days" in first and "days" in second
        verdict = ("agree" if first == second else "disagree") if both else "different facts"
        return json.dumps({"fact": self.fact, "first": first, "second": second, "verdict": verdict})


@pytest.fixture
def judge(llm: FakeLlm, line: ALine) -> Judge:
    llm.answer = made_up = Judge()
    line.service.lines.save_settings(LINE, LineSettings(model_id=OPEN_TEACHER_ID))
    return made_up


def said(line: ALine, answers: Mapping[str, str]) -> list[NewRow]:
    rows = line.pairs(*answers)
    return [
        NewRow(
            kind=it.kind,
            origin=it.origin,
            teacher=it.teacher,
            messages=(*it.messages[:-1], type(it.messages[0])(role="assistant", content=answer)),
        )
        for it, answer in zip(rows, answers.values(), strict=True)
    ]


DAYS = {
    "How long can I report an excess?": "You have 14 days.",
    "Until when can I report the excess?": "You have 30 days.",
    "Who pays the excess?": "The customer.",
}


def conflicts(line: ALine) -> list[tuple[str, str, str]]:
    found = line.service.answers.page(LINE, PageRequest())
    assert all(it.first and it.second for it in found.items)
    return [
        (it.term, str(it.first.messages[-1].content), str(it.second.messages[-1].content))
        for it in found.items
        if it.first and it.second
    ]


def test_two_answers_that_contradict_each_other_are_found(line: ALine, judge: Judge) -> None:
    line.dataset(*said(line, DAYS))
    result = line.want(Wanted.ANSWERS)
    assert result["conflicts"] == 1
    assert conflicts(line) == [("excess", "You have 14 days.", "You have 30 days.")]
    assert term(line, "excess").conflicts == 1
    entry = next(it for it in logged() if it.action == "curation.map_answers_compared")
    assert entry.details["conflict_count"] == 1


def test_two_answers_without_a_fact_in_common_do_not_contradict_each_other(
    line: ALine, judge: Judge
) -> None:
    judge.fact = "None"
    line.dataset(*said(line, DAYS))
    line.want(Wanted.ANSWERS)
    assert len(judge.questions) == 3, "each two of the three answers once"
    assert conflicts(line) == []


def test_only_the_most_similar_answers_are_compared() -> None:
    # Two that say something about the same machine, for each of 300 machines.
    pairs = [
        Pair(
            2 * number + side, f"{number}-{side}", f"How hot is machine {number} for glass?", answer
        )
        for number in range(300)
        for side, answer in enumerate(("Rather cold", "It is very warm there"))
    ]
    found = list(alike(pairs))
    assert len(found) <= NEAREST * len(pairs)
    best = max(found, key=lambda it: it[0])[1]
    assert best[0].question == best[1].question
    together = {frozenset((one.position, two.position)) for _, (one, two) in found}
    assert {frozenset((2 * number, 2 * number + 1)) for number in range(300)} <= together
    assert list(alike(pairs[:1])) == []


def test_a_person_can_say_that_both_are_right_and_that_stays(line: ALine, judge: Judge) -> None:
    line.dataset(*said(line, DAYS))
    line.want(Wanted.ANSWERS)
    [found] = line.service.answers.page(LINE, PageRequest()).items
    line.service.answers.both_right(LINE, found.row.id)
    assert conflicts(line) == [] and term(line, "excess").conflicts == 0
    # Also when the two rows stand in a newer version.
    line.dataset(*said(line, {"Who opens the office?": "The caretaker"} | DAYS), name="Newer")
    assert line.want(Wanted.ANSWERS)["conflicts"] == 0
    with pytest.raises(NotFoundError):
        line.service.answers.both_right(LINE, "0" * 36)


def test_a_row_that_has_changed_shows_no_wrong_text(line: ALine, judge: Judge) -> None:
    version = line.dataset(*said(line, DAYS))
    line.want(Wanted.ANSWERS)
    fake = line.datasets
    fake.rows[version.id] = list(reversed(fake.rows[version.id]))
    [found] = line.service.answers.page(LINE, PageRequest()).items
    assert found.first is None or found.second is None


def test_the_answers_need_a_model_that_may_read_them(line: ALine, llm: FakeLlm) -> None:
    with pytest.raises(AppError):
        line.service.answers.check(LINE)
    line.service.lines.save_settings(LINE, LineSettings(model_id=LOCKED_TEACHER_ID))
    with pytest.raises(AppError):
        line.service.answers.check(LINE)


# ---- What the map does where it is on --------------------------------------------------------


def test_pairs_by_the_map_need_a_map_that_is_on(line: ALine) -> None:
    line.ready()
    with pytest.raises(ConflictError) as refused:
        line.service.trials.write_pairs(LINE, 3)
    assert "off" in refused.value.detail
    assert not line.service.uses_concept_map(LINE)
