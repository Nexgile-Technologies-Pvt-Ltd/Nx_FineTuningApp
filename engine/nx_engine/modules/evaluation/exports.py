"""A finished run as files that open without this app (EVL-14).

One ZIP file with four files in it:

    report.html   to read and to print: versions, totals, rules and the cases that did not pass
    cases.csv     one line for each answer, for a spreadsheet
    totals.csv    the result of each category and each model
    run.jsonl     the same for programs: first the run, then one line for each case

Every file names the versions of the model, the test set, the graders and the rules. Of the blind
cases only totals leave the app, in no file more than that.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from typing import Any

from pydantic import TypeAdapter

from nx_engine import __version__
from nx_engine.contracts.evaluation import (
    Assessment,
    EvaluationRun,
    Interval,
    ReferenceResult,
    Score,
)
from nx_engine.contracts.registry import Version
from nx_engine.modules.evaluation.cases import Case, GraderConfig
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.graders.base import shorten
from nx_engine.modules.evaluation.plan import SideName
from nx_engine.modules.evaluation.reports import (
    GivenAnswer,
    RunCaseDetail,
    SideAnswers,
    names_of,
)
from nx_engine.modules.evaluation.testsets import VersionInfo

FORMAT = "nx-evaluation-run/1"
SHOWN = 200
"""So many cases that did not pass stand in the report. The others are in `cases.csv`."""

_RUN: TypeAdapter[EvaluationRun] = TypeAdapter(EvaluationRun)
_RULES: TypeAdapter[Assessment] = TypeAdapter(Assessment)
_ROLES = {
    SideName.SUBJECT: "Tested model",
    SideName.FRONTIER: "Frontier model",
    SideName.LIVE: "Live version",
    SideName.BASE: "Model before tuning",
}
_RESULTS = {
    GradeStatus.PASSED: "Passed",
    GradeStatus.FAILED: "Not passed",
    GradeStatus.ERROR: "Error",
    GradeStatus.WAITING: "Waits for a person",
    GradeStatus.NOT_GRADED: "Not graded",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportedRun:
    """What the files say about the run itself."""

    run: EvaluationRun
    test_set: VersionInfo
    version: Version | None
    """None for a model that nobody tuned, or when the registry does not know it any more."""
    rules: Assessment | None
    """The rules for a release, applied to this run. None when they do not apply to its test set."""
    line_name: str | None
    exported_at: datetime
    app_version: str = __version__


@dataclass(slots=True)
class _Seen:
    """What only the cases tell, collected on the way."""

    answered_by: dict[SideName, set[str]] = field(default_factory=dict)
    """The versions that the models gave with their answers."""
    labels: dict[SideName, str] = field(default_factory=dict)
    failed: list[RunCaseDetail] = field(default_factory=list)
    not_passed: int = 0
    cases: int = 0


def make(about: ExportedRun, cases: Iterable[RunCaseDetail]) -> bytes:
    seen = _Seen()
    lines, table = io.StringIO(), io.StringIO()
    writer = csv.writer(table)
    graders = about.test_set.graders
    writer.writerow(_headings(graders))
    for detail in cases:
        _look(seen, detail)
        writer.writerows([_cell(value) for value in row] for row in _rows(about, detail, graders))
        lines.write(_json(_case(detail)))
    totals = io.StringIO()
    csv.writer(totals).writerows([_cell(value) for value in row] for row in _totals(about))
    head = _json(_head(about, seen))
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("report.html", _report(about, seen))
        # The mark at the start tells Excel that the text is UTF-8.
        archive.writestr("cases.csv", "\ufeff" + table.getvalue())
        archive.writestr("totals.csv", "\ufeff" + totals.getvalue())
        archive.writestr("run.jsonl", head + lines.getvalue())
    return made.getvalue()


def _look(seen: _Seen, detail: RunCaseDetail) -> None:
    seen.cases += 1
    for side in detail.sides:
        seen.labels[side.side] = side.label
        found = seen.answered_by.setdefault(side.side, set())
        found.update(answer.model_version for answer in side.answers if answer.model_version)
        if side.side is SideName.SUBJECT and side.status is not GradeStatus.PASSED:
            seen.not_passed += 1
            if len(seen.failed) < SHOWN:
                seen.failed.append(detail)


# --- For programs ---


def _json(line: Mapping[str, object]) -> str:
    return json.dumps(line, ensure_ascii=False) + "\n"


def _head(about: ExportedRun, seen: _Seen) -> dict[str, object]:
    test_set = about.test_set.test_set
    return {
        "type": "run",
        "format": FORMAT,
        "app_version": about.app_version,
        "exported_at": about.exported_at.isoformat(),
        "line": about.line_name,
        "model": _model(about.version),
        "answered_by": {side.value: sorted(found) for side, found in seen.answered_by.items()},
        "test_set": {
            "id": test_set.id,
            "name": test_set.name,
            "version": test_set.version,
            "kind": test_set.kind.value,
            "open_cases": test_set.open_cases,
            "blind_cases": test_set.blind_cases,
            "system_prompt": about.test_set.system_prompt,
        },
        "graders": [
            {"id": g.id, "kind": g.kind, "name": g.name, "settings": dict(g.settings)}
            for g in about.test_set.graders
        ],
        "grader_rule": about.test_set.grader_rule.value,
        "cases_in_this_file": seen.cases,
        "blind_cases": "Only their totals are in this export." if _blind(about) else None,
        "deleted_cases": about.test_set.deleted_cases,
        "rules": None if about.rules is None else _RULES.dump_python(about.rules, mode="json"),
        "result": _RUN.dump_python(about.run, mode="json"),
    }


def _model(version: Version | None) -> dict[str, object] | None:
    if version is None:
        return None
    return {
        "version_id": version.id,
        "name": version.name,
        "method": version.method.value,
        "base": {
            "name": version.base.name,
            "revision": version.base.revision,
            "digest": version.base.digest,
        },
        "files": {file.name: file.digest for file in version.files},
        "datasets": [one.dataset_version_id for one in version.datasets],
    }


def _case(detail: RunCaseDetail) -> dict[str, object]:
    case = detail.case
    return {
        "type": "case",
        "id": case.id,
        "category": case.slice,
        "importance": case.importance.value,
        "critical": case.critical,
        "history": [{"role": turn.role, "content": turn.content} for turn in case.text.history],
        "question": case.text.question,
        "reference": case.text.reference,
        "passages": [
            {
                "text": passage.text,
                "document": passage.document_name,
                "document_version": passage.document_version,
                "page": passage.page,
            }
            for passage in case.text.passages
        ],
        "models": [
            {
                "role": side.side.value,
                "name": side.label,
                "result": side.status.value,
                "answers": [_given(detail, answer) for answer in side.answers],
            }
            for side in detail.sides
        ],
    }


def _given(detail: RunCaseDetail, answer: GivenAnswer) -> dict[str, object]:
    return {
        "text": answer.text,
        "model_version": answer.model_version,
        "asked_at": answer.asked_at.isoformat(),
        "problem": answer.problem,
        "result": answer.result.status.value,
        "reason": answer.result.reason,
        "grades": [
            {
                "grader": detail.grader_names.get(grader_id, grader_id),
                "result": grade.status.value,
                "score": grade.score,
                "reason": grade.reason,
            }
            for grader_id, grade in answer.result.grades.items()
        ],
    }


# --- For a spreadsheet ---


_FIRST = (
    "Case",
    "Category",
    "Importance",
    "Critical",
    "Question",
    "Right answer",
    "Model",
    "Name of the model",
    "Version that answered",
    "Answer number",
    "Answer",
    "Result",
    "Reason",
)
_LAST = (
    "Asked at",
    "Run",
    "Tested version",
    "Test set",
    "Version of the test set",
    "Version of the rules",
    "Version of the app",
)


def _headings(graders: Sequence[GraderConfig]) -> list[object]:
    names = names_of(graders)
    parts = [
        f"{names[grader.id]}: {part}"
        for grader in graders
        for part in ("result", "score", "reason")
    ]
    return [*_FIRST, *(_cell(part) for part in parts), *_LAST]


def _rows(
    about: ExportedRun, detail: RunCaseDetail, graders: Sequence[GraderConfig]
) -> Iterator[list[object]]:
    case, test_set = detail.case, about.test_set.test_set
    for side in detail.sides:
        for number, answer in enumerate(side.answers, start=1):
            grades: list[object] = []
            for grader in graders:
                grade = answer.result.grades.get(grader.id)
                grades += (
                    ["", "", ""]
                    if grade is None
                    else [_RESULTS[grade.status], grade.score, grade.reason]
                )
            yield [
                case.id,
                case.slice,
                case.importance.value,
                "yes" if case.critical else "no",
                case.text.question,
                case.text.reference,
                _ROLES[side.side],
                side.label,
                answer.model_version,
                number,
                answer.problem if answer.problem and not answer.text else answer.text,
                _RESULTS[answer.result.status],
                answer.result.reason,
                *grades,
                answer.asked_at.isoformat(),
                about.run.id,
                _tested(about),
                test_set.name,
                test_set.version,
                None if about.rules is None else about.rules.policy_version,
                about.app_version,
            ]


def _totals(about: ExportedRun) -> Iterator[list[object]]:
    yield [
        "Part",
        "Model",
        "Cases",
        "Passed",
        "Not passed",
        "Errors",
        "Share that passed",
        "Lowest likely share",
        "Highest likely share",
        "Run",
        "Tested version",
        "Test set",
        "Version of the test set",
        "Version of the app",
    ]
    run, test_set = about.run, about.test_set.test_set
    parts: list[tuple[str, str, Score | None]] = [("All cases", "Tested model", run.score)]
    for role, reference in _references(run):
        parts.append(("All cases", role, reference.reference_score))
    if run.blind_score is not None:
        parts.append(("Blind cases, only as a total", "Tested model", run.blind_score))
    parts += [(f"Category: {one.name}", "Tested model", one.score) for one in run.slices]
    for part, model, score in parts:
        if score is not None:
            limits = score.interval
            yield [
                part,
                model,
                score.cases,
                score.passed,
                score.failed,
                score.errors,
                score.rate,
                None if limits is None else limits.low,
                None if limits is None else limits.high,
                run.id,
                _tested(about),
                test_set.name,
                test_set.version,
                about.app_version,
            ]


def _cell(value: object) -> object:
    """A spreadsheet runs a cell that begins like a formula, so such a text gets a mark first."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


