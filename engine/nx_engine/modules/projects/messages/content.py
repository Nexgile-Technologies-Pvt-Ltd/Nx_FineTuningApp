"""One message: what stands in it, and how it looks as an email, in Slack, in Teams and for a program."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

from nx_engine.modules.projects.messages.what import About, Happening
from nx_engine.modules.projects.periods import read_zone

OPEN_PAGE = "/api/v1/projects/messages/open"
SCHEME = "nx-finetuningapp"
"""The desktop app opens these links itself (asked for in #3)."""
MOST_LINES = 20
"""A message with more groups than this names the first ones, and says how many are left out (proposed)."""

_ONE = {
    About.APPROVAL: "Waiting for a decision",
    About.FAILURE: "Failed",
    About.DRIFT: "Drift",
    About.BUDGET: "Budgets",
}
_COUNTED = {
    About.APPROVAL: ("decision", "decisions"),
    About.FAILURE: ("failure", "failures"),
    About.DRIFT: ("change in a live model", "changes in live models"),
    About.BUDGET: ("budget", "budgets"),
}
# Where each kind is found when a link does not open. The words are those of the menu.
_MENU = {
    About.APPROVAL: "Decisions",
    About.FAILURE: "Home",
    About.DRIFT: "Live checks",
    About.BUDGET: "Costs",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Line:
    """One or more things of the same kind in the same place."""

    about: str
    title: str
    reason: str
    count: int
    place: str
    """Project and model line, or empty for the whole workspace."""
    path: str
    at: datetime
    """The newest one."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Content:
    subject: str
    lines: tuple[Line, ...]
    left_out: int
    footer: str
    time_zone: str

    def as_json(self) -> dict[str, Any]:
        """To keep it, so that a second try sends the same."""
        kept = asdict(self)
        kept["lines"] = [line | {"at": line["at"].isoformat()} for line in kept["lines"]]
        return kept

    @classmethod
    def from_json(cls, kept: Mapping[str, Any]) -> Content:
        lines = tuple(
            Line(**(line | {"at": datetime.fromisoformat(line["at"])})) for line in kept["lines"]
        )
        rest: dict[str, Any] = {name: value for name, value in kept.items() if name != "lines"}
        return cls(lines=lines, **rest)


def compose(happenings: Sequence[tuple[Happening, str]], *, person: str, time_zone: str) -> Content:
    """Make one message of everything that waits. The text beside each one names its place."""
    groups: dict[tuple[str, str, str], list[Happening]] = {}
    for one, place in happenings:
        groups.setdefault((one.about, one.title, place), []).append(one)
    order = list(About)
    lines = []
    for (about, title, place), same in groups.items():
        newest = max(same, key=lambda it: it.at)
        lines.append(
            Line(
                about=about,
                title=title,
                # Two failures can have two reasons, and then neither speaks for both.
                reason=newest.reason if len({it.reason for it in same}) == 1 else "",
                count=len(same),
                place=place,
                path=newest.path,
                at=newest.at,
            )
        )
    lines.sort(key=lambda it: (order.index(About(it.about)), -it.count, -it.at.timestamp()))
    who = f"{person}, you get this" if person else "You get this"
    return Content(
        subject=_subject(lines),
        lines=tuple(lines[:MOST_LINES]),
        left_out=len(lines[MOST_LINES:]),
        footer=f"{who} because of a rule in Nx FineTuningApp. An admin of the app can change it "
        "under “Messages”.",
        time_zone=time_zone,
    )


def _subject(lines: Sequence[Line]) -> str:
    if len(lines) == 1:
        (line,) = lines
        return " ".join(filter(None, [_title(line), f"({line.place})" if line.place else ""]))
    counts = {about: sum(it.count for it in lines if it.about == about) for about in About}
    parts = [
        f"{count} {_COUNTED[about][count != 1]}" for about, count in counts.items() if count > 0
    ]
    return f"Nx FineTuningApp: {', '.join(parts)}"


def _title(line: Line) -> str:
    return line.title if line.count == 1 else f"{line.title}, {line.count} times"


def link(path: str, server: str | None) -> str:
    """The address behind a line. The path stands behind `#`, which a browser never sends to a server."""
    if server:
        return f"{server.rstrip('/')}{OPEN_PAGE}#{quote(path, safe='/?=&')}"
    return f"{SCHEME}://open?path={quote(path, safe='')}"


# --- For each service --------------------------------------------------------------------------------


def as_text(content: Content, server: str | None) -> str:
    """For an email. Only text, so nothing is loaded, and every program can show and read it out."""
    parts = []
    for about, lines in _by_kind(content):
        parts.append(f"{_ONE[about].upper()}\n")
        for line in lines:
            parts.append(f"* {_sentence(line, content)}\n  {link(line.path, server)}\n")
    return "\n".join([*parts, *_end(content), _help(content, server)])


def as_slack(content: Content, server: str | None) -> dict[str, Any]:
    """https://docs.slack.dev/messaging/formatting-message-text"""
    parts = [f"*{_slack(content.subject)}*"]
    for _, lines in _by_kind(content):
        for line in lines:
            where = link(line.path, server)
            opens = f"<{where}|Open>" if server else _slack(where)
            parts.append(f"• {_slack(_sentence(line, content))} {opens}")
    parts += [_slack(text) for text in (*_end(content), _help(content, server))]
    return {"text": "\n".join(parts), "unfurl_links": False}


def as_teams(content: Content, server: str | None) -> dict[str, Any]:
    """An Adaptive Card, as the Workflows app of Teams takes it.

    https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/connectors-using
    """
    body = [_block(_markdown(content.subject), weight="Bolder", size="Medium")]
    for _, lines in _by_kind(content):
        for line in lines:
            where = link(line.path, server)
            opens = f"[Open]({where})" if server else _markdown(where)
            body.append(_block(f"{_markdown(_sentence(line, content))} {opens}"))
    body += [
        _block(_markdown(text), isSubtle=True) for text in (*_end(content), _help(content, server))
    ]
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.2",
        "body": body,
    }
    kind = "application/vnd.microsoft.card.adaptive"
    return {
        "type": "message",
        "attachments": [{"contentType": kind, "contentUrl": None, "content": card}],
    }


def as_data(content: Content, server: str | None, *, at: datetime) -> dict[str, Any]:
    """For a program, in the form that Standard Webhooks proposes: type, timestamp and data."""
    return {
        "type": "nx.needs_attention",
        "timestamp": at.isoformat(),
        "data": {
            "summary": content.subject,
            "items": [
                {
                    "about": line.about,
                    "title": line.title,
                    "reason": line.reason,
                    "count": line.count,
                    "place": line.place,
                    "at": line.at.isoformat(),
                    "link": link(line.path, server),
                }
                for line in content.lines
            ],
            "left_out": content.left_out,
        },
    }


def _by_kind(content: Content) -> list[tuple[About, list[Line]]]:
    found = [(about, [it for it in content.lines if it.about == about]) for about in About]
    return [(about, lines) for about, lines in found if lines]


def _sentence(line: Line, content: Content) -> str:
    at = line.at.astimezone(read_zone(content.time_zone))
    when = f"{at:%Y-%m-%d %H:%M} ({content.time_zone})"
    head = ": ".join(filter(None, [line.place, _title(line)]))
    return " ".join(filter(None, [f"{head}.", line.reason, f"{when}."]))


def _end(content: Content) -> list[str]:
    if not content.left_out:
        return []
    return [f"There are {content.left_out} more. Open the app to see them all."]


def _help(content: Content, server: str | None) -> str:
    kinds = [about for about, _ in _by_kind(content)]
    places = " and ".join(f"“{_MENU[about]}”" for about in kinds)
    without = "" if server or not places else f"If the link does not open, look under {places}. "
    return f"{without}{content.footer}"


def _slack(text: str) -> str:
    """Slack reads only these three characters as its own."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _markdown(text: str) -> str:
    return re.sub(r"([\\`*_\[\]()~#])", r"\\\1", text)


def _block(text: str, **look: Any) -> dict[str, Any]:
    return {"type": "TextBlock", "text": text, "wrap": True, **look}
