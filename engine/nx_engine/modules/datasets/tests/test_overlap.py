"""The overlap check between training and test data (E11.8)."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest
from nx_engine.contracts.datasets import (
    DatasetsError,
    OverlapCause,
    OverlapOpenError,
    Split,
    TestCase,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.modules.datasets.service import LeftOut
from nx_engine.modules.datasets.similar import (
    NEAR_COPY,
    Finder,
    Marks,
    numbers_key,
    same_question,
    similarity,
    sketch,
    text_key,
    to_bytes,
    words_mark,
)
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, passage

QUESTION = "How long does the branch have to decide on a water damage claim?"
NEAR = "How long does the branch have to decide on the water damage claim?"


def draft(world: World, line_id: str | None = LINE) -> str:
    return world.service.create_draft(name="Sample", project_id=PROJECT, line_id=line_id).id


PLANTED = {
    OverlapCause.SAME_TEXT: (
        chat(QUESTION),
        chat("  how long DOES the branch have to decide on a water-damage claim", split=Split.TEST),
    ),
    OverlapCause.NEAR_COPY: (chat(QUESTION), chat(NEAR, split=Split.TEST)),
    OverlapCause.SAME_PASSAGE: (
        chat("Who decides?", citations=(passage("a", "p1"),)),
        chat("What is the limit?", split=Split.TEST, citations=(passage("a", "p1"),)),
    ),
    OverlapCause.SAME_DOCUMENT: (
        chat("Who decides?", citations=(passage("a", "p1"),)),
        chat("What is the limit?", split=Split.TEST, citations=(passage("a", "p2"),)),
    ),
}


@pytest.mark.parametrize("cause", PLANTED)
def test_a_planted_overlap_of_each_kind_is_found(world: World, cause: OverlapCause) -> None:
    version_id = draft(world)
    world.service.add_rows(
        version_id,
        [chat(f"Unrelated {w}?") for w in ("apples", "trains", "music")]
        + [chat(f"Another {w}?", split=Split.TEST) for w in ("bridge", "window")]
        + list(PLANTED[cause]),
    )
    # The check ran by itself after the rows were added.
    status = world.service.overlaps.status(version_id)
    assert (status.found, status.open, status.out_of_date) == (1, 1, False)
    (entry,) = world.service.overlaps.list(version_id)
    assert entry.cause is cause
    assert entry.explanation
    assert entry.row is not None and entry.test_row is not None
    assert entry.row.messages == PLANTED[cause][0].messages
    assert entry.test_row.messages == PLANTED[cause][1].messages


def test_questions_with_other_numbers_are_not_copies(world: World) -> None:
    version_id = draft(world)
    text = "Who approves a water damage claim of more than {} euros in the branch?"
    assert similarity(text.format("1,000"), text.format("5,000")) > NEAR_COPY
    world.service.add_rows(
        version_id, [chat(text.format("1,000")), chat(text.format("5,000"), split=Split.TEST)]
    )
    assert world.service.overlaps.status(version_id).found == 0


def test_the_answer_of_a_longer_talk_does_not_hide_the_question(world: World) -> None:
    """One question in a talk with several turns is compared too."""
    version_id = draft(world)
    first = chat("Hello, I have a question about my claim.", "Of course.")
    talk = replace(first, messages=first.messages + chat(QUESTION).messages)
    world.service.add_rows(version_id, [talk, chat(QUESTION, split=Split.TEST)])
    (entry,) = world.service.overlaps.list(version_id)
    assert entry.cause is OverlapCause.SAME_TEXT


# Freezing and training


def test_an_overlap_blocks_freezing_until_it_is_gone(world: World) -> None:
    version_id = draft(world)
    world.service.add_rows(version_id, [chat(QUESTION), chat(QUESTION, split=Split.TEST)])
    with pytest.raises(VersionNotReadyError, match="1 overlap") as error:
        world.service.freeze(version_id)
    assert "overlap report" in error.value.next_step
    first = next(iter(world.service.iter_rows(version_id)))
    world.service.leave_out(version_id, [first.row_id], LeftOut.BY_USER)
    assert world.service.freeze(version_id).state is VersionState.FROZEN


def test_an_overlap_is_kept_only_with_a_reason(world: World) -> None:
    version_id = draft(world)
    world.service.add_rows(version_id, [chat(QUESTION), chat(QUESTION, split=Split.TEST)])
    with pytest.raises(DatasetsError, match="needs a reason"):
        world.service.overlaps.keep(version_id, "  ")
    assert world.service.overlaps.keep(version_id, "Fixed wording that everyone uses.") == 1

    version = world.service.freeze(version_id)
    assert version.accepted_overlaps == ("Fixed wording that everyone uses.",)
    assert world.service.require_trainable(version_id) == version
    (entry,) = world.service.overlaps.list(version_id)
    assert (entry.kept_reason, entry.kept_by) == (
        "Fixed wording that everyone uses.",
        "Local user",
    )
    assert "datasets.overlap_kept" in world.audit.actions()


def test_a_decision_ends_when_the_text_changes(world: World) -> None:
    version_id = draft(world)
    world.service.add_rows(version_id, [chat(QUESTION), chat(QUESTION, split=Split.TEST)])
    world.service.overlaps.keep(version_id, "Fixed wording.")
    row = next(iter(world.service.iter_rows(version_id)))
    world.service.edit_row(version_id, row.row_id, messages=chat(QUESTION, "Other.").messages)
    assert world.service.overlaps.status(version_id).open == 1


def test_a_decision_can_be_taken_back(world: World) -> None:
    version_id = draft(world)
    world.service.add_rows(version_id, [chat(QUESTION), chat(QUESTION, split=Split.TEST)])
    world.service.overlaps.keep(version_id, "Fixed wording.", [1])
    assert world.service.overlaps.take_back(version_id) == 1
    assert world.service.overlaps.status(version_id).open == 1


# Test sets of the evaluation module


def test_a_test_set_is_checked_against_all_training_data_of_the_line(world: World) -> None:
    first, second, elsewhere = draft(world), draft(world), draft(world, line_id=None)
    world.service.add_rows(first, [chat(QUESTION), chat("Who?", citations=(passage("a", "p"),))])
    world.service.freeze(first)
    world.service.add_rows(second, [chat("What is covered in winter?")])
    world.service.add_rows(elsewhere, [chat("Another line?")])
    report = world.service.check_overlap(
        LINE,
        [
            TestCase(case_id="text", question=QUESTION.upper()),
            TestCase(case_id="near", question=NEAR),
            TestCase(
                case_id="passage", question="Why?", chunk_digests=(passage("a", "p").chunk_digest,)
            ),
            TestCase(case_id="second", question="What is covered in winter?"),
            TestCase(case_id="other line", question="Another line?"),
        ],
    )
    assert {(o.case_id, o.cause, o.version_id) for o in report.overlaps} == {
        ("text", OverlapCause.SAME_TEXT, first),
        ("near", OverlapCause.NEAR_COPY, first),
        ("passage", OverlapCause.SAME_PASSAGE, first),
        ("second", OverlapCause.SAME_TEXT, second),
    }
    assert (report.cases_checked, report.rows_checked) == (5, 3)


def test_a_new_test_set_blocks_training_on_a_frozen_version(world: World) -> None:
    version_id = draft(world)
    world.service.add_rows(version_id, [chat(QUESTION)])
    world.service.freeze(version_id)
    assert world.service.require_trainable(version_id).id == version_id

    case = TestCase(case_id="c1", question=QUESTION)
    world.service.check_overlap(LINE, [case], test_set_id="t1")
    assert world.service.overlaps.status(version_id).out_of_date
    with pytest.raises(OverlapOpenError):
        world.service.require_trainable(version_id)
    (entry,) = world.service.overlaps.list(version_id)
    assert (entry.test_set_id, entry.case_id, entry.test_row) == ("t1", "c1", None)

    # The same test set without the case, and then no test set at all.
    world.service.check_overlap(LINE, [TestCase(case_id="c2", question="New?")], test_set_id="t1")
    world.service.require_trainable(version_id)
    world.service.check_overlap(LINE, [case], test_set_id="t1")
    world.service.forget_test_set("t1")
    world.service.require_trainable(version_id)


def test_a_dataset_change_is_checked_against_the_known_test_sets(world: World) -> None:
    world.service.check_overlap(LINE, [TestCase(case_id="c1", question=QUESTION)], test_set_id="t1")
    version_id = draft(world)
    world.service.add_rows(version_id, [chat("Something else?")])
    assert world.service.overlaps.status(version_id).found == 0
    world.service.add_rows(version_id, [chat(NEAR)])
    status = world.service.overlaps.status(version_id)
    assert (status.found, status.cases_checked) == (1, 1)


def test_a_draft_is_never_trained_on(world: World) -> None:
    version_id = draft(world)
    world.service.add_rows(version_id, [chat()])
    with pytest.raises(VersionNotReadyError):
        world.service.require_trainable(version_id)


# The marks


@pytest.mark.parametrize(
    ("other", "same"),
    [
        ("How long does a branch have to decide on water damage claims?", True),
        ("Please, how long does the branch have to decide on a water damage claim?", True),
        ("How long does the branch have to decide on a fire damage claim?", False),
        ("How long does the branch have to settle a water damage claim?", False),
    ],
)
def test_a_replaced_word_makes_another_question(other: str, same: bool) -> None:
    assert same_question(words_mark(QUESTION), words_mark(other)) is same


def test_marks_ignore_case_spaces_and_punctuation() -> None:
    assert text_key("What's  the LIMIT?") == text_key("what s the limit")
    assert text_key("Ｗｈａｔ") == text_key("what")
    assert text_key("上限は？") != text_key("期限は？")


def test_marks_do_not_change_between_releases() -> None:
    """Stored marks are compared with new ones, so they have to stay the same."""
    assert text_key("Sample question").hex() == "5889560784a1cd6a3998a29791350284"
    assert sketch(["Sample question"])[0][:4].tolist() == [58609, 48018, 17912, 23760]


def _marks(questions: list[str]) -> Marks:
    return Marks.of(
        [to_bytes(row) for row in sketch(questions)],
        [numbers_key(q) for q in questions],
        [words_mark(q) for q in questions],
    )


def test_many_questions_of_one_pattern_do_not_fill_the_memory() -> None:
    """Every two of these share most of their characters, and none is a copy of another."""
    numbered = _marks([f"What is the limit of sample policy number {i}?" for i in range(3000)])
    finder = Finder(numbered)
    assert [pair for pair in finder.near(numbered, most=100_000) if pair[0] != pair[1]] == []
    assert finder.complete

    names = [f"{a}{b}{c}ex" for a in "bdfgk" for b in "aeiou" for c in "lmnrstvwxz"]
    named = _marks([f"What does the sample policy say about {n} damage?" for n in names])
    finder = Finder(named)
    wrong = [pair for pair in finder.near(named, step=1000) if pair[0] < pair[1]]
    # A word has one byte, so about one pair in 256 is taken for a copy.
    assert len(wrong) < 0.01 * len(names) * len(names) / 2
    assert finder.complete
    # With too little room it stops and says so.
    small = Finder(named)
    assert len(list(small.near(named, most=300, step=100))) <= len(names)
    assert not small.complete


def test_a_large_draft_is_checked_in_the_background(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.modules.datasets.service.CHECK_AT_ONCE", 1)
    service = world.service
    large = draft(world)
    service.add_rows(large, [chat("Who pays?"), chat("Who files a claim?", split=Split.TEST)])
    first = next(service.iter_rows(large))
    for question in ("Who decides?", "Who files a claim?"):
        service.edit_row(large, first.row_id, messages=chat(question).messages)
    for _ in range(200):
        if not service.overlaps.status(large).out_of_date:
            break
        time.sleep(0.02)
    assert service.overlaps.status(large).open == 1
    with pytest.raises(VersionNotReadyError):
        service.freeze(large)