# --- To read ---


_STYLE = """
:root { color-scheme: light; }
body { font: 15px/1.5 system-ui, sans-serif; color: #1d2433; max-width: 62rem; margin: 2rem auto;
  padding: 0 1rem; }
h1 { font-size: 1.6rem; } h2 { font-size: 1.2rem; margin-top: 2.2rem; }
table { border-collapse: collapse; width: 100%; margin: .8rem 0; }
th, td { text-align: start; vertical-align: top; padding: .4rem .6rem;
  border-bottom: 1px solid #d5dae3; overflow-wrap: anywhere; }
thead th { border-bottom: 2px solid #8a93a5; }
.number { text-align: end; font-variant-numeric: tabular-nums; }
.text { white-space: pre-wrap; min-width: 7rem; }
.quiet { color: #4d5669; }
section.case { border: 1px solid #d5dae3; border-radius: 6px; padding: .2rem 1rem;
  margin: 1rem 0; break-inside: avoid; }
"""


def _report(about: ExportedRun, seen: _Seen) -> str:
    title = f"Test results of {about.run.subject.label}"
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        # Nothing in here may load or run anything, whatever a model has answered.
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">",
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_e(title)}</title><style>{_STYLE}</style></head><body>",
        f"<h1>{_e(title)}</h1>",
        *_summary(about),
        "<h2>Versions</h2>",
        _table(("What", "Version"), _versions(about, seen)),
        *_categories(about),
        *_rules(about),
        *_failed(about, seen),
        "</body></html>",
    ]
    return "\n".join(parts)


