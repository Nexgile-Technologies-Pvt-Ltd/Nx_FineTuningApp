"""The grader "schema": the answer has to be JSON of a certain form."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any, ClassVar

from nx_engine.modules.evaluation.graders.base import (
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

if TYPE_CHECKING:
    from jsonschema import ValidationError  # type: ignore[import-untyped]

_FENCE = re.compile(r"\A\s*```[a-zA-Z]*\s*\n(.*?)\n?\s*```\s*\Z", re.DOTALL)


class SchemaGrader:
    about: ClassVar = GraderKind(
        kind="schema",
        label="JSON form",
        use_for="Answers that another program reads, such as extracted fields.",
        settings=(
            Setting(
                name="schema",
                label="JSON schema",
                default=None,
                kind="json",
                required=True,
                help="JSON Schema, version 2020-12. References to web addresses are not loaded.",
            ),
            Setting(
                name="compare",
                label="Fields that have to be equal to the right answer",
                default="",
                help="Names with commas between them, or * for every field of the right answer.",
            ),
            Setting(
                name="allow_fence",
                label="Allow a code block around the JSON",
                default=True,
                kind="switch",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object], sandbox: Sandbox) -> None:
        try:
            from jsonschema import Draft202012Validator, ValidationError
            from jsonschema.exceptions import SchemaError  # type: ignore[import-untyped]
            from jsonschema.validators import extend  # type: ignore[import-untyped]
            from referencing import Registry  # type: ignore[import-not-found]
            from referencing.exceptions import Unresolvable  # type: ignore[import-not-found]
        except ImportError:
            raise GraderSettingsError(
                "This version of the app cannot check the form of JSON answers."
            ) from None
        self._no_such_reference = Unresolvable
        values = self.about.read(settings)
        self._compare = [f.strip() for f in str(values["compare"]).split(",") if f.strip()]
        self._allow_fence = bool(values["allow_fence"])
        try:
            schema = json.loads(str(values["schema"]))
            Draft202012Validator.check_schema(schema)
        except json.JSONDecodeError as problem:
            raise GraderSettingsError(
                f"The schema is not valid JSON (line {problem.lineno})."
            ) from None
        except SchemaError as problem:
            place = "/".join(map(str, problem.absolute_path)) or "the top level"
            raise GraderSettingsError(
                f"This is not a valid JSON schema: see “{place}”, {shorten(problem.message, 160)}"
            ) from None

        def pattern(_: Any, wanted: str, value: object, __: Any) -> Iterator[ValidationError]:
            # The library would use a search without a time limit.
            if isinstance(value, str) and (
                sandbox.search(wanted, value, ignore_case=False, whole=False) is None
            ):
                yield ValidationError(f"“{shorten(value)}” does not match “{shorten(wanted)}”")

        kind = extend(Draft202012Validator, {"pattern": pattern})  # type: ignore[no-untyped-call]
        # An empty registry: a schema cannot make the app load an address.
        self._validator = kind(schema, registry=Registry())

    def grade(self, item: GraderInput) -> Grade:
        text = item.answer
        if self._allow_fence and (fence := _FENCE.match(text)):
            text = fence.group(1)
        try:
            value = json.loads(text, parse_constant=_no_constant)
        except (json.JSONDecodeError, ValueError, RecursionError):
            return failed("The answer is not valid JSON.")
        try:
            problems = sorted(self._validator.iter_errors(value), key=lambda e: list(e.path))
        except self._no_such_reference as problem:
            return error(
                f"The schema points to “{getattr(problem, 'ref', '')}”, which is not in it."
            )
        except SandboxError as problem:
            return error(f"A pattern of the schema could not be checked. {problem.reason}")
        if problems:
            shown = "; ".join(_describe(p) for p in problems[:3])
            more = f" (and {len(problems) - 3} more)" if len(problems) > 3 else ""
            return failed(f"The JSON does not have the right form: {shown}{more}.")
        if not self._compare:
            return passed("The answer is JSON of the right form.")
        return self._compare_fields(value, item.reference)

    def _compare_fields(self, value: object, reference: str | None) -> Grade:
        try:
            right = json.loads(reference or "")
        except json.JSONDecodeError:
            right = None
        if not isinstance(right, dict):
            return error("The right answer of this case is not a JSON object, so no field fits.")
        if not isinstance(value, dict):
            return failed("The answer is not a JSON object.")
        fields = list(right) if self._compare == ["*"] else self._compare
        missing = object()
        for field in fields:
            if field not in right:
                return error(f"The right answer of this case has no field “{field}”.")
            if value.get(field, missing) != right[field]:
                return failed(
                    f"The field “{field}” is {_show(value.get(field, missing), missing)}, "
                    f"and {_show(right[field], missing)} is right."
                )
        return passed(f"The form is right, and so {_count(len(fields), 'field')}.")


def _no_constant(name: str) -> None:
    raise ValueError(name)


def _count(number: int, word: str) -> str:
    return f"is {number} {word}" if number == 1 else f"are {number} {word}s"


def _show(value: object, missing: object) -> str:
    if value is missing:
        return "missing"
    return f"“{shorten(json.dumps(value, ensure_ascii=False))}”"


def _describe(problem: ValidationError) -> str:
    place = ".".join(map(str, problem.absolute_path)) or "the top level"
    return f"at “{place}”, {shorten(problem.message, 120)}"
