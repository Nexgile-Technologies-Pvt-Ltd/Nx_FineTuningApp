"""Graders that a customer wrote and keeps as a package (EVL-14).

A package is a ZIP file:

    grader.json      name, version, title, description and settings
    grader.py        with the function `grade(question, answer, reference)`
    examples.jsonl   answers with the result that the grader has to give
    data/*.json      tables that the grader needs, such as a list of products

Nothing is ever unpacked to a folder. The code runs in the closed process of `sandbox.py`, like
the code of the grader "Own code", so it has no network, no files and no other packages. The
function can have more arguments: `settings`, `data` and `passages`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from nx_engine.contracts.evaluation import EvaluationError
from nx_engine.modules.evaluation.graders.base import (
    Grade,
    GraderInput,
    GraderKind,
    GraderSettingsError,
    GradeStatus,
    Setting,
    SettingValue,
    shorten,
)
from nx_engine.modules.evaluation.graders.code import FunctionGrader
from nx_engine.modules.evaluation.graders.sandbox import Sandbox

PREFIX = "package:"
"""A grader of a test set that uses a package has the kind `package:<ID of the package>`. The ID
stands for one version, whose content never changes."""

MAX_ZIP = 1024 * 1024
MAX_UNPACKED = 4 * 1024 * 1024
MAX_FILES = 50
MAX_EXAMPLES = 200
SAMPLE = Path(__file__).with_name("sample_package")

_MANIFEST, _CODE, _EXAMPLES = "grader.json", "grader.py", "examples.jsonl"
_DATA = re.compile(r"data/([A-Za-z_][A-Za-z0-9_-]*)\.json")
_IGNORED = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|README(\.md|\.txt)?$|__pycache__/)")


class GraderPackageError(EvaluationError):
    code = "evaluation.grader_package_not_valid"
    status = 422
    next_step = "Correct the package, then add it again. The sample package shows every part."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Setting(_Strict):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=60)
    label: str = Field(min_length=1, max_length=120)
    kind: Literal["text", "long_text", "number", "switch", "choice"] = "text"
    default: str | bool | int | float | None = None
    choices: dict[str, str] = Field(default_factory=dict)
    help: str = Field(default="", max_length=500)
    minimum: float | None = None
    maximum: float | None = None
    required: bool = False


class _Manifest(_Strict):
    format: Literal["nx-grader/1"]
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=60)
    version: str = Field(pattern=r"^[0-9][0-9A-Za-z.+-]*$", max_length=40)
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    description: str = Field(default="", max_length=500)
    settings: list[_Setting] = Field(default_factory=list, max_length=20)


class _Example(_Strict):
    question: str = ""
    answer: str
    reference: str | None = None
    settings: dict[str, str | bool | int | float | None] = Field(default_factory=dict)
    passed: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Example:
    """An answer, and the result that the grader has to give."""

    answer: GraderInput
    settings: Mapping[str, object]
    passed: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class GraderPackage:
    name: str
    """The same in every version, for example `right-department`."""
    version: str
    title: str
    description: str
    code: str
    digest: str
    """Of all parts. The same files give the same digest, whatever program made the ZIP file."""
    settings: tuple[Setting, ...] = ()
    data: Mapping[str, Any] = field(default_factory=dict)
    """The tables, by the name of their file without its end."""
    examples: int = 0


class PackageGrader(FunctionGrader):
    """A package with the settings that a test set gives it. See `kind_of` for its own words."""

    about = GraderKind(kind="package", label="Own grader", use_for="A package that you added.")
    offers = ("settings", "data", "passages")

    def __init__(self, package: GraderPackage, given: Mapping[str, object], box: Sandbox) -> None:
        self._settings: dict[str, SettingValue] = kind_of("", package).read(given)
        self._data = package.data
        super().__init__(package.code, box, whose=f"The grader “{package.title}”")

    def more_inputs(self, item: GraderInput) -> Mapping[str, object]:
        return {
            "settings": self._settings,
            "data": dict(self._data),
            "passages": [
                {"text": passage.text, "document": passage.document_name}
                for passage in item.passages
            ],
        }


def kind_of(package_id: str, package: GraderPackage, newest_id: str | None = None) -> GraderKind:
    """The package as one more kind of grader, beside those of the app. `newest_id` is the newest
    version of the same grader."""
    return GraderKind(
        kind=f"{PREFIX}{package_id}",
        label=f"{package.title} {package.version}",
        use_for=package.description or "A grader of your own.",
        settings=package.settings,
        newer_kind=None if newest_id in (None, package_id) else f"{PREFIX}{newest_id}",
    )


# --- Reading ---


def read_package(content: bytes) -> tuple[GraderPackage, list[Example]]:
    """Raises GraderPackageError with the part that is wrong. Runs nothing."""
    files = _files(content)
    for name in (_MANIFEST, _CODE, _EXAMPLES):
        if name not in files:
            raise GraderPackageError(f"The package has no file “{name}”.")
    try:
        manifest = _Manifest.model_validate_json(files[_MANIFEST])
    except ValidationError as problem:
        raise GraderPackageError(f"“{_MANIFEST}” is not right. {_first(problem)}") from None
    settings = tuple(Setting(**one.model_dump()) for one in manifest.settings)
    if len({setting.name for setting in settings}) != len(settings):
        raise GraderPackageError(f"Two settings in “{_MANIFEST}” have the same name.")
    data = {found[1]: _json(name, files[name]) for name in files if (found := _DATA.match(name))}
    examples = _examples(_text(_EXAMPLES, files[_EXAMPLES]))
    package = GraderPackage(
        name=manifest.name,
        version=manifest.version,
        title=manifest.title,
        description=manifest.description.strip(),
        code=_text(_CODE, files[_CODE]),
        digest=_digest(files),
        settings=settings,
        data=data,
        examples=len(examples),
    )
    return package, examples


def check_package(package: GraderPackage, examples: Sequence[Example], box: Sandbox) -> None:
    """Runs every example. Raises GraderPackageError when one has another result than it says."""
    for setting in package.settings:
        try:
            kind_of("", package).read({setting.name: setting.default})
        except GraderSettingsError as problem:
            # Something required without a default is fine. Then each example has to give it.
            if setting.default is not None:
                raise GraderPackageError(f"A default does not fit its setting. {problem}") from None
    for number, example in enumerate(examples, start=1):
        try:
            grade = PackageGrader(package, example.settings, box).grade(example.answer)
        except GraderSettingsError as problem:
            raise GraderPackageError(f"Example {number} does not work. {problem}") from None
        if grade.status is GradeStatus.ERROR:
            raise GraderPackageError(f"Example {number} does not work. {grade.reason}")
        if grade.passed is not example.passed:
            says, wanted = _word(grade), "pass" if example.passed else "fail"
            raise GraderPackageError(
                f"Example {number} has to {wanted}, but the grader {says}: {grade.reason}"
            )


def sample() -> bytes:
    """The ZIP file that people start their own grader with."""
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(SAMPLE.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                name = path.relative_to(SAMPLE).as_posix()
                # A fixed time, so that the file is the same each time.
                archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), path.read_bytes())
    return made.getvalue()


def _files(content: bytes) -> dict[str, bytes]:
    if len(content) > MAX_ZIP:
        raise GraderPackageError(f"The file is larger than {MAX_ZIP // 1024 // 1024} MB.")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            return _unpacked(archive)
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError):
        raise GraderPackageError("The file cannot be read. A package is a ZIP file.") from None


def _unpacked(archive: zipfile.ZipFile) -> dict[str, bytes]:
    entries = [
        entry
        for entry in archive.infolist()
        if not entry.is_dir() and not _IGNORED.search(entry.filename.replace("\\", "/"))
    ]
    if len(entries) > MAX_FILES:
        raise GraderPackageError(f"The package has more than {MAX_FILES} files.")
    names = [entry.filename.replace("\\", "/") for entry in entries]
    # Many programs put the folder itself into the ZIP file.
    folder = next((name.removesuffix(_MANIFEST) for name in names if name.endswith(_MANIFEST)), "")
    found: dict[str, bytes] = {}
    room = MAX_UNPACKED
    for entry, full_name in zip(entries, names, strict=True):
        name = full_name.removeprefix(folder)
        if name not in (_MANIFEST, _CODE, _EXAMPLES) and not _DATA.fullmatch(name):
            raise GraderPackageError(
                f"“{shorten(full_name)}” does not belong in a package. It has {_MANIFEST}, "
                f"{_CODE}, {_EXAMPLES} and JSON files in the folder “data”."
            )
        # The size that a ZIP file states can be wrong, so only what is read counts.
        with archive.open(entry) as part:
            found[name] = part.read(room + 1)
        room -= len(found[name])
        if room < 0:
            raise GraderPackageError(
                f"The unpacked files are larger than {MAX_UNPACKED // 1024 // 1024} MB."
            )
    return found


def _examples(text: str) -> list[Example]:
    found: list[Example] = []
    lines = [line for line in text.split("\n") if line.strip()]
    for number, line in enumerate(lines, start=1):
        try:
            one = _Example.model_validate_json(line)
        except ValidationError as problem:
            raise GraderPackageError(
                f"Example {number} in “{_EXAMPLES}” is not right. {_first(problem)}"
            ) from None
        item = GraderInput(question=one.question, answer=one.answer, reference=one.reference)
        found.append(Example(answer=item, settings=one.settings, passed=one.passed))
    if len(found) > MAX_EXAMPLES:
        raise GraderPackageError(f"The package has more than {MAX_EXAMPLES} examples.")
    if {one.passed for one in found} != {True, False}:
        raise GraderPackageError(
            f"“{_EXAMPLES}” needs at least one answer that passes and one that fails."
        )
    return found


def _digest(files: Mapping[str, bytes]) -> str:
    parts = [[name, hashlib.sha256(files[name]).hexdigest()] for name in sorted(files)]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _text(name: str, content: bytes) -> str:
    try:
        return content.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise GraderPackageError(f"“{name}” is not a text in UTF-8.") from None


def _json(name: str, content: bytes) -> Any:
    try:
        return json.loads(_text(name, content))
    except ValueError:
        raise GraderPackageError(f"“{name}” is not valid JSON.") from None


def _first(problem: ValidationError) -> str:
    first = problem.errors(include_url=False, include_input=False, include_context=False)[0]
    place = " → ".join(str(part) for part in first["loc"])
    return f"“{place}”: {first['msg']}." if place else f"{first['msg']}."


def _word(grade: Grade) -> str:
    return "says it passes" if grade.passed else "says it fails"