def _summary(about: ExportedRun) -> Iterator[str]:
    run = about.run
    if run.score is not None:
        yield f"<p><strong>{_e(_score(run.score))}</strong></p>"
        if run.score.failure_limit is not None and run.score.passed:
            yield (
                f"<p>With so many cases, the true share of wrong answers can still be up to "
                f"{_share(run.score.failure_limit)}.</p>"
            )
    if run.blind_score is not None:
        yield (
            f"<p>Blind cases, which nobody could tune against: {_e(_score(run.blind_score))} "
            "This export has only their totals.</p>"
        )
    if gone := about.test_set.deleted_cases:
        yield (
            f"<p>The text of {gone} {'case' if gone == 1 else 'cases'} was deleted for good, for "
            "example because a document or a person was withdrawn. The totals still count "
            f"{'it' if gone == 1 else 'them'}.</p>"
        )
    if run.critical_cases:
        yield f"<p>Critical cases: {run.critical_failures} of {run.critical_cases} did not pass.</p>"
    else:
        yield "<p>No case is marked as critical.</p>"
    for role, reference in _references(run):
        found = (
            reference.comparison.detail
            if reference.comparison is not None
            else reference.unavailable_reason or "Not compared."
        )
        yield f"<p>Against the {_e(role[0].lower() + role[1:])}: {_e(found)}</p>"
    warnings = dict.fromkeys([*run.warnings, *(run.score.warnings if run.score else ())])
    if warnings:
        yield "<ul>" + "".join(f"<li>{_e(warning)}</li>" for warning in warnings) + "</ul>"


