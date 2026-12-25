"""The graders "exact" and "pattern"."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import ClassVar

from nx_engine.modules.evaluation.graders.base import (
    NO_REFERENCE,
    Grade,
    GraderInput,
    GraderKind,
    GraderSettingsError,
    Setting,
    error,
    failed,
    passed,
    shorten,
)
from nx_engine.modules.evaluation.graders.sandbox import Sandbox, SandboxError

REFERENCE_FIELD = "{reference}"


class ExactGrader:
    about: ClassVar = GraderKind(
        kind="exact",
        label="Same text",
        use_for="Short, fixed answers, such as a category or yes and no.",
        settings=(
            Setting(
                name="ignore_case",
                label="Ignore upper and lower case",
                default=True,
                kind="switch",
            ),
            Setting(
                name="ignore_punctuation",
                label="Ignore punctuation",
                default=False,
                kind="switch",
                help="Then “Yes.” and “Yes” are the same.",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object]) -> None:
        values = self.about.read(settings)
        self._ignore_case = bool(values["ignore_case"])
        self._ignore_punctuation = bool(values["ignore_punctuation"])

    def _prepare(self, text: str) -> str:
        text = unicodedata.normalize("NFC", text)
        if self._ignore_case:
            text = text.casefold()
        if self._ignore_punctuation:
            text = "".join(" " if unicodedata.category(c)[0] == "P" else c for c in text)
        return " ".join(text.split())

    def grade(self, item: GraderInput) -> Grade:
        if not item.reference:
            return error(NO_REFERENCE)
        answer, reference = self._prepare(item.answer), self._prepare(item.reference)
        if answer == reference:
            return passed("The answer is the same text as the right answer.")
        if not answer:
            return failed("The answer is empty.")
        if reference and re.search(rf"(?<!\w){re.escape(reference)}(?!\w)", answer):
            return failed(
                "The answer contains the right answer, but it says more than that.",
                suggestion="If longer answers are fine, use the grader “Pattern” with "
                f"{REFERENCE_FIELD}, or “AI judge” for free text.",
            )
        return failed(
            f"The answer is “{shorten(item.answer)}”, and “{shorten(item.reference)}” is right."
        )


class PatternGrader:
    about: ClassVar = GraderKind(
        kind="pattern",
        label="Pattern",
        use_for="Answers that have to contain, or must not contain, a certain text or form.",
        settings=(
            Setting(
                name="pattern",
                label="Pattern (regular expression)",
                default=REFERENCE_FIELD,
                help=f"{REFERENCE_FIELD} stands for the right answer of the case.",
            ),
            Setting(
                name="must",
                label="The answer has to",
                default="contain",
                kind="choice",
                choices={
                    "contain": "contain it",
                    "match": "match it from start to end",
                    "avoid": "not contain it",
                },
            ),
            Setting(
                name="ignore_case",
                label="Ignore upper and lower case",
                default=True,
                kind="switch",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object], sandbox: Sandbox) -> None:
        values = self.about.read(settings)
        self._pattern = str(values["pattern"])
        self._must = str(values["must"])
        self._ignore_case = bool(values["ignore_case"])
        self._sandbox = sandbox
        try:
            self._find(self._fill("x"), "")
        except SandboxError:
            raise GraderSettingsError("This is not a valid regular expression.") from None

    def _fill(self, reference: str) -> str:
        return self._pattern.replace(REFERENCE_FIELD, rf"(?<!\w){re.escape(reference)}(?!\w)")

    def _find(self, pattern: str, text: str) -> str | None:
        return self._sandbox.search(
            pattern, text, ignore_case=self._ignore_case, whole=self._must == "match"
        )

    def grade(self, item: GraderInput) -> Grade:
        if REFERENCE_FIELD in self._pattern and not item.reference:
            return error(NO_REFERENCE)
        reference = unicodedata.normalize("NFC", (item.reference or "").strip())
        answer = unicodedata.normalize("NFC", item.answer.strip())
        what = (
            f"“{shorten(reference)}”"
            if self._pattern == REFERENCE_FIELD
            else f"the pattern {shorten(self._pattern)}"
        )
        try:
            found = self._find(self._fill(reference), answer)
        except SandboxError as problem:
            return error(f"The pattern could not be checked. {problem.reason}")
        if self._must == "avoid":
            if found is None:
                return passed(f"The answer does not contain {what}.")
            return failed(f"The answer contains “{shorten(found)}”, which it must not.")
        if found is not None:
            verb = "matches" if self._must == "match" else "contains"
            return passed(f"The answer {verb} {what}.")
        if self._must == "match":
            return failed(f"The answer does not match {what} from start to end.")
        return failed(f"The answer does not contain {what}.")
