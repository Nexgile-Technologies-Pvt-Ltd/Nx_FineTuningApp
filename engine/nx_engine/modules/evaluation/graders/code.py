"""The grader "code": the customer's own Python function decides."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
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


class FunctionGrader:
    """Calls a function `grade` in the closed process. `whose` begins the sentences about it."""

    about: ClassVar[GraderKind]
    offers: ClassVar[Sequence[str]] = ()
    """The arguments that the function can have besides its first three."""

    def __init__(self, code: str, sandbox: Sandbox, *, whose: str, pass_mark: float = 0.5) -> None:
        self._code = code
        self._sandbox = sandbox
        self._whose = whose
        self._pass_mark = pass_mark
        asked = _more_arguments(code)
        self._more = [name for name in asked if name in self.offers]
        if unknown := [
            name for name, needed in asked.items() if needed and name not in self.offers
        ]:
            names = ", ".join(("question", "answer", "reference", *self.offers))
            raise GraderSettingsError(
                f"The function “grade” asks for “{unknown[0]}”. It can have these: {names}."
            )

    def more_inputs(self, item: GraderInput) -> Mapping[str, object]:
        """The values of what it offers."""
        return {}

    def grade(self, item: GraderInput) -> Grade:
        given = [item.question, item.answer, item.reference]
        inputs: dict[str, object] = {f"__nx_{at}": value for at, value in enumerate(given)}
        call = [*inputs]
        if self._more:
            offered = self.more_inputs(item)
            for name in self._more:
                inputs[f"__nx_{name}"] = offered[name]
                call.append(f"{name}=__nx_{name}")
        try:
            result = self._sandbox.run(f"{self._code}\n\ngrade({', '.join(call)})\n", inputs)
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
            text = f"{self._whose} gave {'a pass' if is_right else 'a fail'}"
            text += "." if isinstance(verdict, bool) else f" with the score {score:g}."
        return Grade(
            status=GradeStatus.PASSED if is_right else GradeStatus.FAILED,
            reason=text,
            score=float(score),
        )


class CodeGrader(FunctionGrader):
    about: ClassVar[GraderKind] = GraderKind(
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
        super().__init__(
            str(values["code"]),
            sandbox,
            whose="Your code",
            pass_mark=float(values["pass_mark"] or 0),
        )


def _more_arguments(code: str) -> dict[str, bool]:
    """The arguments of `grade` after the first three, and whether it cannot do without them."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError) as problem:
        line = getattr(problem, "lineno", None) or 1
        raise GraderSettingsError(f"The code has a syntax error in line {line}.") from None
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "grade"]
    if not functions:
        raise GraderSettingsError("The code has no function “grade(question, answer, reference)”.")
    given = functions[-1].args
    names = [argument.arg for argument in (*given.posonlyargs, *given.args)]
    needed = len(names) - len(given.defaults)
    found = {name: at < needed for at, name in enumerate(names) if at >= 3}
    only_named = zip(given.kwonlyargs, given.kw_defaults, strict=True)
    return found | {argument.arg: default is None for argument, default in only_named}


def _kind(value: object) -> str:
    return "nothing" if value is None else type(value).__name__
