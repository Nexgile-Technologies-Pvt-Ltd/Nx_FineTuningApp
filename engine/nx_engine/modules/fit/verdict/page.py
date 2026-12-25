"""One answer of the fit check as a web page file, to send to somebody without the app (FIT-9).

The page has no scripts and loads nothing. Every text from outside is escaped. It prints well, so a
browser can also save it as a PDF.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape

from nx_engine import __version__
from nx_engine.contracts.fit import Outcome, Override, Verdict

from ..options.compare import FitOptionKind
from ..overrides import REASON_WORDS
from .facts import FitOptionFact, FitOptionState
from .service import SavedVerdict

_CSS = """
:root{color-scheme:light}
body{margin:0 auto;max-width:56rem;padding:1.5rem;background:#fff;color:#191919;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
h1{font-size:1.6rem;line-height:1.25;margin:0 0 .5rem}h2{font-size:1.15rem;margin:2rem 0 .5rem}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.35rem 1rem;margin:.5rem 0}
dt{color:#5a5a57}dd{margin:0;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;margin:.5rem 0}
th,td{text-align:start;vertical-align:top;padding:.35rem .75rem .35rem 0;
border-bottom:1px solid #e2e2de;overflow-wrap:break-word}
.note{border:1px solid #b9b9b3;border-inline-start-width:4px;padding:.5rem .75rem;margin:.75rem 0}
.note p,.note ul{margin:.25rem 0}.quiet{color:#5a5a57}
@media(max-width:34rem){dl{display:block}dd{margin-bottom:.5rem}}
@media print{body{max-width:none;padding:0}h2{break-after:avoid}tr,.note{break-inside:avoid}}
"""
_POLICY = "default-src 'none'; style-src 'unsafe-inline'"

#: The names from the table "The seven verdicts" in docs/requirements.md.
NAMES = {
    Verdict.IMPROVE_PROMPT: "Improve the prompt",
    Verdict.USE_RETRIEVAL: "Use retrieval",
    Verdict.USE_SMALLER_MODEL: "Use a smaller stock model",
    Verdict.NO_PAYBACK: "No payback",
    Verdict.NOT_YET: "Not yet",
    Verdict.DISTIL: "Distil",
    Verdict.FINE_TUNE: "Fine-tune",
}
_OUTCOMES = {Outcome.PASSED: "Passed", Outcome.FAILED: "Failed", Outcome.UNKNOWN: "Not known"}
_KINDS = {
    FitOptionKind.CURRENT_PROMPT: "The prompt of today",
    FitOptionKind.IMPROVED_PROMPT: "A better prompt",
    FitOptionKind.SMALL_MODEL: "A smaller stock model",
    FitOptionKind.RETRIEVAL: "With your documents",
}
_STATES = {
    FitOptionState.PASSES: "Passes",
    FitOptionState.FAILS: "Does not pass",
    FitOptionState.TOO_FEW_CASES: "Too few cases to say",
    FitOptionState.NO_RESULT: "No result",
    FitOptionState.SKIPPED: "Not tested",
    FitOptionState.SWITCHED_OFF: "Left out",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Around:
    """What the page says beside the answer itself."""

    line: str
    project: str
    made_at: datetime
    overrides: Sequence[Override]
    """Those that a person recorded against this very answer."""
    active: Override | None
    newer: datetime | None
    """When a newer answer took the place of this one."""
    made_up: bool


def verdict_page(saved: SavedVerdict, around: Around) -> str:
    verdict = saved.verdict
    title = f"Is tuning worth it? {around.line}"
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            f"<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>",
            f'<p class="quiet">{escape(title)}</p>',
            f'<h1 id="answer">{escape(verdict.headline)}</h1>',
            *_body(saved, around),
            "</main></body></html>\n",
        ]
    )


def _body(saved: SavedVerdict, around: Around) -> Iterator[str]:
    verdict, decided_by = saved.verdict, saved.verdict.decided_by
    yield f'<p class="quiet">Decided {when(verdict.decided_at)} for the project '
    yield f"{escape(around.project)}. This page was made {when(around.made_at)}.</p>"
    if around.made_up:
        yield _note(
            "Sample data", ["A part of this answer rests on made-up data. It is not a real result."]
        )
    if around.newer is not None:
        yield _note("There is a newer answer", [f"It was decided {when(around.newer)}."])
    elif verdict.changed_since:
        yield _note("This answer is out of date", verdict.changed_since)
    if around.active is not None:
        yield _note("A named person has overruled this “no”", [overruled(around.active)])

    yield _facts(
        ("The rule that failed" if verdict.is_no else "Why", decided_by.title),
        ("What was found", decided_by.detail),
        ("Needed", decided_by.limit),
        ("Next step", verdict.next_step.text),
    )
    if verdict.missing:
        yield "<h2>What is missing</h2>"
        yield "<p>The answer can change when all of this is done.</p>"
        yield _list(verdict.missing)
    if verdict.warnings:
        yield "<h2>Watch out</h2>"
        yield _list(verdict.warnings)

    yield "<h2>Every rule and what it found</h2>"
    yield _table(
        ("Rule", "Result", "Why", "Points to"),
        (
            (one.title, _OUTCOMES[one.outcome], one.detail, one.points_to and NAMES[one.points_to])
            for one in verdict.findings
        ),
    )
    yield from _tested(saved)
    if saved.facts.estimate is not None:
        estimate = saved.facts.estimate
        yield "<h2>Cost and payback</h2>"
        against = f"Compared with {estimate.replaces}: " if estimate.replaces else ""
        yield f"<p>{escape(f'{against}{estimate.headline} {estimate.detail}'.strip())}</p>"
    yield "<h2>How well the task suits tuning</h2>"
    yield _table(
        ("Looked at", "Points", "Why"),
        (
            (one.name, "Not known" if one.points is None else f"{one.points} of 2", one.detail)
            for one in saved.scores
        ),
    )
    if around.overrides:
        yield "<h2>Who overruled this answer</h2>"
        yield _table(
            ("Who", "Main reason", "Why", "Recorded", "Last day", "State"),
            (
                (
                    one.approver,
                    REASON_WORDS[one.kind].capitalize(),
                    one.reason,
                    when(one.created_at),
                    one.ends_on.isoformat(),
                    _state(one, around.active),
                )
                for one in around.overrides
            ),
        )
    yield (
        f'<p class="quiet">Written rules decided this, version {escape(verdict.rules_version)}. No '
        "language model took part. An answer cannot be deleted. Only a newer one can take its "
        f"place. Made with Nx FineTuningApp {__version__}.</p>"
    )


def _tested(saved: SavedVerdict) -> Iterator[str]:
    test = saved.facts.test
    if test is None:
        return
    yield "<h2>The cheaper options</h2>"
    yield (
        f"<p>Tested on “{escape(test.test_set_name)}”, version {test.test_set_version}. The rules "
        "of the test set decide what passes.</p>"
    )
    yield _table(
        ("Option", "Tested with", "Right answers", "Result", "Why"),
        (
            (_KINDS[one.kind], one.label, _score(one), _STATES[one.state], one.why)
            for one in test.options
        ),
    )


def _score(one: FitOptionFact) -> str:
    return f"{one.passed:,} of {one.cases:,}" if one.cases else ""


def overruled(one: Override) -> str:
    return (
        f"{one.approver} answers for it until {one.ends_on.isoformat()}, because of "
        f"{REASON_WORDS[one.kind]}. {one.reason}"
    )


def _state(one: Override, active: Override | None) -> str:
    if active is not None and active.id == one.id:
        return "Counts now"
    return f"Closed. {one.closed_because or ''}".strip() if one.closed_at else "Ended"


def when(moment: datetime) -> str:
    """The page can travel anywhere, so it names the time zone."""
    return f"{moment.astimezone(UTC):%Y-%m-%d at %H:%M} UTC"


def _note(title: str, texts: Sequence[str]) -> str:
    body = f"<p>{escape(texts[0])}</p>" if len(texts) == 1 else _list(texts)
    return f'<div class="note"><p><strong>{escape(title)}</strong></p>{body}</div>'


def _list(texts: Iterable[str]) -> str:
    return f"<ul>{''.join(f'<li>{escape(one)}</li>' for one in texts)}</ul>"


def _facts(*pairs: tuple[str, str | None]) -> str:
    rows = (f"<dt>{escape(name)}</dt><dd>{escape(text)}</dd>" for name, text in pairs if text)
    return f"<dl>{''.join(rows)}</dl>"


def _table(head: Sequence[str], rows: Iterable[Sequence[str | None]]) -> str:
    """A column in which every cell is empty is left out."""
    cells = [[cell or "" for cell in row] for row in rows]
    used = [number for number in range(len(head)) if any(row[number] for row in cells)]
    names = "".join(f'<th scope="col">{escape(head[number])}</th>' for number in used)
    body = "".join(
        f"<tr>{''.join(f'<td>{escape(row[number])}</td>' for number in used)}</tr>" for row in cells
    )
    return f"<table><thead><tr>{names}</tr></thead><tbody>{body}</tbody></table>"
