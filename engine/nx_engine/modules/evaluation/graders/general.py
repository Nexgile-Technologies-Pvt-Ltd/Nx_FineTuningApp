"""The grader "general": did the model keep a general skill (EVL-12)?

Each case says what is right: a number, one option of several, or rules for the text. Fixed
rules read the answer, so it works without a second model and gives the same result every time.

Tuning often changes the form of the answers, for example to JSON. For a number and an option
the content alone decides, and the grade notes that the form was another one. For the rules
of a text the form is what the question asks for, so there it decides.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import ClassVar

from nx_engine.modules.evaluation.cases import GENERAL_CHECKS, CaseText, Expect, TextRule
from nx_engine.modules.evaluation.graders import text_rules
from nx_engine.modules.evaluation.graders.base import (
    Grade,
    GraderInput,
    GraderKind,
    Setting,
    error,
    failed,
    passed,
)
from nx_engine.modules.evaluation.graders.numbers import REGIONS, find_numbers

OTHER_FORM = "other_form"
"""In the details of a grade: the content is right, and the form is not what was asked for."""
_AND_OTHER_FORM = " It is not in the form that the question asks for, which does not count here."

_OPTION = re.compile(r"^[ \t]*\(?([A-Z])[).][ \t]+(\S.*?)[ \t]*$", re.MULTILINE)
_LETTER_FIRST = re.compile(r"\W*([A-Z])(?:[).:]+(?=\s|$|\W)|\W*$)")
_LETTER_NAMED = re.compile(
    r"\b(?:answer|option|choice|antwort|lösung|réponse|respuesta)\b[\"']?\s*"
    r"(?:is|are|ist|est|es|:|=)*[\s\"'*_(:\[]*([A-Z])(?=[)\]\"'*_.,;:!\s]*(?:$|\n|[)\]\"'*_.,;:!]))",
    re.IGNORECASE,
)
_IN_BRACKETS = re.compile(r"\(([A-Z])\)")
_RESULT_NAMED = re.compile(
    r"(?:\b(?:final answer|answer|result|total|antwort|ergebnis|réponse|respuesta)\b|####)", re.I
)
_ASKED_FORM = re.compile(r"^\W*answer\s*:\W*[-+]?[\d.,]+\D{0,20}$", re.IGNORECASE)


class GeneralGrader:
    about: ClassVar = GraderKind(
        kind="general",
        label="General skills check",
        use_for="Sets of general skills. Each case says which number or option is right, or "
        "which rules the text of the answer has to follow.",
        settings=(
            Setting(
                name="region",
                label="How numbers are written",
                default="en",
                kind="choice",
                choices={name: region.label for name, region in REGIONS.items()},
                help="“1.000” is one in English and one thousand in German.",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object]) -> None:
        self._region = str(self.about.read(settings)["region"])

    def grade(self, item: GraderInput) -> Grade:
        check = item.check
        if check is None:
            return error(
                "This case does not say what is right. Use this grader in a set of general skills."
            )
        if not item.answer.strip():
            return failed("The model gave no answer.")
        match check.expect:
            case Expect.RULES:
                return _follows(item.answer, check.rules)
            case Expect.CHOICE:
                return _choice(item.answer, check.say, options(item.question))
            case Expect.NUMBER:
                return self._number(item.answer, check.say)
            case _:
                return error("This case is about safety. Use the safety check for it.")

    def _number(self, answer: str, right: Sequence[str]) -> Grade:
        wanted = _decimal(right[0]) if right else None
        if wanted is None:
            return error("This case has no number to compare with.")
        found = self.number(answer)
        if found is None:
            return failed("The answer holds no number that can be read.")
        if found != wanted:
            return failed(f"The answer comes to {_plain(found)}, and {_plain(wanted)} is right.")
        lines = [line for line in answer.splitlines() if line.strip()]
        return _right(_plain(wanted), in_form=_ASKED_FORM.match(lines[-1]) is not None)

    def number(self, answer: str) -> Decimal | None:
        """The one that the answer ends up with: behind a word such as "Answer", or the last."""
        for named in reversed(list(_RESULT_NAMED.finditer(answer))):
            line = answer[named.end() :].partition("\n")[0]
            found = [n for n in find_numbers(line.rpartition("=")[2], self._region)]
            if found:
                return found[0].value
        found = find_numbers(answer, self._region)
        return found[-1].value if found else None


def case_problem(text: CaseText) -> str | None:
    """Why this grader could never decide about a case. It follows the words "Case 3"."""
    check = text.check
    if check is None or check.expect not in GENERAL_CHECKS:
        return "does not say which number or option is right, or which rules the answer follows."
    if check.expect is Expect.RULES:
        wrong = [found for rule in check.rules if (found := text_rules.problem(rule))]
        return wrong[0] if wrong else None if check.rules else "has no rules for the answer."
    if not check.say:
        return "does not name the right answer."
    right = check.say[0]
    if check.expect is Expect.CHOICE and _letter_of(right) not in options(text.question):
        return (
            f"names the option “{right}”, which its question does not have. Write each option on "
            "a line of its own, such as “(A) Monday”."
        )
    if check.expect is Expect.NUMBER and _decimal(right) is None:
        return f"has “{right}” as its right answer, and that is not a number."
    return None


def options(question: str) -> dict[str, str]:
    """The letters and texts of the options in a question."""
    return {found[1]: found[2] for found in _OPTION.finditer(question)}


def _choice(answer: str, right: Sequence[str], given: Mapping[str, str]) -> Grade:
    if not right:
        return error("This case does not name the right option.")
    wanted = _letter_of(right[0])
    letter, in_form = _letter(answer, given)
    if letter is None:
        return failed(f"The answer names no single option, and ({wanted}) is right.")
    if letter != wanted:
        return failed(f"The answer picks ({letter}), and ({wanted}) is right.")
    return _right(f"({wanted})", in_form=in_form)


def _letter(answer: str, given: Mapping[str, str]) -> tuple[str | None, bool]:
    """The option that the answer picks, and whether it does so in the form that was asked."""
    text = answer.strip()
    named = [found[1].upper() for found in _LETTER_NAMED.finditer(text)]
    if letters := [letter for letter in named if letter in given]:
        return letters[-1], False
    in_brackets = {letter for letter in _IN_BRACKETS.findall(text) if letter in given}
    first = _LETTER_FIRST.match(text)
    if first and first[1] in given and in_brackets <= {first[1]}:
        return first[1], True
    if len(in_brackets) == 1:
        return in_brackets.pop(), False
    # No letter at all, but the words of one option.
    plain = _words(text)
    matching = {
        letter: words for letter, option in given.items() if (words := _words(option)) in plain
    }
    longest = {
        letter
        for letter, words in matching.items()
        if not any(words != other and words in other for other in matching.values())
    }
    return (longest.pop(), False) if len(longest) == 1 else (None, False)


def _follows(answer: str, rules: Sequence[TextRule]) -> Grade:
    if not rules:
        return error("This case has no rules to check.")
    wrong = [found for rule in rules if (found := text_rules.broken(rule, answer.strip()))]
    if wrong:
        return failed(" ".join(wrong))
    if len(rules) == 1:
        return passed("The answer follows the rule of the question.")
    return passed(f"The answer follows all {len(rules)} rules of the question.")


def _right(what: str, *, in_form: bool) -> Grade:
    if in_form:
        return passed(f"Right: {what}.", details={OTHER_FORM: False})
    return passed(f"Right: {what}.{_AND_OTHER_FORM}", details={OTHER_FORM: True})


def _letter_of(text: str) -> str:
    return text.strip("() ").upper()


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"\w+", text.casefold())) + " "


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "").strip())
    except InvalidOperation:
        return None


def _plain(value: Decimal) -> str:
    return f"{value.normalize():f}"
