"""Jira Cloud and Jira Data Center.

Both understand version 2 of the REST API. The answer to a ticket is its status: whoever moved it
to the status for "approved" has approved it. The links to the documentation are in
docs/decisions/E17.7.md.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from nx_engine.modules.registry.tickets.tools import (
    Http,
    NewTicket,
    TicketAnswer,
    TicketGoneError,
    TicketPerson,
    TicketRef,
    TicketState,
    ToolDownError,
    ToolRefusedError,
    ToolSettings,
    moment,
)

PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,254}")
_API = "/rest/api/2"
_MARKUP = re.compile(r"([\\{}\[\]*_^~!|#?])")
"""Without "-", because PAY-12 has to stay a link to that ticket."""
_LONGEST_TITLE = 255


class Jira:
    def __init__(self, http: Http, settings: ToolSettings) -> None:
        self._http = http
        self._settings = settings

    @property
    def _is_cloud(self) -> bool:
        return bool(self._settings.account)

    def check(self) -> None:
        self._http.call("GET", f"{_API}/myself")
        place = self._settings.place
        try:
            types = self._http.call("GET", f"{_API}/project/{place}/statuses")
        except TicketGoneError as error:
            raise ToolRefusedError(
                f"Jira does not show a project “{place}” to this account.",
                next_step="Check the key of the project, and the rights of the account.",
            ) from error
        found = {str(it["name"]): [str(one["name"]) for one in it["statuses"]] for it in types}
        statuses = _find(found, self._settings.ticket_type)
        if statuses is None:
            raise ToolRefusedError(
                f"The project {place} has no issue type “{self._settings.ticket_type}”.",
                next_step=f"Choose one of these: {', '.join(found)}.",
            )
        for wanted in (self._settings.approved_status, self._settings.refused_status):
            if not any(_same(wanted, status) for status in statuses):
                raise ToolRefusedError(
                    f"The issue type “{self._settings.ticket_type}” has no status “{wanted}”.",
                    next_step=f"Choose one of these: {', '.join(statuses)}.",
                )

    def create(self, ticket: NewTicket) -> TicketRef:
        code = f" ({ticket.code})"
        made = self._http.call(
            "POST",
            f"{_API}/issue",
            body={
                "fields": {
                    "project": {"key": self._settings.place},
                    "issuetype": {"name": self._settings.ticket_type},
                    "summary": " ".join(ticket.title.split())[: _LONGEST_TITLE - len(code)] + code,
                    "description": plain(ticket.text),
                }
            },
        )
        return self._ref(made)

    def find(self, code: str) -> TicketRef | None:
        found = self._http.call(
            "GET",
            f"{_API}/search/jql" if self._is_cloud else f"{_API}/search",
            params={
                "jql": f'project = "{self._settings.place}" AND summary ~ "{code}"',
                "fields": "summary",
                "maxResults": "1",
            },
        )
        issues = found.get("issues") or []
        return self._ref(issues[0]) if issues else None

    def read(self, ticket: TicketRef) -> TicketState:
        issue = self._http.call(
            "GET", f"{_API}/issue/{ticket.id}", params={"fields": "status", "expand": "changelog"}
        )
        try:
            status = str(issue["fields"]["status"]["name"])
            return TicketState(status=status, answers=self._answers(status, issue["changelog"]))
        except (KeyError, TypeError, ValueError) as error:
            raise _strange() from error

    def _answers(self, status: str, changelog: Mapping[str, Any]) -> tuple[TicketAnswer, ...]:
        """Only the status of now counts. Whoever moved the ticket on, or back, took the answer
        of before away."""
        if _same(status, self._settings.approved_status):
            is_approved = True
        elif _same(status, self._settings.refused_status):
            is_approved = False
        else:
            return ()
        moves = [
            (moment(change["created"]), change.get("author"))
            for change in changelog["histories"]
            for item in change["items"]
            if item.get("field") == "status" and _same(str(item.get("toString")), status)
        ]
        if not moves:
            return ()  # it was made in this status, so nobody answered
        at, author = max(moves, key=lambda move: move[0])
        return (TicketAnswer(is_approved=is_approved, person=_person(author), at=at),)

    def comment(self, ticket: TicketRef, text: str) -> None:
        self._http.call("POST", f"{_API}/issue/{ticket.id}/comment", body={"body": plain(text)})

    def _ref(self, issue: Any) -> TicketRef:
        try:
            key = str(issue["key"])
            return TicketRef(id=_id(issue["id"]), key=key, url=f"{self._settings.url}/browse/{key}")
        except (KeyError, TypeError, ValueError) as error:
            raise _strange() from error


def plain(text: str) -> str:
    """Names in the text come from documents and people. Without this, Jira would read
    “[here|https://…]” as a link and “{noformat}” as a command."""
    return _MARKUP.sub(r"\\\1", text)


def _person(author: Any) -> TicketPerson:
    """Cloud has an ``accountId``, Data Center has ``key`` and ``name``. A change by a rule or a
    program has the account type "app", or no author."""
    known = author if isinstance(author, dict) else {}
    found = known.get("accountId") or known.get("key") or known.get("name")
    return TicketPerson(
        id=str(found or ""),
        name=str(known.get("displayName") or found or "Somebody"),
        mail=str(known["emailAddress"]) if known.get("emailAddress") else None,
        is_person=bool(found) and known.get("accountType", "atlassian") != "app",
    )


def _id(value: object) -> str:
    text = str(value)
    if not text.isdecimal():
        raise ValueError("the ID of an issue is a number")
    return text


def _same(one: str, other: str) -> bool:
    return one.strip().casefold() == other.strip().casefold()


def _find(found: Mapping[str, list[str]], name: str) -> list[str] | None:
    return next((it for key, it in found.items() if _same(key, name)), None)


def _strange() -> ToolDownError:
    return ToolDownError(
        "Jira answered in a way that the app does not understand.",
        next_step="Decide in the app, and report this answer of Jira.",
    )