def _versions(about: ExportedRun, seen: _Seen) -> Iterator[tuple[object, ...]]:
    run, version, test_set = about.run, about.version, about.test_set.test_set
    if about.line_name:
        yield "Model line", about.line_name
    yield "Tested model", _tested(about)
    if version is not None:
        yield "Its base model", f"{version.base.name}, revision {version.base.revision}"
        yield "Its files", "\n".join(f"{file.name}: {file.digest}" for file in version.files)
        yield "Its training data", ", ".join(one.dataset_version_id for one in version.datasets)
    for side, label in seen.labels.items():
        if side is not SideName.SUBJECT:
            yield _ROLES[side], label
        if answered := sorted(seen.answered_by.get(side, ())):
            yield f"{_ROLES[side]}, as it answered", ", ".join(answered)
    yield "Test set", f"{test_set.name}, version {test_set.version} ({test_set.id})"
    for grader in about.test_set.graders:
        settings = json.dumps(dict(grader.settings), ensure_ascii=False)
        yield "Grader", f"{grader.name or grader.kind} ({grader.kind}), settings {settings}"
    if about.rules is not None:
        yield "Rules for a release", f"Version {about.rules.policy_version}"
    if run.finished_at is not None:
        yield "Run", f"{run.id}, finished {_when(run.finished_at)}"
    yield "App", f"Nx FineTuningApp {about.app_version}, exported {_when(about.exported_at)}"


def _categories(about: ExportedRun) -> Iterator[str]:
    if not about.run.slices:
        return
    yield "<h2>By category</h2>"
    yield _table(
        ("Category", "Passed", "Cases", "Share", "Likely between"),
        (
            (
                one.name + ("" if one.enough_cases else " (too few cases to be sure)"),
                one.score.passed,
                one.score.cases,
                _share(one.score.rate),
                _range(one.score.interval),
            )
            for one in about.run.slices
        ),
    )


