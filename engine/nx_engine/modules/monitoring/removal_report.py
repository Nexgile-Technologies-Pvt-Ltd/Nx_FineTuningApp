"""What stays after a removal, and until when (MON-9)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime, timedelta
from html import escape
from typing import Any

from pydantic import TypeAdapter

from nx_engine.modules.monitoring.eraser import Eraser
from nx_engine.modules.monitoring.models import RemovalItemRow, RemovalRow
from nx_engine.modules.monitoring.ports import amount
from nx_engine.modules.monitoring.removal_data import RemovalNote, TouchedKind
from nx_engine.modules.monitoring.removal_state import (
    ITEM,
    NOTE,
    LineChoice,
    Removal,
    RemovalItem,
    RemovalKind,
    RemovalNotValidError,
    RemovalOutcome,
    RemovalReport,
    RemovalState,
    RemovalStay,
)

REPORT = TypeAdapter(RemovalReport)


_NAMES = (
    "The activity log, the list of documents and this report keep the names of what was deleted, "
    "and no content."
)
_NO_PERSON = (
    "The activity log and this report keep the names of what was deleted, without the name of the "
    "person and without content. The list of documents says “Removed document”."
)


def make_report(row: RemovalRow, items: Sequence[RemovalItemRow], eraser: Eraser) -> dict[str, Any]:
    deleted = sum(it.outcome in (RemovalOutcome.DELETED, RemovalOutcome.CHANGED) for it in items)
    stays = [stay for it in items for stay in _of_item(row, it)]
    stays += [
        RemovalStay(
            what=it["name"],
            why="The name is in it, and somebody decided that this document stays.",
        )
        for it in row.kept_documents
    ]
    searched_at = row.searched_at or row.asked_at
    stays += [_of_note(NOTE.validate_python(it), searched_at) for it in row.notes]
    if deleted:
        backups = eraser.backups()
        stays.append(RemovalStay(what="Backups", why=backups.says, until=backups.until))
        stays.append(
            RemovalStay(
                what="Names and digests",
                why=_NO_PERSON if row.kind == RemovalKind.PERSON else _NAMES,
            )
        )
    report = RemovalReport(
        searched_at=searched_at,
        is_clean=not any(it.left for it in items),
        deleted=deleted,
        stays=tuple(stays),
    )
    dumped: dict[str, Any] = REPORT.dump_python(report, mode="json")
    return dumped


def _of_note(note: RemovalNote, searched_at: datetime) -> RemovalStay:
    until = None if note.days is None else searched_at + timedelta(days=note.days)
    return RemovalStay(what=note.what, why=note.why, until=until)


def _of_item(row: RemovalRow, it: RemovalItemRow) -> Iterator[RemovalStay]:
    item = ITEM.validate_python(it.found)
    if it.outcome == RemovalOutcome.KEPT:
        yield RemovalStay(
            what=item.name, why="Somebody accepted the risk.", until=_until(row, it.line_id)
        )
    elif it.outcome == RemovalOutcome.LEFT:
        yield RemovalStay(what=item.name, why=" ".join(it.left) or it.detail or "")
    elif it.outcome == RemovalOutcome.NOTED:
        yield RemovalStay(
            what=f"An exported copy of {item.name}",
            why=f"{item.why} The app cannot delete it. Ask whoever has it.",
            since=item.since,
        )
    else:
        for says in it.left:
            yield RemovalStay(what=item.name, why=says)


def _until(row: RemovalRow, line_id: str | None) -> datetime | None:
    line = row.lines.get(line_id or "")
    if line is not None and line["until"]:
        return datetime.fromisoformat(line["until"])
    return row.risk_until


# As a file

_CSS = """
:root{color-scheme:light}
body{margin:0 auto;max-width:60rem;padding:1.5rem;background:#fff;color:#191919;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
h1{font-size:1.6rem;margin:0 0 .25rem}h2{font-size:1.2rem;margin:2rem 0 .5rem}
table{border-collapse:collapse;width:100%;margin:.5rem 0}
th,td{text-align:start;vertical-align:top;padding:.35rem .75rem .35rem 0;
border-bottom:1px solid #e2e2de;overflow-wrap:anywhere}
thead th{overflow-wrap:normal}td{white-space:pre-line}
.quiet{color:#5a5a57}code{font-size:.85rem;overflow-wrap:anywhere}
@media print{body{max-width:none;padding:0}h2{break-after:avoid}tr{break-inside:avoid}}
"""
_POLICY = "default-src 'none'; style-src 'unsafe-inline'"
_KINDS = {
    TouchedKind.DOCUMENT: "Document",
    TouchedKind.DATASET: "Dataset version",
    TouchedKind.VERSION: "Model version",
    TouchedKind.TEST_SET: "Test set",
    TouchedKind.PROMPTS: "Prompts and answers",
    TouchedKind.COPY: "Exported copy",
}
_OUTCOMES = {
    RemovalOutcome.OPEN: "Not done",
    RemovalOutcome.DELETED: "Deleted",
    RemovalOutcome.CHANGED: "Changed",
    RemovalOutcome.KEPT: "Kept, the risk is accepted",
    RemovalOutcome.GONE: "Was deleted before",
    RemovalOutcome.LEFT: "Not deleted completely",
    RemovalOutcome.NOTED: "Outside of the app",
}
_CHOICES = {
    LineChoice.REPLACE: "A new version without the data comes first",
    LineChoice.TAKE_OUT: "Delete the versions, also without a new one",
    LineChoice.KEEP: "Accept the risk",
}
_ENDS = {
    RemovalState.ACCEPTED: "Somebody accepted the risk until the date below.",
    RemovalState.DONE: "The removal has ended.",
    RemovalState.CANCELLED: "The removal was cancelled.",
}


def page_of(removal: Removal) -> str:
    """One HTML file without scripts, that needs no network and no app. Every text is escaped."""
    about, report = removal.about, removal.report
    if report is None:
        raise RemovalNotValidError(
            "This removal has no report yet.", next_step="Wait until it has ended."
        )
    title = f"Removal “{about.title}”"
    clean = (
        "The last search found nothing any more in the active data, apart from what is listed under "
        "“What stays”."
        if report.is_clean
        else "Not everything could be deleted. What is left is listed under “What stays”."
    )
    facts = [
        ("Asked for by", f"{about.asked_by}, {_day(about.asked_at)}"),
        ("Request", removal.request),
        ("Decided by", f"{removal.decided_by}, {_day(removal.decided_at)}")
        if removal.decided_by
        else ("Decided by", "Nobody had to decide"),
        ("Reason", removal.decision_reason or ""),
        ("Risk accepted until", _day(about.risk_until)),
        ("Last search", _day(report.searched_at)),
        ("Ended", " ".join(filter(None, [_day(about.ended_at), removal.end_reason]))),
    ]
    body = [
        f"<h1>{escape(title)}</h1>",
        f"<p>{_ENDS.get(about.state, 'The removal has not ended.')} {clean}</p>",
        _table(("", ""), [it for it in facts if it[1]], has_head=False),
        "<h2>What stays</h2>",
        _table(
            ("What", "Why", "Until", "Since"),
            [(it.what, it.why, _day(it.until), _day(it.since)) for it in report.stays],
        ),
        "<h2>What was found</h2>",
        _table(("What", "Name", "Why", "Result"), map(_cells, removal.items)),
    ]
    if removal.lines:
        body += [
            "<h2>Model lines with versions that stay</h2>",
            _table(
                ("Model line", "Versions", "Decision", "Until"),
                [
                    (
                        it.line_name,
                        str(it.versions),
                        _CHOICES[it.choice] if it.choice else "The risk is accepted",
                        _day(it.until or about.risk_until),
                    )
                    for it in removal.lines
                ],
            ),
        ]
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            f"<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>",
            *body,
            '<p class="quiet">Times are in UTC. The digest is the SHA-256 of the content, so that '
            "whoever has a copy can prove what was deleted.</p>",
            "</main></body></html>\n",
        ]
    )


def _cells(it: RemovalItem) -> tuple[str, ...]:
    result = [_OUTCOMES[it.outcome]]
    if it.at is not None:
        result[0] += f", {_day(it.at)}"
    result += [it.detail or "", *it.left]
    if it.item.digest and it.outcome is RemovalOutcome.DELETED:
        result.append(f"Digest {it.item.digest}")
    if it.certificate_id:
        result.append(f"Certificate {it.certificate_id}")
    name = it.item.name
    if it.item.kind is TouchedKind.DATASET and it.item.total:
        name += f"\n{it.item.count:,} of {amount(it.item.total, 'row')}"
    return (_KINDS[it.item.kind], name, it.item.why, "\n".join(filter(None, result)))


def _table(heads: Sequence[str], rows: Iterable[Sequence[str]], *, has_head: bool = True) -> str:
    head = "".join(f'<th scope="col">{it}</th>' for it in heads)
    lines = []
    for row in rows:
        first, *rest = (escape(it) for it in row)
        lines.append(
            f'<tr><th scope="row">{first}</th>{"".join(f"<td>{it}</td>" for it in rest)}</tr>'
        )
    if not lines:
        return '<p class="quiet">Nothing.</p>'
    return (
        f"<table>{f'<thead><tr>{head}</tr></thead>' if has_head else ''}"
        f"<tbody>{''.join(lines)}</tbody></table>"
    )


def _day(moment: datetime | None) -> str:
    return "" if moment is None else f"{moment:%Y-%m-%d %H:%M}"
