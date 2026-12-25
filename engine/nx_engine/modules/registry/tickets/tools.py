"""What the app asks of a ticket tool, and how it speaks to one."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

import httpx

from nx_engine.contracts.security import EgressRefusedError

TIMEOUT_SECONDS = 20.0
MOST_BYTES = 5_000_000
"""An answer about one ticket is a few thousand bytes."""


class ToolKind(StrEnum):
    JIRA = "jira"
    SERVICENOW = "servicenow"


TOOL_NAMES = {ToolKind.JIRA: "Jira", ToolKind.SERVICENOW: "ServiceNow"}


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolSettings:
    kind: ToolKind
    url: str
    """Without a slash at the end, for example https://bank.atlassian.net"""
    account: str
    """The email of the account in Jira Cloud, or the user name in ServiceNow. Empty for Jira
    Data Center, where the access token says who it is."""
    place: str
    """The key of the Jira project, or the ServiceNow table."""
    ticket_type: str = ""
    """The name of the issue type in Jira."""
    approved_status: str = ""
    refused_status: str = ""
    """The statuses in Jira that mean yes and no. ServiceNow has approvals of its own."""
    group: str = ""
    """The assignment group in ServiceNow."""

    @property
    def name(self) -> str:
        return TOOL_NAMES[self.kind]

    @property
    def is_data_center(self) -> bool:
        return self.kind is ToolKind.JIRA and not self.account


@dataclass(frozen=True, slots=True, kw_only=True)
class NewTicket:
    code: str
    """Stands in the ticket, so that it can be found again when an answer got lost."""
    title: str
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TicketRef:
    id: str
    key: str
    """What people call it: PAY-12 or CHG0030012."""
    url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TicketPerson:
    id: str
    """The ID of the account in the tool. It stays when the name or the mail changes."""
    name: str
    mail: str | None
    """None when the tool does not show it."""
    is_person: bool = True
    """False for the account of a program."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TicketAnswer:
    is_approved: bool
    person: TicketPerson
    at: datetime
    problem: str | None = None
    """Why this answer cannot count, whoever gave it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TicketState:
    status: str
    answers: tuple[TicketAnswer, ...]


class TicketToolError(Exception):
    """The tool did not do what was asked."""

    def __init__(self, detail: str, *, next_step: str, wait_seconds: float | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step
        self.wait_seconds = wait_seconds
        """How long the tool asks to be left alone."""


class ToolDownError(TicketToolError):
    """It may work again by itself."""


class ToolRefusedError(TicketToolError):
    """Somebody has to change something in the tool or in the settings."""


class TicketGoneError(TicketToolError):
    """Only this ticket is missing, the tool works."""


class TicketTool(Protocol):
    def check(self) -> None:
        """Try the address, the account, and each name in the settings. Changes nothing."""
        ...

    def create(self, ticket: NewTicket) -> TicketRef: ...

    def find(self, code: str) -> TicketRef | None:
        """A ticket that was made although its answer never arrived."""
        ...

    def read(self, ticket: TicketRef) -> TicketState: ...

    def comment(self, ticket: TicketRef, text: str) -> None: ...


type OpenTool = Callable[[ToolSettings, str], TicketTool]
"""Gets the settings and the password or token."""


class Http:
    """Calls to one tool. Each problem becomes a sentence for a person. The text of an answer goes
    through ``mask`` first, and only a short part of it is shown."""

    def __init__(self, client: httpx.Client, settings: ToolSettings, mask: Callable[[str], str]):
        self._client = client
        self._url = settings.url
        self._name = settings.name
        self._mask = mask

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, object] | None = None,
        params: Mapping[str, str] | None = None,
    ) -> Any:
        try:
            with self._client.stream(
                method, self._url + path, json=body, params=params, timeout=TIMEOUT_SECONDS
            ) as answer:
                content = self._read(answer)
        except EgressRefusedError as error:
            raise ToolRefusedError(error.detail, next_step=error.next_step) from error
        except httpx.HTTPError as error:
            raise ToolDownError(
                f"{self._name} did not answer ({type(error).__name__}).",
                next_step="The app tries again by itself. Decide here if it cannot wait.",
            ) from error
        if not answer.is_success:
            raise self._problem(answer, content)
        try:
            return json.loads(content) if content else None
        except ValueError as error:
            raise self._unknown() from error

    def _read(self, answer: httpx.Response) -> bytes:
        content = bytearray()
        for part in answer.iter_bytes():
            content += part
            if len(content) > MOST_BYTES:
                raise self._unknown()
        return bytes(content)

    def _unknown(self) -> ToolDownError:
        return ToolDownError(
            f"This address answers, but not like {self._name}.",
            next_step=f"Check the address, and open it in a browser. {self._name} may be asleep "
            "or under repair.",
        )

    def _problem(self, answer: httpx.Response, content: bytes) -> TicketToolError:
        status, name = answer.status_code, self._name
        if status == 429 or status >= 500:
            return ToolDownError(
                f"{name} is busy or broken at the moment (error {status}).",
                next_step="The app tries again by itself. Decide here if it cannot wait.",
                wait_seconds=_wait(answer.headers.get("retry-after")),
            )
        if status == 401:
            return ToolRefusedError(
                f"{name} did not accept the account or its password.",
                next_step="Enter both again in the settings for tickets.",
            )
        said = self._mask(_message(content))
        if status == 403:
            return ToolRefusedError(
                f"The account may not do this in {name}.{said}",
                next_step=f"Ask an admin of {name} to give the account the right for it.",
            )
        if status == 404:
            return TicketGoneError(
                f"{name} does not find this, or does not show it to the account.{said}",
                next_step="Look for it there, and check the rights of the account.",
            )
        return ToolRefusedError(
            f"{name} refused the request (error {status}).{said}",
            next_step="Check the settings for tickets.",
        )


def moment(text: object) -> datetime:
    """Jira writes 2026-12-25T10:00:00.000+0000, ServiceNow writes 2026-12-25 10:00:00 in UTC."""
    if not isinstance(text, str):
        raise ValueError("no time")
    at = datetime.fromisoformat(text)
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _wait(header: str | None) -> float | None:
    try:
        return max(0.0, float(header or ""))
    except ValueError:
        return None


def _message(content: bytes) -> str:
    """What Jira ("errorMessages", "errors") or ServiceNow ("error.message") says."""
    try:
        found = json.loads(content)
    except ValueError:
        return ""
    parts: list[object] = []
    if isinstance(found, dict):
        messages, errors = found.get("errorMessages"), found.get("errors")
        parts += messages if isinstance(messages, list) else []
        parts += errors.values() if isinstance(errors, dict) else []
        error = found.get("error")
        parts += [error.get("message"), error.get("detail")] if isinstance(error, dict) else []
    text = " ".join(" ".join(str(it) for it in parts if it).split())
    return f" It says: “{text[:200]}”" if text else ""
