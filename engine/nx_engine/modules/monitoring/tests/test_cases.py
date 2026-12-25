"""Suggestions for test cases when the rules behind them change (E18.5)."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import CaseChange, TestSet
from nx_engine.contracts.llm import GenerateRequest, ResultStatus
from nx_engine.contracts.monitoring import (
    CaseDecision,
    CaseSuggestion,
    DecisionNotValidError,
    SuggestionKind,
    SuggestionNotFoundError,
    SuggestionRank,
    SuggestionState,
    SuggestionStateError,
)
from nx_engine.contracts.security import LOCAL_USER
from nx_engine.contracts.sources import DocumentState
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID, UNKNOWN_TERMS_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID

from .rules import CASES, FILING, HANDBOOK, HOTELS, OFFICE, POLICY, TRAINS, Rules

K, R, S = SuggestionKind, SuggestionRank, SuggestionState


@pytest.fixture
def rules(tmp_path: Path) -> Rules:
    return Rules(tmp_path / "test.db")


def take(rules: Rules, it: CaseSuggestion, question: str = "", answer: str = "") -> CaseSuggestion:
    draft = it.draft
    return rules.book.decide(
        it.id,
        CaseDecision.TAKE,
        question=question or (draft.question if draft else it.question or ""),
        reference=answer or (draft.reference if draft else it.reference or ""),
        actor=LOCAL_USER,
    )


def apply(rules: Rules) -> int:
    line = rules.world.projects.get_line(CLAIMS_LINE_ID)
    [made] = rules.book.apply(line, actor=LOCAL_USER)
    return made.version


# Which cases


@pytest.mark.parametrize(
    ("old", "new", "affected", "answer"),
    [
        ("30 days", "45 days", ["deadline"], "Within 45 days of the trip."),
        ("120 euros", "140 euros", ["hotel"], "Up to 140 euros a night."),
        ("ten years", "6 years", ["receipts"], "For 6 years."),
        # A sentence beside the one behind the answer. The answer is as right as before.
        ("more than 4 hours", "more than 6 hours", [], None),
    ],
)
def test_a_changed_amount_leads_to_exactly_the_affected_cases(
    rules: Rules, old: str, new: str, affected: list[str], answer: str | None
) -> None:
    before = dict(rules.evaluation.sourced)
    rules.change(old, new)
    found = rules.open()
    assert rules.names(found) == affected
    assert [it.draft.reference if it.draft else None for it in found] == (
        [answer] if answer else []
    )
    assert rules.evaluation.sourced == before, "nothing changes without a decision"


def test_it_shows_both_passages_and_says_why(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    assert (found.kind, found.rank) == (K.CHANGE, R.ANSWER)
    assert found.why == ("The answer says 30. The new text says 45.",)
    [passage] = found.passages
    assert (passage.document_name, passage.page) == (POLICY, 1)
    assert (passage.old_text, passage.new_text) == (FILING, FILING.replace("30", "45"))
    assert passage.old_sentences == ("You must file a claim within 30 days of the trip.",)
    assert passage.new_sentences == ("You must file a claim within 45 days of the trip.",)
    assert (found.question, found.reference) == CASES["deadline"][:2]
    assert (found.test_set_name, found.slice) == ("Sample: Claims triage cases", "Sample: Travel")


def test_only_new_wording_has_a_low_rank_and_nothing_waits_for_it(rules: Rules) -> None:
    rules.change(
        "You must file a claim within 30 days of the trip.",
        "A claim has to be filed no later than 30 days after the trip.",
    )
    [found] = rules.open()
    assert (rules.names([found]), found.rank) == (["deadline"], R.WORDING)
    assert found.why == ("Only the words changed, as far as the app can see.",)
    watch = rules.look()
    assert (watch.to_decide, watch.only_wording) == (0, 1)


def test_a_rule_that_moved_within_its_document_is_no_change(rules: Rules) -> None:
    rules.write(POLICY, [HOTELS, f"Claims\n\n{TRAINS}", FILING])
    rules.cut()
    assert rules.open() == []


def test_a_rule_that_moved_to_another_document_only_needs_its_new_source(rules: Rules) -> None:
    rules.write(POLICY, [FILING, TRAINS])
    rules.write(HANDBOOK, [OFFICE, HOTELS])
    rules.cut()
    [found] = rules.open()
    assert (rules.names([found]), found.kind, found.rank) == (["hotel"], K.CHANGE, R.WORDING)
    assert found.why == (f"It stands in “{HANDBOOK}” now.",)
    take(rules, found)
    apply(rules)
    [source] = rules.case("hotel").passages
    assert (source.document_name, source.text) == (HANDBOOK, HOTELS)


def test_a_deleted_rule_suggests_to_take_its_case_out(rules: Rules) -> None:
    rules.change("Receipts are kept for ten years.", "")
    [found] = rules.open()
    assert (rules.names([found]), found.kind, found.rank) == (["receipts"], K.REMOVE, R.ANSWER)
    assert found.why == (
        "This is not in the document any more: “Receipts are kept for ten years.”",
    )
    assert (found.passages[0].new_text, found.draft) == (None, None)
    rules.book.decide(found.id, CaseDecision.REMOVE, actor=LOCAL_USER)
    apply(rules)
    assert rules.keys["receipts"] not in rules.evaluation.sourced
    assert len(rules.evaluation.sourced) == len(CASES) - 1


@pytest.mark.parametrize("state", [DocumentState.DELETED, DocumentState.EXCLUDED])
def test_a_document_that_is_gone_takes_all_its_cases_with_it(
    rules: Rules, state: DocumentState
) -> None:
    rules.sources.set_state(rules.ids[POLICY], state)
    rules.cut()
    found = rules.open()
    assert sorted(rules.names(found)) == sorted(CASES)
    assert {(it.kind, it.rank) for it in found} == {(K.REMOVE, R.ANSWER)}
    assert found[0].why[0].startswith(f"“{POLICY}” is not used any more.")


def test_a_case_with_a_second_source_loses_only_the_one_that_is_gone(rules: Rules) -> None:
    rules.add_case(
        "both",
        "When does the office open, and who signs the list?",
        "At 7. Visitors sign it.",
        [(HANDBOOK, OFFICE), (POLICY, HOTELS)],
    )
    rules.delete(HANDBOOK)
    rules.cut()
    [found] = rules.open()
    assert (rules.names([found]), found.kind) == (["both"], K.CHANGE)
    assert found.why[-1] == "The case has other passages that are still the same."


def test_two_changes_of_one_case_are_shown_together(rules: Rules) -> None:
    rules.add_case(
        "both",
        "How long do I have, and what may a hotel cost?",
        "You file a claim within 30 days, and a hotel costs up to 120 euros a night.",
        [(POLICY, FILING), (HANDBOOK, OFFICE), (POLICY, HOTELS)],
    )
    rules.write(POLICY, [FILING.replace("30", "45"), TRAINS, HOTELS.replace("120", "140")])
    rules.cut()
    found = {rules.names([it])[0]: it for it in rules.open()}
    assert sorted(found) == ["both", "deadline", "hotel"]
    both = found["both"]
    assert [it.page for it in both.passages] == [1, 3]
    assert both.draft is not None
    assert both.draft.reference == (
        "You file a claim within 45 days, and a hotel costs up to 140 euros a night."
    )
    take(rules, both)
    apply(rules)
    assert [it.text for it in rules.case("both").passages] == [
        FILING.replace("30", "45"),
        OFFICE,
        HOTELS.replace("120", "140"),
    ]


def test_a_second_change_is_added_to_the_open_suggestion(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [first] = rules.open()
    rules.change("30 days", "60 days")
    [second] = rules.open()
    assert second.id == first.id
    assert second.why == ("The answer says 30. The new text says 60.",)


def test_a_change_that_was_taken_back_takes_its_suggestion_with_it(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [first] = rules.open()
    rules.write(POLICY, [FILING, TRAINS, HOTELS])
    rules.cut()
    assert rules.open() == []
    assert rules.book.get(first.id).state is S.GONE
    with pytest.raises(SuggestionStateError, match="changed again"):
        take(rules, first, "By when?", "In time.")


def test_only_the_rule_of_the_case_is_marked(rules: Rules) -> None:
    """The same passage has another rule that changed too, and another case asks for that one."""
    filing = FILING.replace("30 days", "14 days").replace("ten years", "six years")
    rules.write(POLICY, [filing, TRAINS, HOTELS])
    rules.cut()
    marked = {rules.names([it])[0]: it.passages[0].new_sentences for it in rules.open()}
    assert marked == {
        "deadline": ("You must file a claim within 14 days of the trip.",),
        "receipts": ("Receipts are kept for six years.",),
    }


def test_a_new_rule_suggests_a_new_case(rules: Rules) -> None:
    dogs = "Dogs may travel with you for 25 euros a trip."
    rules.write(POLICY, [FILING, TRAINS, HOTELS, f"Animals\n\n{dogs}"])
    rules.cut()
    [found] = rules.open()
    assert (found.kind, found.case_key, found.question) == (K.ADD, None, None)
    assert found.passages[0].new_sentences == (dogs,)
    assert rules.look().new_rules == 1
    assert rules.look().to_decide == 0, "a refresh does not wait for it"
    with pytest.raises(DecisionNotValidError, match="no test case"):
        rules.book.decide(found.id, CaseDecision.REMOVE, actor=LOCAL_USER)
    take(rules, found, "What does a dog cost?", "25 euros a trip.")
    apply(rules)
    [added] = [
        it for it in rules.evaluation.sourced.values() if it.question and "dog" in it.question
    ]
    assert added.passages[0].page == 4
    assert rules.open() == [], "the rule has a case now"


def test_a_new_rule_is_found_when_the_cases_were_typed(rules: Rules) -> None:
    """Whoever types a case names the document, and not its version."""
    for name in rules.keys:
        case = rules.case(name)
        typed = [replace(it, document_version=None, chunk_id=None) for it in case.passages]
        rules.evaluation.sourced[case.key] = replace(case, passages=tuple(typed))
    dogs = "Dogs may travel with you for 25 euros a trip."
    new_hotels = HOTELS.replace("120", "150")
    rules.write(POLICY, [FILING, TRAINS, new_hotels, dogs])
    rules.cut()
    hotel, rule = rules.open()
    assert rules.names([hotel]) == ["hotel"]
    assert (rule.kind, rule.passages[0].new_sentences) == (K.ADD, (dogs,))


def test_a_new_rule_that_needs_no_case_is_not_suggested_again(rules: Rules) -> None:
    rules.write(POLICY, [FILING, TRAINS, HOTELS, "Bicycles can be taken along on every trip."])
    rules.cut()
    [found] = rules.open()
    rules.book.decide(found.id, CaseDecision.DECLINE, reason="Too rare.", actor=LOCAL_USER)
    rules.write(HANDBOOK, [OFFICE, "Lunch is at noon in the canteen on the first floor."])
    rules.cut()
    assert rules.open() == [], "no case rests on the handbook either"


# Personal data


def test_names_that_were_taken_out_are_never_shown(rules: Rules) -> None:
    named = "Ask Erika Beispiel for a parking space at least 3 days before."
    rules.write(POLICY, [FILING, TRAINS, HOTELS, named])
    rules.cut("Erika Beispiel")
    safe = named.replace("Erika Beispiel", "[PERSON 1]")
    rules.add_case(
        "parking", "When do I ask for a parking space?", "3 days before.", [(POLICY, safe)]
    )
    assert rules.open() == []
    rules.write(POLICY, [FILING, TRAINS, HOTELS, named.replace("3 days", "5 days")])
    rules.cut("Erika Beispiel")
    [found] = rules.open()
    assert rules.names([found]) == ["parking"]
    assert found.passages[0].new_sentences == (safe.replace("3 days", "5 days"),)
    assert found.draft is not None
    assert found.draft.reference == "5 days before."
    assert "Erika" not in repr(found)


# Decisions


def test_no_case_changes_without_a_decision(rules: Rules) -> None:
    before = dict(rules.evaluation.sourced)
    rules.write(POLICY, [FILING.replace("30", "45"), HOTELS.replace("120", "140")])
    rules.cut()
    assert len(rules.open()) == 3
    for _ in range(3):
        rules.world.clock.go(hours=2)
        rules.book.tick()
    assert rules.evaluation.sourced == before
    line = rules.world.projects.get_line(CLAIMS_LINE_ID)
    with pytest.raises(SuggestionStateError, match="no decision"):
        rules.book.apply(line, actor=LOCAL_USER)
    [deadline] = [it for it in rules.now() if rules.names([it]) == ["deadline"]]
    assert take(rules, deadline).state is S.ACCEPTED
    assert rules.evaluation.sourced == before, "a decision alone changes no test set"
    apply(rules)
    changed = {
        name for name, key in rules.keys.items() if rules.evaluation.sourced[key] != before[key]
    }
    assert changed == {"deadline"}


def test_a_decision_makes_a_new_version_of_the_test_set(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    before = rules.evaluation.test_sets[CLAIMS_TEST_SET_ID].version
    decided = take(rules, found, answer="You have 45 days after the trip.")
    assert (decided.state, decided.decided_by) == (S.ACCEPTED, "Local user")
    assert rules.look().to_apply == 1
    assert apply(rules) == before + 1
    case = rules.case("deadline")
    assert case.reference == "You have 45 days after the trip."
    assert case.passages[0].document_version == "2"
    [done] = rules.now()
    assert (done.state, done.test_set_version) == (S.APPLIED, before + 1)
    assert rules.open() == []
    actions = [it.action for it in rules.world.security.audit.entries]
    assert actions[-3:] == [
        "monitoring.test_cases_compared",
        "monitoring.test_case_decided",
        "monitoring.test_cases_changed",
    ]


def test_a_case_that_stays_as_it_is_is_not_suggested_again(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    rules.book.decide(found.id, CaseDecision.DECLINE, reason="A trick.", actor=LOCAL_USER)
    rules.world.clock.go(hours=3)
    rules.book.tick()
    assert [it.state for it in rules.now()] == [S.DECLINED]
    # The next change of the same rule is a new question.
    rules.change("30 days", "60 days")
    [again] = rules.open()
    assert again.id != found.id


def test_a_decision_can_be_taken_back_until_it_is_in_the_test_set(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    take(rules, found)
    with pytest.raises(SuggestionStateError, match="has decided"):
        take(rules, found)
    assert rules.book.decide_again(found.id, actor=LOCAL_USER).state is S.OPEN
    with pytest.raises(SuggestionStateError, match="Nobody has decided"):
        rules.book.decide_again(found.id, actor=LOCAL_USER)
    take(rules, found)
    apply(rules)
    with pytest.raises(SuggestionStateError, match="in the test set"):
        rules.book.decide_again(found.id, actor=LOCAL_USER)


def test_a_case_needs_a_question_and_an_answer(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    with pytest.raises(DecisionNotValidError, match="a question and an answer"):
        rules.book.decide(found.id, CaseDecision.TAKE, question="By when?", actor=LOCAL_USER)
    with pytest.raises(SuggestionNotFoundError):
        rules.book.get("nothing")


def test_a_case_that_somebody_changed_in_the_meantime_is_left_alone(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    take(rules, found)
    old = rules.case("deadline")
    rules.add_case("deadline", "By when?", "In 45 days.", [(POLICY, FILING.replace("30", "45"))])
    rules.evaluation.sourced.pop(old.key)
    with pytest.raises(SuggestionStateError, match="no decision fits any more"):
        apply(rules)
    assert rules.case("deadline").question == "By when?"


# Blind cases


def test_of_blind_cases_only_the_number_is_told(rules: Rules) -> None:
    rules.hide("deadline")
    rules.hide("train")
    rules.change("30 days", "45 days")
    assert rules.open() == []
    watch = rules.look()
    assert (watch.blind_cases, watch.to_decide) == (1, 0)
    case = rules.case("deadline")
    said = repr(watch) + repr(rules.world.events)
    said += repr([it.details for it in rules.world.security.audit.entries])
    assert case.id not in said
    assert case.key not in said
    # Somebody who may do this opens them. After that they are cases like all others.
    line = rules.world.projects.get_line(CLAIMS_LINE_ID)
    with pytest.raises(DecisionNotValidError, match="needs a reason"):
        rules.book.open_blind(line, reason=" ", actor=LOCAL_USER)
    assert rules.book.open_blind(line, reason="The rule changed.", actor=LOCAL_USER) == 1
    [found] = rules.open()
    assert rules.names([found]) == ["deadline"]
    assert rules.case("train").is_blind, "no other one is opened"
    assert rules.look().blind_cases == 0
    with pytest.raises(SuggestionStateError, match="No blind case"):
        rules.book.open_blind(line, reason="Again.", actor=LOCAL_USER)


def test_new_wording_does_not_count_for_a_blind_case(rules: Rules) -> None:
    rules.hide("deadline")
    rules.change(
        "You must file a claim within 30 days of the trip.",
        "A claim has to be filed no later than 30 days after the trip.",
    )
    assert rules.look().blind_cases == 0


# Documents that cannot be compared


def test_a_document_that_was_not_cut_yet_is_named(rules: Rules) -> None:
    rules.write(POLICY, [FILING.replace("30", "45"), TRAINS, HOTELS])
    watch = rules.look()
    assert (watch.not_compared, watch.to_decide) == ((POLICY,), 0)
    rules.cut()
    watch = rules.look()
    assert (watch.not_compared, watch.to_decide) == ((), 1)


def test_an_error_is_shown_and_not_taken_for_no_change(
    rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules.change("30 days", "45 days")
    with monkeypatch.context() as broken:
        broken.setattr(rules.evaluation, "cases_from", _fails)
        watch = rules.look()
        assert watch.problem == "The app had an error. The log has more."
    watch = rules.look()
    assert (watch.problem, watch.to_decide) == (None, 1)


def _fails(*_: object) -> None:
    raise RuntimeError


def test_a_look_without_a_change_reads_no_case_again(
    rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules.change("30 days", "45 days")
    rules.look()
    monkeypatch.setattr(rules.evaluation, "cases_from", _fails)
    assert rules.look().problem is None


# Drafts


def write_with(rules: Rules, answer: Callable[[GenerateRequest], object], *ids: str) -> None:
    rules.world.llm.answer = lambda request: json.dumps(answer(request))
    line = rules.world.projects.get_line(CLAIMS_LINE_ID)
    asked = rules.book.ask_model(line, ids, OPEN_TEACHER_ID, actor=LOCAL_USER)
    assert all(it.writing_with for it in asked)
    rules.book.tick()


def test_a_draft_of_a_model_is_marked_also_in_the_test_set(
    rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules.change("head of department", "chief financial officer")
    [found] = rules.open()
    assert found.draft is None, "the app cannot tell what the answer is now"
    text = {
        "is_answered": True,
        "question": found.question,
        "answer": "The chief financial officer.",
    }
    write_with(rules, lambda _: text, found.id)
    [call] = rules.world.llm.calls
    assert call.purpose.value == "judge_reporting", "nothing of this reaches training data"
    sent = json.loads(call.request.messages[-1].content)
    assert (sent["old_answer"], "chief financial officer" in sent["new_passage"]) == (
        found.reference,
        True,
    )
    drafted = rules.book.get(found.id)
    name = rules.world.catalogue.get_model(OPEN_TEACHER_ID).name
    assert drafted.draft is not None
    assert (drafted.draft.suggested_by, drafted.writing_with) == (name, None)
    assert drafted.state is S.OPEN, "a draft is no decision"
    seen: list[CaseChange] = []
    change = rules.evaluation.change_cases

    def listen(test_set_id: str, changes: Sequence[CaseChange], *, reason: str) -> TestSet:
        seen.extend(changes)
        return change(test_set_id, changes, reason=reason)

    monkeypatch.setattr(rules.evaluation, "change_cases", listen)
    take(rules, drafted)
    apply(rules)
    assert [it.written_by_model for it in seen] == [name]


def test_a_number_that_the_passage_does_not_have_is_pointed_out(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    text = {"is_answered": True, "question": "By when?", "answer": "In 45 days, or 60 abroad."}
    write_with(rules, lambda _: text, found.id)
    draft = rules.book.get(found.id).draft
    assert draft is not None
    assert draft.detail == "Not in the new passage: 60. Check this."


def test_a_model_that_finds_no_answer_writes_no_draft(rules: Rules) -> None:
    rules.change("head of department", "chief financial officer")
    [found] = rules.open()
    write_with(rules, lambda _: {"is_answered": False, "question": "", "answer": ""}, found.id)
    now = rules.book.get(found.id)
    assert (now.draft, now.writing_with) == (None, None)
    assert now.draft_problem == "The model found no answer in the new passage."


@pytest.mark.parametrize("model_id", [OPEN_TEACHER_ID, UNKNOWN_TERMS_ID])
def test_a_model_that_fails_says_why_and_is_not_asked_for_ever(rules: Rules, model_id: str) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()
    if model_id == OPEN_TEACHER_ID:
        rules.world.llm.next_results(ResultStatus.ERROR)
    line = rules.world.projects.get_line(CLAIMS_LINE_ID)
    rules.book.ask_model(line, [found.id], model_id, actor=LOCAL_USER)
    rules.book.tick()
    now = rules.book.get(found.id)
    assert now.writing_with is None
    assert now.draft_problem
    assert now.draft == found.draft, "the draft of the app stays"
    asked = len(rules.world.llm.calls)
    rules.book.tick()
    assert len(rules.world.llm.calls) == asked


def test_a_decision_while_the_model_writes_wins(rules: Rules) -> None:
    rules.change("30 days", "45 days")
    [found] = rules.open()

    def decide_meanwhile(_: GenerateRequest) -> object:
        take(rules, found)
        return {"is_answered": True, "question": "Another?", "answer": "Another."}

    write_with(rules, decide_meanwhile, found.id)
    now = rules.book.get(found.id)
    assert (now.state, now.new_reference) == (S.ACCEPTED, "Within 45 days of the trip.")


# The clockwork and the end of a line


def test_it_looks_by_itself_and_goes_with_its_line(rules: Rules) -> None:
    rules.book.tick()
    rules.change("30 days", "45 days")
    rules.book.tick()
    assert rules.now() == [], "not before an hour has passed"
    rules.world.clock.go(hours=1)
    rules.book.tick()
    assert rules.names(rules.now()) == ["deadline"]
    assert ("monitoring.test_cases", {"line_id": CLAIMS_LINE_ID}) in rules.world.events
    assert rules.world.service.count_for(CLAIMS_LINE_ID)["suggestions for test cases"] == 1
    rules.world.service.delete_line(CLAIMS_LINE_ID)
    assert rules.now() == []