def _rules(about: ExportedRun) -> Iterator[str]:
    if about.rules is None:
        return
    yield "<h2>The rules for a release, applied to this run</h2>"
    yield f"<p>{_e(about.rules.summary)}</p>"
    yield (
        '<p class="quiet">This is no permission to release the model. Safety and general skills '
        "are tested in runs of their own.</p>"
    )
    yield _table(
        ("Rule", "Result", "What was found"),
        (
            (it.title, it.status.value.replace("_", " ").capitalize(), it.detail)
            for it in about.rules.rules
        ),
    )


def _failed(about: ExportedRun, seen: _Seen) -> Iterator[str]:
    yield "<h2>Cases that did not pass</h2>"
    if not seen.not_passed:
        yield "<p>None of the cases that may be shown.</p>"
        return
    if seen.not_passed > len(seen.failed):
        yield (
            f"<p>These are the first {len(seen.failed)} of {seen.not_passed}. The file cases.csv "
            "has all of them.</p>"
        )
    for detail in seen.failed:
        yield from _failed_case(detail.case, detail.sides)


def _failed_case(case: Case, sides: Sequence[SideAnswers]) -> Iterator[str]:
    critical = ", critical" if case.critical else ""
    question = case.text.question
    title = shorten(question, 120)
    yield (
        f'<section class="case"><h3 dir="auto">{_e(title)}</h3>'
        f'<p class="quiet">{_e(case.slice)}{critical}</p>'
    )
    rows: list[tuple[object, ...]] = [("Question", question)] if title != question else []
    if case.text.reference is not None:
        rows.append(("Right answer", case.text.reference))
    for side in sides:
        for answer in side.answers:
            said = answer.text or answer.problem or "No answer"
            rows.append((f"{_ROLES[side.side]}: {_RESULTS[answer.result.status]}", said))
            rows.append(("Why", answer.result.reason))
    yield _table(None, rows)
    yield "</section>"


def _table(headings: Sequence[str] | None, rows: Iterable[Sequence[object]]) -> str:
    rows = list(rows)
    head = (
        "<thead><tr>"
        + "".join(
            f'<th scope="col"{' class="number"' if isinstance(cell, int) else ""}>{_e(heading)}</th>'
            for heading, cell in zip(headings, rows[0], strict=True)
        )
        + "</tr></thead>"
        if headings and rows
        else ""
    )
    body = "".join(
        f'<tr><th scope="row" dir="auto">{_e(first)}</th>'
        + "".join(
            f'<td class="number">{value}</td>'
            if isinstance(value, int)
            else f'<td class="text" dir="auto">{_e(value)}</td>'
            for value in rest
        )
        + "</tr>"
        for first, *rest in rows
    )
    return f"<table>{head}<tbody>{body}</tbody></table>"


# --- Words ---


def _references(run: EvaluationRun) -> Iterator[tuple[str, ReferenceResult]]:
    for side, found in (
        (SideName.FRONTIER, run.against_frontier),
        (SideName.LIVE, run.against_live),
        (SideName.BASE, run.against_base),
    ):
        if found is not None:
            yield _ROLES[side], found


def _tested(about: ExportedRun) -> str:
    subject = about.run.subject
    known = subject.version_id or subject.model_id
    return f"{subject.label} ({known})" if known else subject.label


def _blind(about: ExportedRun) -> bool:
    return about.run.included_blind and about.run.blind_score is not None


def _score(score: Score) -> str:
    words = f"{score.passed} of {score.cases} cases passed ({_share(score.rate)})."
    return words + (
        f" The true share is likely between {_range(score.interval)}." if score.interval else ""
    )


def _share(rate: float | None) -> str:
    return "" if rate is None else f"{rate * 100:.1f}%"


def _range(limits: Interval | None) -> str:
    return "" if limits is None else f"{limits.low * 100:.1f}% and {limits.high * 100:.1f}%"


def _when(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M UTC")


def _e(value: Any) -> str:
    return "" if value is None else escape(str(value))
