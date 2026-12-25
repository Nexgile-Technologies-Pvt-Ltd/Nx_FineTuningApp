"""The readable page of an evidence pack. One HTML file without scripts, that needs no network
and no app. Every text from outside is escaped."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from io import StringIO

from nx_engine.contracts.distill import DistilTestOutcome
from nx_engine.contracts.evaluation import ReferenceResult, Score
from nx_engine.modules.registry.approvers import in_words
from nx_engine.modules.registry.evidence import (
    BuilderPart,
    ChartPart,
    CostPart,
    DatasetPart,
    DecisionPart,
    DistillationPart,
    EvidencePack,
    FitPart,
    LineagePart,
    TestsPart,
)

_CSS = """
:root{color-scheme:light}
body{margin:0 auto;max-width:60rem;padding:1.5rem;background:#fff;color:#191919;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
h1{font-size:1.6rem;margin:0 0 .25rem}h2{font-size:1.2rem;margin:2rem 0 .5rem}
h3{font-size:1rem;margin:1.25rem 0 .25rem}
table{border-collapse:collapse;width:100%;margin:.5rem 0}
th,td{text-align:start;vertical-align:top;padding:.35rem .75rem .35rem 0;
border-bottom:1px solid #e2e2de;overflow-wrap:anywhere}
thead th{overflow-wrap:normal}td{white-space:pre-line}
td.number,th.number{text-align:end;font-variant-numeric:tabular-nums}
caption{text-align:start;color:#5a5a57;padding-bottom:.25rem}
.note{border:1px solid #b9b9b3;border-inline-start-width:4px;padding:.5rem .75rem;margin:.75rem 0}
.quiet{color:#5a5a57}code{font-size:.85rem;overflow-wrap:anywhere}
img,svg{max-width:100%;height:auto}figure{margin:1rem 0}
@media print{body{max-width:none;padding:0}h2,h3{break-after:avoid}tr,figure{break-inside:avoid}}
"""
NOT_FILLED_IN = "Not filled in"
_POLICY = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"
_WORDS = {
    "passed": "Passed",
    "failed": "Not passed",
    "not_passed": "Not passed",
    "not_enough_cases": "Too few cases",
    "not_measured": "Not measured",
    "skipped": "Does not apply",
    "out_of_date": "Out of date",
    "warning": "Warning",
}
_OUTCOMES = {
    DistilTestOutcome.PASSED: "The teacher is clearly better",
    DistilTestOutcome.STUDENT_GOOD_ENOUGH: "The untuned student already passes the rules",
    DistilTestOutcome.TEACHER_FAILS: "The teacher does not pass the rules itself",
    DistilTestOutcome.GAP_TOO_SMALL: "The teacher is not better by enough",
    DistilTestOutcome.NOT_ENOUGH_CASES: "Too few test cases to see a difference",
    DistilTestOutcome.SOME_CATEGORIES: "The teacher is worse in some categories",
    DistilTestOutcome.INCOMPLETE: "Too many cases ended in an error",
}
_KINDS = {
    "folder": "Folders",
    "document": "Documents",
    "chunk": "Passages",
    "row": "Rows",
    "dataset_version": "Dataset versions",
    "teacher": "Teachers",
    "run": "Training runs",
    "base_model": "Base models",
    "version": "Model versions",
    "evaluation": "Test runs",
    "test_set_version": "Test sets",
    "decision": "Decisions",
}


def page(title: str, body: Iterable[str]) -> str:
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            f"<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>",
            *body,
            "</main></body></html>\n",
        ]
    )


def evidence_page(pack: EvidencePack) -> str:
    title = f"Evidence for the release of {pack.subject.line_name}, {pack.subject.name}"
    return page(title, _body(pack, title))


def _builders(built_by: Sequence[BuilderPart]) -> str:
    if not built_by:
        return "The activity log names nobody."
    return "\n".join(f"{it.name} {in_words(it.did)}" for it in built_by)


def _approvers(decision: DecisionPart) -> str:
    if len(decision.approved_by) < 2 and not any(it.named_by for it in decision.approved_by):
        return decision.decided_by
    return "\n".join(
        f"{it.name}{f' (stood in, named by {it.named_by})' if it.named_by else ''}, "
        f"{when(it.at)}: {it.reason}"
        for it in decision.approved_by
    )


def _body(pack: EvidencePack, title: str) -> Iterator[str]:
    decision, subject = pack.decision, pack.subject
    yield f"<h1>{escape(title)}</h1>"
    yield f'<p class="quiet">Project {escape(subject.project_name)}. Made {when(pack.made_at)} '
    yield f"with {escape(pack.made_with)}.</p>"
    if pack.sample_data:
        yield note("Sample data", "A part of this evidence is made up. It is not a real result.")
    yield note("Who built it, and who approved it", decision.statement)
    if decision.override_by is not None and decision.override_ends_at is not None:
        yield note(
            "Released in spite of problems",
            f"{decision.override_by} answers for it. It counts until "
            f"{when(decision.override_ends_at)}.",
        )

    yield "<h2>The decision</h2>"
    yield facts(
        ("Reason", decision.reason),
        ("Decided", when(decision.decided_at)),
        ("Built by", _builders(decision.built_by)),
        ("Asked by", decision.requested_by),
        ("Decided by", _approvers(decision)),
        ("Owner of the version", subject.owner_name),
        ("About the times", pack.clock),
    )
    if decision.problems:
        yield "<h3>What stood against it</h3>"
        yield bullets(problem.reason for problem in decision.problems)

    yield "<h2>What it is for</h2>"
    yield facts(
        ("Purpose", pack.card.purpose or NOT_FILLED_IN),
        ("Limits", pack.card.limits or NOT_FILLED_IN),
        ("Owner", pack.card.owner or NOT_FILLED_IN),
        ("Risk class", pack.card.risk_class or NOT_FILLED_IN),
    )
    yield '<p class="quiet">From the model card. A person wrote these four texts.</p>'

    yield "<h2>What is missing</h2>"
    if pack.missing:
        yield "<p>These parts of the evidence are not in this pack:</p>"
        yield table(("Part", "Why"), ((it.part, it.reason) for it in pack.missing))
    else:
        yield "<p>Nothing. Every part of the evidence could be read.</p>"

    yield "<h2>Risks</h2>"
    if pack.risks:
        yield table(("Risk", "Detail"), ((it.title, it.detail) for it in pack.risks))
    else:
        yield "<p>The app found none in this evidence. That does not prove that there are none.</p>"

    yield "<h2>Tests</h2>"
    yield from _tests(pack.tests)
    yield from _made_up_tests(pack.datasets)
    yield "<h2>Cost</h2>"
    yield from _cost(pack.cost)
    yield "<h2>Was tuning worth it</h2>"
    yield from _fit(pack.fit)
    yield from _distillation(pack.distillation)
    yield "<h2>What it was made from</h2>"
    yield from _made_from(pack)
    yield from _lineage(pack.lineage)

    yield "<h2>Licences</h2>"
    if pack.licences:
        yield table(
            ("For", "Licence", "Read on", "Conditions"),
            (
                (
                    it.applies_to,
                    f"{it.name} {it.version}, {it.url}",
                    it.read_on,
                    " ".join(it.conditions) or "None noted",
                )
                for it in pack.licences
            ),
        )
    else:
        yield "<p>No licence is known. See “What is missing”.</p>"

    yield "<h2>The gates of this project</h2>"
    yield table(
        ("Step", "Gate", "Why it was changed"),
        (
            (
                it.kind.value.capitalize(),
                "On" if it.is_on else "Off",
                it.reason or "Nobody changed it",
            )
            for it in pack.gates
        ),
    )

    if pack.charts:
        yield "<h2>Attached charts</h2>"
        for chart in pack.charts:
            yield from _chart(chart)

    yield "<h2>What was on the screen at the decision</h2>"
    yield table(
        ("What", "Value", "In order"),
        (
            (it.label, it.value, {True: "Yes", False: "No", None: ""}[it.is_ok])
            for it in pack.seen.evidence
        ),
    )
    yield table(
        ("What changes", "Before", "After"),
        ((it.what, it.before, it.after) for it in pack.seen.changes),
    )

    yield "<h2>For the check</h2>"
    yield facts(
        ("Pack", pack.id),
        ("Decision", decision.id),
        ("Version", subject.id),
        ("Digest of its record", subject.digest),
        ("Digest of the evidence on the screen", pack.seen.digest),
    )
    yield table(
        ("File of the version", "SHA-256", "Bytes"),
        ((it.name, it.sha256, f"{it.size_bytes:,}") for it in subject.files),
        numbers=1,
    )
    yield (
        "<p>The ZIP file that holds this page is signed as a whole. This page alone proves "
        "nothing. Check the ZIP file with the check page, which you get from the app or its "
        "source, and not together with this pack. <code>evidence.json</code> beside this page "
        "holds the same content as data.</p>"
    )


# Parts


def _tests(tests: TestsPart | None) -> Iterator[str]:
    if tests is None:
        yield "<p>No test result could be read. See “What is missing”.</p>"
        return
    gate, run = tests.gate, tests.run
    yield f"<p>{escape(gate.summary)}</p>"
    yield facts(
        ("Result", _WORDS.get(gate.status.value, gate.status.value)),
        ("Test set", None if gate.test_set_id is None else f"Version {gate.test_set_version}"),
        ("Version of the rules", gate.policy_version),
        ("Why the rules changed", gate.policy_change_reason or "Nobody changed them"),
        ("Test run", gate.run_id),
        ("Checked", when(gate.decided_at)),
    )
    if gate.rules:
        yield table(
            ("Rule", "Result", "What was found"),
            (
                (it.title, _WORDS.get(it.status.value, it.status.value), it.detail)
                for it in gate.rules
            ),
        )
    if run is not None:
        yield from _scores(run.score, run.blind_score, tests)
        yield f"<p>Critical cases: {run.critical_failures} of {run.critical_cases} failed.</p>"
    if gate.earlier:
        yield "<h3>Earlier results</h3>"
        yield table(
            ("Checked", "Result", "Version of the rules", "Why the rules changed", "Finding"),
            (
                (
                    when(it.decided_at),
                    _WORDS.get(it.status.value, it.status.value),
                    it.policy_version,
                    it.policy_change_reason,
                    it.summary,
                )
                for it in gate.earlier
            ),
        )


@dataclass(frozen=True, slots=True)
class _Row:
    name: str
    score: Score


def _scores(score: Score | None, blind: Score | None, tests: TestsPart) -> Iterator[str]:
    run = tests.run
    if run is None or score is None or score.rate is None:
        yield "<p>The test run has no score.</p>"
        return
    rows = [_Row("All cases", score)]
    if blind is not None and blind.rate is not None:
        rows.append(_Row("Only the blind cases", blind))
    rows += [_Row(it.name, it.score) for it in run.slices if it.score.rate is not None]
    for name, reference in (
        ("Reference model", run.against_frontier),
        ("Live version", run.against_live),
    ):
        if reference is not None and reference.available and reference.reference_score is not None:
            rows.append(
                _Row(f"{name}: {reference.label or ''}".rstrip(": "), reference.reference_score)
            )
    yield "<h3>Share of the cases that passed</h3>"
    yield interval_chart(rows)
    yield table(
        ("Cases", "Passed", "Number of cases", "Share", "Lowest and highest likely share"),
        (
            (
                row.name,
                row.score.passed,
                row.score.cases,
                _percent(row.score.rate),
                "Not known"
                if row.score.interval is None
                else f"{_percent(row.score.interval.low)} to {_percent(row.score.interval.high)}",
            )
            for row in rows
        ),
        caption="The last column has the interval for 95 of 100 repetitions.",
    )
    for reference in (run.against_live, run.against_frontier):
        yield from _comparison(reference)


def _comparison(reference: ReferenceResult | None) -> Iterator[str]:
    if reference is None:
        return
    name = {"live": "the live version", "frontier": "the reference model"}[
        reference.reference.value
    ]
    if not reference.available:
        yield f"<p>Against {name}: {escape(reference.unavailable_reason or 'not compared.')}</p>"
    elif reference.comparison is not None:
        yield f"<p>Against {name}: {escape(reference.comparison.detail)}</p>"


_LABEL, _WIDTH, _VALUE, _STEP = 220, 460, 60, 30


def interval_chart(rows: Sequence[_Row]) -> str:
    """Each score as a dot, with a line for its interval. The table below has the numbers."""
    height = _STEP * len(rows) + 28
    total = _LABEL + _WIDTH + _VALUE
    best = "; ".join(f"{row.name} {_percent(row.score.rate)}" for row in rows[:3])
    out = [
        f'<figure><svg viewBox="0 0 {total} {height}" width="{total}" height="{height}" '
        f'role="img" aria-label="{escape(f"Scores with their intervals. {best}")}" '
        'font-family="system-ui,sans-serif" font-size="13">'
    ]
    for tick in range(0, 101, 25):
        x = _x(tick / 100)
        out.append(f'<line x1="{x}" y1="0" x2="{x}" y2="{height - 22}" stroke="#e2e2de"/>')
        out.append(
            f'<text x="{x}" y="{height - 6}" text-anchor="middle" fill="#5a5a57">{tick}%</text>'
        )
    for index, row in enumerate(rows):
        y = _STEP * index + _STEP // 2
        rate = row.score.rate or 0.0
        name = row.name if len(row.name) <= 30 else row.name[:29] + "…"
        out.append(f'<text x="0" y="{y + 4}" fill="#191919">{escape(name)}</text>')
        if row.score.interval is not None:
            low, high = _x(row.score.interval.low), _x(row.score.interval.high)
            out.append(
                f'<line x1="{low}" y1="{y}" x2="{high}" y2="{y}" stroke="#257de0" '
                'stroke-width="2" stroke-linecap="round"/>'
            )
        out.append(
            f'<circle cx="{_x(rate)}" cy="{y}" r="5" fill="#257de0" stroke="#fff" stroke-width="2"/>'
        )
        out.append(
            f'<text x="{total}" y="{y + 4}" text-anchor="end" fill="#191919">{_percent(rate)}</text>'
        )
    out.append("</svg></figure>")
    return "".join(out)


def _x(share: float) -> float:
    return round(_LABEL + 10 + min(max(share, 0.0), 1.0) * (_WIDTH - 20), 1)


def _cost(cost: CostPart | None) -> Iterator[str]:
    if cost is None:
        yield "<p>No cost could be read. See “What is missing”.</p>"
        return
    yield f"<p>{escape(cost.explanation)}</p>"
    live = cost.live_version_name
    yield facts(
        ("This version, for 1,000 answers", cost.this_version or "Not measured"),
        (f"Live version {live}, for 1,000 answers", cost.live_version or "Not measured")
        if live
        else ("Another live version", "None"),
    )
    if cost.spent:
        yield table(
            ("Spent on this model line", "Amount", "Entries", "Entries without a price"),
            (
                (
                    it.activity.replace("_", " ").capitalize() or "All together",
                    ", ".join(it.amounts) or "Nothing",
                    it.entries,
                    it.open_entries,
                )
                for it in cost.spent
            ),
        )


def _fit(fit: FitPart | None) -> Iterator[str]:
    if fit is None:
        yield "<p>There is no answer. See “What is missing”.</p>"
        return
    verdict = fit.verdict
    yield f"<p>{escape(verdict.headline)} Decided {when(verdict.decided_at)}, "
    yield f"with version {escape(verdict.rules_version)} of the rules.</p>"
    if fit.overrides:
        yield note("Tuned in spite of a “no”", "A named person answered for each of these.")
        yield table(
            ("Who", "Why", "From", "Last day", "Ended early"),
            (
                (
                    it.approver,
                    it.reason,
                    when(it.created_at),
                    it.ends_on.isoformat(),
                    _ended_early(it.closed_at, it.closed_because),
                )
                for it in fit.overrides
            ),
        )


def _made_up_tests(datasets: Sequence[DatasetPart]) -> Iterator[str]:
    """Beside the scores, because a score on such rows says less about real documents."""
    for it in datasets:
        if it.made_up_test_rows:
            yield note(
                "Made-up rows in the test data",
                f"{it.name} has {it.made_up_test_rows:,} of them. A score on them says less "
                f"about real documents. The reason: {it.made_up_test_reason or 'nobody gave one'}",
            )


def _distillation(part: DistillationPart | None) -> Iterator[str]:
    if part is None:
        return
    yield note(
        "Distilled in spite of the test of teacher and student",
        "A named person answered for each of these.",
    )
    yield table(
        (
            "Who",
            "Why",
            "What the test said",
            "Teacher",
            "Student",
            "From",
            "Last day",
            "Ended early",
        ),
        (
            (
                it.approver,
                it.reason,
                _OUTCOMES[it.overrules],
                it.teacher_id,
                it.student_id,
                when(it.created_at),
                it.ends_on.isoformat(),
                _ended_early(it.closed_at, it.closed_because),
            )
            for it in part.overrides
        ),
    )


def _ended_early(at: datetime | None, why: str | None) -> str:
    return "No" if at is None else f"{when(at)}. {why or ''}".strip()


def _made_from(pack: EvidencePack) -> Iterator[str]:
    base = pack.base
    yield facts(
        ("Base model", f"{base.name}, licence {base.licence}"),
        ("Its revision", base.revision),
        ("Digest of its weights", base.digest),
        ("Method", pack.subject.method),
        ("Trained", when(pack.subject.trained_at)),
    )
    if pack.teachers:
        yield table(
            ("Teacher model", "Version of its terms", "Where it was used"),
            (
                (it.name, it.terms_version or "Not known", it.from_dataset or "The training run")
                for it in pack.teachers
            ),
        )
    elif not any(it.part == "Datasets" for it in pack.missing):
        yield "<p>No teacher model wrote or scored the data.</p>"
    if pack.datasets:
        yield table(
            ("Dataset", "Used for", "Rows", "Digest"),
            ((it.name, it.role, f"{it.row_count:,}", it.digest) for it in pack.datasets),
        )
        overlaps = [(it.name, why) for it in pack.datasets for why in it.accepted_overlaps]
        if overlaps:
            yield "<h3>Overlaps with test data that somebody accepted</h3>"
            yield table(("Dataset", "Why"), overlaps)
        else:
            yield "<p>Nobody accepted an overlap between training data and test data.</p>"


def _lineage(lineage: LineagePart | None) -> Iterator[str]:
    if lineage is None:
        yield "<p>The trace to the sources could not be read. See “What is missing”.</p>"
        return
    yield "<h3>The trace to the sources, in numbers</h3>"
    yield table(
        ("What", "How many"),
        ((_KINDS.get(it.kind.value, it.kind.value), f"{it.count:,}") for it in lineage.counts),
        numbers=1,
    )
    if lineage.gaps:
        yield f"<p>The trace ends early at {lineage.gap_count} places. The first ones:</p>"
        yield table(
            ("Where", "Why", "Is it a mistake"),
            (
                (
                    f"{it.kind.value.replace('_', ' ')} {it.id}",
                    it.reason,
                    "Yes" if it.is_error else "No",
                )
                for it in lineage.gaps
            ),
        )


def _chart(chart: ChartPart) -> Iterator[str]:
    yield f"<h3>{escape(chart.title)}</h3><p>{escape(chart.finding)}</p>"
    yield (
        f'<figure><img alt="{escape(chart.finding, quote=True)}" '
        f'src="data:image/png;base64,{escape(chart.png_base64, quote=True)}"></figure>'
    )
    about, (head, *body) = read_table(chart.table_csv)
    yield f'<p class="quiet">Attached by {escape(chart.attached_by)}, {when(chart.attached_at)}.</p>'
    yield "<details open><summary>The numbers behind it</summary>"
    yield bullets(about) + table(head, body) + "</details>"


def read_table(text: str) -> tuple[list[str], list[list[str]]]:
    """The lines about the numbers, and the table with its heads. Raises ``csv.Error``."""
    rows = [row for row in csv.reader(StringIO(text.removeprefix("\ufeff"))) if any(row)]
    about = [", ".join(row)[2:] for row in rows if row[0].startswith("# ")]
    return about, [row for row in rows if not row[0].startswith("# ")] or [[]]


# Small pieces


def when(at: datetime | None) -> str:
    return "Not known" if at is None else f"{at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def note(title: str, text: str) -> str:
    return f'<div class="note"><strong>{escape(title)}</strong><br>{escape(text)}</div>'


def facts(*items: tuple[str, object]) -> str:
    rows = "".join(
        f"<tr><th scope=row>{escape(label)}</th><td>{_text(value)}</td></tr>"
        for label, value in items
    )
    return f"<table>{rows}</table>"


def bullets(items: Iterable[str]) -> str:
    return "<ul>" + "".join(f"<li>{escape(item)}</li>" for item in items) + "</ul>"


def table(
    heads: Sequence[str],
    rows: Iterable[Sequence[object]],
    *,
    numbers: int = 0,
    caption: str | None = None,
) -> str:
    """``numbers`` is how many columns at the end hold numbers."""
    first = len(heads) - numbers

    def cell(tag: str, index: int, value: str, more: str = "") -> str:
        kind = ' class="number"' if index >= first else ""
        return f"<{tag}{kind}{more}>{value}</{tag}>"

    head = "".join(cell("th", n, escape(name), ' scope="col"') for n, name in enumerate(heads))
    body = "".join(
        "<tr>" + "".join(cell("td", n, _text(value)) for n, value in enumerate(row)) + "</tr>"
        for row in rows
    )
    title = f"<caption>{escape(caption)}</caption>" if caption else ""
    return f"<table>{title}<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _text(value: object) -> str:
    return '<span class="quiet">Not known</span>' if value is None else escape(str(value))


def _percent(share: float | None) -> str:
    return "Not known" if share is None else f"{share * 100:.1f}%"
