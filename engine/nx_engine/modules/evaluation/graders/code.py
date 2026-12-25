"""The grader "code": the customer's own Python function decides."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from typing import ClassVar

from nx_engine.modules.evaluation.graders.base import (
    Grade,
    GraderInput,
    GraderKind,
    GraderSettingsError,
    GradeStatus,
    Setting,
    error,
    shorten,
)
from nx_engine.modules.evaluation.graders.sandbox import Sandbox, SandboxError

EXAMPLE = '''def grade(question, answer, reference):
    """Return True or False, a number from 0 to 1, or a dictionary with a reason."""
    right = answer.strip().lower() == (reference or "").strip().lower()
    return {"passed": right, "reason": "Compared without upper and lower case."}
'''


class CodeGrader:
    about: ClassVar = GraderKind(
        kind="code",
        label="Own code",
        use_for="Rules of your own, and answers that are code. It runs without network and files.",
        settings=(
            Setting(
                name="code",
                label="Python code with a function “grade”",
                default=EXAMPLE,
                kind="code",
            ),
            Setting(
                name="pass_mark",
                label="Lowest score that passes",
                default=0.5,
                kind="number",
                minimum=0,
                maximum=1,
                help="Only used when the function returns a number.",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object], sandbox: Sandbox) -> None:
        values = self.about.read(settings)
        self._code = str(values["code"])
        self._pass_mark = float(values["pass_mark"] or 0)
        self._sandbox = sandbox
        try:
            tree = ast.parse(self._code)
        except (SyntaxError, ValueError) as problem:
            line = getattr(problem, "lineno", None) or 1
            raise GraderSettingsError(f"The code has a syntax error in line {line}.") from None
        if not any(isinstance(n, ast.FunctionDef) and n.name == "grade" for n in tree.body):
            raise GraderSettingsError(
                "The code has no function “grade(question, answer, reference)”."
            )

    def grade(self, item: GraderInput) -> Grade:
        call = f"{self._code}\n\ngrade(__nx_question, __nx_answer, __nx_reference)\n"
        inputs = {
            "__nx_question": item.question,
            "__nx_answer": item.answer,
            "__nx_reference": item.reference,
        }
        try:
            result = self._sandbox.run(call, inputs)
        except SandboxError as problem:
            return error(problem.reason)
        return self._read(result.value)

    def _read(self, value: object) -> Grade:
        reason, score, verdict = None, None, value
        if isinstance(value, dict):
            verdict, reason, score = value.get("passed"), value.get("reason"), value.get("score")
            if verdict is None:
                verdict = score
        if isinstance(verdict, bool):
            is_right = verdict
        elif isinstance(verdict, int | float) and 0 <= verdict <= 1:
            is_right, score = verdict >= self._pass_mark, verdict
        else:
            return error(
                "The function “grade” has to return True, False, a number from 0 to 1, or a "
                f"dictionary with “passed”. It returned a value of the type {_kind(verdict)}."
            )
        if not isinstance(score, int | float) or isinstance(score, bool) or not 0 <= score <= 1:
            score = 1.0 if is_right else 0.0
        text = shorten(str(reason), 500) if reason else ""
        if not text:
            text = f"Your code gave {'a pass' if is_right else 'a fail'}"
            text += "." if isinstance(verdict, bool) else f" with the score {score:g}."
        return Grade(
            status=GradeStatus.PASSED if is_right else GradeStatus.FAILED,
            reason=text,
            score=float(score),
        )


def _kind(value: object) -> str:
    return "nothing" if value is None else type(value).__name__
