"""What changed between two texts, and whether it matters to a question and its answer."""

from __future__ import annotations

import pytest

from nx_engine.modules.monitoring.wording import (
    Difference,
    Effect,
    Judged,
    Wording,
    is_more_than_wording,
    judge,
    numbers_not_in,
    put_in,
    sentences,
)

RULE = "You must file a claim within 30 days of the trip."
OTHER = "A claim above EUR 5,000 needs the approval of the head of department."
OLD = f"1. Claims\n{RULE} {OTHER}\n\n- Hotels cost up to 120 euros a night.\n- Ask first."
DEADLINE = ("By when must I file a claim?", "Within 30 days of the trip.")
APPROVAL = ("Who approves a claim of 6,000 euros?", "The head of department.")


def compared(new: str, case: tuple[str, str], *, old: str = OLD, passage: str = "") -> Judged:
    passage = passage or f"{RULE} {OTHER}"
    difference = Difference(Wording(old), Wording(new))
    return judge(*case, passage, difference.of(passage))


@pytest.mark.parametrize(
    ("new", "effect", "why"),
    [
        (RULE.replace("30", "45"), Effect.ANSWER, "The answer says 30. The new text says 45."),
        (RULE.replace("30", "thirty"), Effect.WORDING, None),
        (
            RULE.replace("days", "working days"),
            Effect.ANSWER,
            "“30 days” is now “30 working days”.",
        ),
        (
            RULE.replace("must", "may"),
            Effect.ANSWER,
            "What people must do is now what they may do, or the other way round.",
        ),
        (
            RULE.replace("must", "must not"),
            Effect.ANSWER,
            "A word such as “not” or “except” came in or went away.",
        ),
        ("A claim has to be filed no later than 30 days after the trip.", Effect.WORDING, None),
        (
            "A claim can be filed at any time.",
            Effect.ANSWER,
            "The answer says 30. The new text does not.",
        ),
        ("", Effect.GONE, f"This is not in the document any more: “{RULE}”"),
        (RULE, Effect.NONE, None),
    ],
)
def test_what_a_change_means(new: str, effect: Effect, why: str | None) -> None:
    text = OLD.replace(RULE, new)
    judged = compared(text, DEADLINE)
    assert (judged.effect, judged.why[0] if judged.why else None) == (effect, why)
    assert compared(text, APPROVAL).effect is Effect.NONE, "its own sentence is as it was"


def test_a_name_in_the_answer_that_is_not_in_the_new_text() -> None:
    new = OLD.replace("head of department", "chief financial officer")
    judged = compared(new, APPROVAL)
    assert (judged.effect, judged.why) == (
        Effect.CHECK,
        ("“head” and “department” stand in the answer, and not in the new text.",),
    )
    assert compared(new, DEADLINE).effect is Effect.NONE


def test_a_number_that_only_the_question_names() -> None:
    case = ("Who approves claims above 5,000 euros?", "The head of department.")
    judged = compared(OLD.replace("5,000", "7,500"), case)
    assert judged.why == ("The question says 5,000. The new text says 7,500.",)
    assert put_in(case[0], judged.swaps) == "Who approves claims above 7,500 euros?"


def test_a_number_that_the_case_does_not_name_is_still_looked_at() -> None:
    judged = compared(OLD.replace("5,000", "7,500"), APPROVAL)
    assert (judged.effect, judged.why) == (
        Effect.CHECK,
        ("A number behind the answer changed: 5,000 before, 7,500 now.",),
    )


def test_a_rule_that_only_moved_is_no_change() -> None:
    moved = f"1. Hotels\n- Hotels cost up to 120 euros a night.\n\n2. Claims\n{OTHER}\n{RULE}"
    difference = Difference(Wording(OLD), Wording(moved))
    assert difference.of(f"{RULE} {OTHER}") == []


def test_a_longer_number_is_not_the_same_number() -> None:
    old, new = "Limit | 5,000\nRate | 10", "Limit | 5,000,000\nRate | 10"
    assert [it.new for it in Difference(Wording(old), Wording(new)).of(old)] == [
        ("Limit | 5,000,000",)
    ]


def test_two_sentences_that_became_one() -> None:
    joined = f"{RULE[:-1]}, and a claim above EUR 5,000 needs the approval of the department head."
    [approval] = Difference(Wording(OLD), Wording(joined)).of(f"{RULE} {OTHER}")
    assert (approval.old, approval.new) == ((OTHER,), (joined,)), "the first one is all there"
    assert compared(joined, DEADLINE).effect is Effect.NONE
    assert compared(joined, APPROVAL).effect is Effect.WORDING


def test_only_a_rule_that_is_new_counts_as_added() -> None:
    new = f"{OLD.replace('30', '45')}\n\nDogs may not stay in the office."
    assert Difference(Wording(OLD), Wording(new)).added == ("Dogs may not stay in the office.",)


def test_what_a_person_typed_in_their_own_words_is_not_a_change() -> None:
    difference = Difference(Wording(OLD), Wording(OLD.replace("120", "130")))
    assert difference.of("Zebras graze quietly near rivers.") == []


def test_a_question_in_another_language_counts_every_sentence() -> None:
    case = ("Bis wann reiche ich etwas ein?", "Sofort.")
    assert compared(OLD.replace("5,000", "7,500"), case).effect is Effect.CHECK


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Der Antrag muss innerhalb von 14 Tagen vorliegen.", "…innerhalb von 21 Tagen vorliegen."),
        (
            "Das Fahrzeug darf privat genutzt werden.",
            "Das Fahrzeug darf nicht privat genutzt werden.",
        ),
        ("Der Zuschuss beträgt mindestens 50 Euro.", "Der Zuschuss beträgt höchstens 50 Euro."),
    ],
)
def test_german_rules(old: str, new: str) -> None:
    new = new.replace("…", "Der Antrag muss ")
    case = (f"Was gilt? {old}", old)
    assert compared(new, case, old=old, passage=old).effect is Effect.ANSWER


def test_new_wording_alone_is_not_enough_for_a_blind_case() -> None:
    def changes(new: str) -> bool:
        return is_more_than_wording(Difference(Wording(RULE), Wording(new)).of(RULE))

    assert not changes("A claim has to be filed no later than 30 days after the trip.")
    assert changes(RULE.replace("30", "45"))
    assert changes("Dogs may not stay in the office.")


def test_headings_points_and_tables_are_pieces_of_their_own() -> None:
    text = "2. Claims\nYou file it in time. Then wait.\n\n- One\n- Two\n\nA | 1\nB | 2"
    assert sentences(text) == [
        "2. Claims",
        "You file it in time.",
        "Then wait.",
        "- One",
        "- Two",
        "A | 1",
        "B | 2",
    ]


def test_numbers_are_put_in_as_the_new_text_writes_them() -> None:
    assert put_in("Within 30 days, not 300. That is 30%.", {"30": "45"}) == (
        "Within 45 days, not 300. That is 45%."
    )
    assert numbers_not_in("Within 45 days and 7 hours.", "It is 45 days.") == ["7"]
