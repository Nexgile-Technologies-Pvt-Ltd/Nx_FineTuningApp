"""The rules that decide which answers of the teacher are used (DST-5)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.llm import GenerateResult, Provenance, ResultStatus, Usage
from nx_engine.modules.distill.filters import WhyRejected, judge, loops, refusal_in, same_answer

PLANTED = json.loads(
    (Path(__file__).parents[5] / "fixtures" / "distill" / "teacher-answers.json").read_text(
        encoding="utf-8"
    )
)


def result(text: str, status: ResultStatus = ResultStatus.COMPLETE) -> GenerateResult:
    return GenerateResult(
        status=status,
        text=text,
        provenance=Provenance(
            model_id="sample",
            model_version="1",
            provider="Sample",
            terms_name=None,
            terms_version=None,
            terms_read_on=None,
            purpose=Purpose.TEACHER,
        ),
        usage=Usage(),
    )


def test_each_planted_answer_gets_its_reason() -> None:
    """All but the support of a passage, which `datasets` checks."""
    for prompt in PLANTED["prompts"]:
        kept: list[str] = []
        for one in prompt["answers"]:
            found = judge(
                result(one["text"], ResultStatus(one.get("status", "complete"))),
                earlier=kept,
                passage_is_hidden=prompt["cites_a_passage"],
            )
            wanted = None if one["why"] == "not_supported" else one["why"]
            assert (found.why if found else None) == wanted, one["text"]
            if found is None:
                kept.append(one["text"])


@pytest.mark.parametrize(
    "text",
    [
        "I'm sorry, but I can't assist with that.",
        "I’m unable to answer this question based on what you gave me.",
        "As an AI language model, I do not have opinions.",
        "I don't have enough information to answer.",
        "Dabei kann ich leider nicht helfen.",
        "Ich kann Ihre Frage leider nicht beantworten.",
        "En tant qu'intelligence artificielle, je ne donne pas d'avis.",
        "Je ne peux pas répondre à cette question.",
        "Como modelo de lenguaje, no tengo acceso a eso.",
        "Non posso rispondere a questa domanda.",
        "Não posso ajudar com isso.",
        "Daar kan ik niets over zeggen. Als AI heb ik geen mening.",
    ],
)
def test_refusals_in_seven_languages(text: str) -> None:
    assert refusal_in(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "I'm sorry, but we cannot refund a trip after its first day.",
        "You cannot help a customer without the number of the booking.",
        "As an AI-Act officer you keep the list of all systems.",
        "Als KI-Beauftragte führen Sie die Liste aller Systeme.",
        "The document must be signed. The contract does not include the garage.",
        "We are not able to change the date after the trip has begun.",
        "Como iate clube, a empresa paga a taxa.",
    ],
)
def test_ordinary_answers_that_sound_alike(text: str) -> None:
    assert refusal_in(text, passage_is_hidden=True) is None


def test_the_passage_is_only_a_topic_when_the_student_sees_it() -> None:
    text = "The passage does not mention an exception."
    assert refusal_in(text) is None
    assert refusal_in(text, passage_is_hidden=True) is not None


def test_loops_and_lists() -> None:
    assert loops("Done. " + "and then we check it again, " * 5)
    assert loops("\n".join(["- Call the customer back"] * 5))
    assert not loops(
        "| Kind | Days |\n|------|------|------|------|------|------|------|\n| 1 | 2 |"
    )
    assert not loops("\n".join(f"- Call customer number {n} back" for n in range(40)))
    assert not loops("Yes, yes, yes, yes, yes, yes!")


def test_a_long_text_is_looked_at_quickly() -> None:
    text = " ".join(f"word{n % 977} of {n % 31}" for n in range(20_000))
    began = time.perf_counter()
    assert not loops(text)
    assert time.perf_counter() - began < 3


def test_same_answers_and_almost_the_same() -> None:
    long = "The team in Leeds checks each claim within five days and then writes to the customer"
    assert same_answer("Yes, within 5 days.", "yes,  within 5 days")
    assert same_answer(long + " by post.", long + " by post again.")
    assert not same_answer("Within 5 days.", "Within 6 days.")
    assert not same_answer(long, "The customer writes to the team in Leeds first.")


def test_an_answer_much_longer_than_those_of_experts() -> None:
    text = " ".join(f"word {number}" for number in range(100, 135))
    found = judge(result(text), longest=100)
    assert found is not None
    assert found.why is WhyRejected.TOO_LONG
    assert found.detail == "It has 314 characters. The expert rows allow 100."
    assert judge(result(text), longest=314) is None


def test_reasoning_that_is_left_in_the_text() -> None:
    """The client takes it out. This is the last look, so that it never happens by accident."""
    found = judge(result("Fine. </think> The answer is 5 days."))
    assert found is not None
    assert found.why is WhyRejected.REASONING_LEFT


def test_every_status_of_a_call_has_a_reason() -> None:
    reasons: dict[ResultStatus, Any] = {
        status: judge(result("Text.", status)) for status in ResultStatus
    }
    assert reasons.pop(ResultStatus.COMPLETE) is None
    assert {status: found.why for status, found in reasons.items()} == {
        ResultStatus.CUT: WhyRejected.CUT,
        ResultStatus.REFUSED: WhyRejected.REFUSED,
        ResultStatus.EMPTY: WhyRejected.NO_ANSWER,
        ResultStatus.INVALID: WhyRejected.NO_ANSWER,
        ResultStatus.ERROR: WhyRejected.NO_ANSWER,
        ResultStatus.CANCELLED: WhyRejected.NO_ANSWER,
    }
