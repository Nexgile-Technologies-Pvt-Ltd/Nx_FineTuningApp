"""Routes for messages by email, Slack, Teams and webhook (WS-7)."""

from __future__ import annotations

from datetime import time
from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse
from pydantic import Field

from nx_engine.contracts.projects import ProjectsError
from nx_engine.contracts.security import Secret
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .messages import page as open_page
from .messages.content import Content
from .messages.post import MessageState
from .messages.senders import ChannelKind, MailSecurity, SendError
from .messages.service import current
from .messages.settings import ChannelDraft, RuleDraft
from .messages.what import About
from .models import ChannelRow, MessageRow, RuleRow

router = APIRouter(prefix="/messages")

_ADMINS = {"x-right": "manage everywhere"}

Clock = Annotated[
    str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="Hours and minutes: `22:00`.")
]
Hidden = Annotated[
    str,
    Field(max_length=4000, description="Never shown again. Empty: the saved one stays."),
]


class MessageChannel(ContractModel):
    """A service that takes messages, and how it does. Never its password or secret address."""

    id: Id
    kind: ChannelKind
    name: str
    is_on: bool
    host: str
    port: int
    security: MailSecurity | None
    """Only for email, like the next two."""
    sender: str | None
    user: str | None
    failing_since: UtcDatetime | None
    """Set while messages do not go out."""
    is_stopped: bool
    """Nothing is tried any more until somebody changes the settings."""
    next_try_at: UtcDatetime | None
    error: str | None
    next_step: str | None
    last_sent_at: UtcDatetime | None


class MessageChannelDraft(ContractModel):
    kind: ChannelKind
    name: str = Field(max_length=100)
    is_on: bool = True
    host: str = Field(default="", max_length=253, description="For email: the mail server.")
    port: int = Field(default=587, ge=1, le=65535)
    security: MailSecurity = MailSecurity.STARTTLS
    sender: str = Field(default="", max_length=254, description="The address that mails come from.")
    user: str = Field(default="", max_length=254)
    password: Hidden = ""
    url: Hidden = ""
    allow: str = Field(
        default="",
        max_length=300,
        description="The address that the user saw and allowed, such as `hooks.example.com:443`.",
    )
    allow_internal: bool = Field(
        default=False, description="The user also knows that it is inside the network."
    )
    session_only: bool = Field(
        default=False, description="Keep the password in memory, when there is no secret store."
    )


class NewMessageChannel(ContractModel):
    channel: MessageChannel
    signing_key: str | None
    """For a webhook. The receiver needs it to check who sent a message. It is shown only now."""


class MessageTest(ContractModel):
    address: str = Field(default="", max_length=254, description="Only for email.")


class MessageRule(ContractModel):
    """Who hears about what."""

    id: Id
    channel_id: Id
    project_id: Id | None
    """Empty stands for every project."""
    person_id: str | None
    person_name: str
    address: str
    about: list[About]
    time_zone: str
    quiet_from: Clock | None
    quiet_until: Clock | None
    summary_at: Clock | None
    is_on: bool


class MessageRuleDraft(ContractModel):
    channel_id: Id
    project_id: Id | None = None
    person_id: str | None = Field(default=None, max_length=200, description="On the team server.")
    person_name: str = Field(default="", max_length=200)
    address: str = Field(default="", max_length=254)
    about: list[About] = Field(max_length=10)
    time_zone: str = Field(default="UTC", max_length=100)
    quiet_from: Clock | None = None
    quiet_until: Clock | None = None
    summary_at: Clock | None = Field(
        default=None, description="Send one message a day at this time, and no others."
    )
    is_on: bool = True


class MessagePerson(ContractModel):
    id: str
    name: str
    email: str | None


class MessagePeople(ContractModel):
    has_list: bool
    """True on the team server: people come from the login service, and nobody types an address."""
    people: list[MessagePerson]


class SentMessage(ContractModel):
    """One message, and whether it arrived."""

    id: Id
    channel_id: Id
    channel_name: str
    person_name: str
    address: str
    summary: str
    item_count: int
    state: MessageState
    error: str | None
    next_step: str | None
    created_at: UtcDatetime
    ended_at: UtcDatetime | None


class TestNotSentError(ProjectsError):
    code = "projects.message_test_failed"
    status = 502


# --- Channels --------------------------------------------------------------------------------------


@router.get("/channels", openapi_extra=_ADMINS)
def list_message_channels() -> list[MessageChannel]:
    """Return the services that take messages, and whether each one works."""
    return [_channel(row) for row in current().settings.channels()]


@router.post(
    "/channels",
    status_code=201,
    openapi_extra=_ADMINS
    | {"x-audit": ["projects.message_channel_added", "security.address_allowed"]},
)
def add_message_channel(body: MessageChannelDraft) -> NewMessageChannel:
    """Add a service. An address that nobody has allowed is refused until the user says yes to it."""
    made = current().settings.add_channel(_channel_draft(body))
    return NewMessageChannel(channel=_channel(made.row), signing_key=made.signing_key)


@router.put(
    "/channels/{channel_id}",
    openapi_extra=_ADMINS
    | {"x-audit": ["projects.message_channel_changed", "security.address_allowed"]},
)
def change_message_channel(channel_id: Id, body: MessageChannelDraft) -> MessageChannel:
    """Change a service. What it could not deliver goes out when it works again."""
    return _channel(current().settings.change_channel(channel_id, _channel_draft(body)))


@router.delete(
    "/channels/{channel_id}",
    status_code=204,
    openapi_extra=_ADMINS | {"x-audit": ["projects.message_channel_deleted"]},
)
def delete_message_channel(channel_id: Id) -> None:
    """Delete a service with its rules, and what still waits for it."""
    current().settings.delete_channel(channel_id)


@router.post(
    "/channels/{channel_id}/test",
    status_code=204,
    openapi_extra=_ADMINS | {"x-audit": ["projects.message_test_sent"]},
)
def test_message_channel(channel_id: Id, body: MessageTest) -> None:
    """Send one test message now. The error says why it did not work."""
    try:
        current().post.test(channel_id, body.address.strip())
    except SendError as error:
        raise TestNotSentError(error.detail, next_step=error.next_step) from None


# --- Rules -----------------------------------------------------------------------------------------


@router.get("/rules", openapi_extra=_ADMINS)
def list_message_rules(page: PageQuery) -> Page[MessageRule]:
    """Return who hears about what, the newest first."""
    rows = current().settings.rules(page)
    return Page(items=[_rule(row) for row in rows.items], next_cursor=rows.next_cursor)


@router.post(
    "/rules",
    status_code=201,
    openapi_extra=_ADMINS | {"x-audit": ["projects.message_rule_added"]},
)
def add_message_rule(body: MessageRuleDraft) -> MessageRule:
    """Add a rule. It covers what happens from now on."""
    return _rule(current().settings.add_rule(_rule_draft(body)))


@router.put(
    "/rules/{rule_id}", openapi_extra=_ADMINS | {"x-audit": ["projects.message_rule_changed"]}
)
def change_message_rule(rule_id: Id, body: MessageRuleDraft) -> MessageRule:
    """Change a rule. What already waits goes out at the time that was set before."""
    return _rule(current().settings.change_rule(rule_id, _rule_draft(body)))


@router.delete(
    "/rules/{rule_id}",
    status_code=204,
    openapi_extra=_ADMINS | {"x-audit": ["projects.message_rule_deleted"]},
)
def delete_message_rule(rule_id: Id) -> None:
    """Delete a rule. What still waits for it is not sent."""
    current().settings.delete_rule(rule_id)


@router.get("/people", openapi_extra=_ADMINS)
def list_message_people(
    project_id: Annotated[Id | None, Query(description="Left out: every project.")] = None,
) -> MessagePeople:
    """Return who can get messages about a project. Only the team server has such a list."""
    people = current().people
    found = people.in_project(project_id) if people.has_list else []
    return MessagePeople(
        has_list=people.has_list,
        people=[MessagePerson(id=one.id, name=one.name, email=one.email) for one in found],
    )


# --- What was sent ---------------------------------------------------------------------------------


@router.get("/sent", openapi_extra=_ADMINS)
def list_sent_messages(
    page: PageQuery,
    not_delivered: Annotated[
        bool, Query(description="Only those that did not arrive, or perhaps not.")
    ] = False,
) -> Page[SentMessage]:
    """Return the messages of the last 90 days, the newest first."""
    found = current().post.messages(page, only_not_delivered=not_delivered)
    return Page(
        items=[_sent(row, name) for row, name in found.items], next_cursor=found.next_cursor
    )


@router.post(
    "/sent/{message_id}/again",
    status_code=202,
    openapi_extra=_ADMINS | {"x-audit": ["projects.message_sent_again"]},
)
def send_message_again(message_id: Id) -> None:
    """Send a message again that did not arrive."""
    current().post.send_again(message_id)


@router.get(
    "/open",
    response_class=HTMLResponse,
    responses={200: {"description": "How to open the link.", "content": {"text/html": {}}}},
    openapi_extra={"x-right": "everyone"},
)
def open_message_link() -> HTMLResponse:
    """Say how to get to the page behind a link, on a computer without the app."""
    return open_page.page()


# --- Between the two -------------------------------------------------------------------------------


def _channel(row: ChannelRow) -> MessageChannel:
    security = row.settings.get("security")
    return MessageChannel(
        id=row.id,
        kind=ChannelKind(row.kind),
        name=row.name,
        is_on=row.is_on,
        host=row.settings["host"],
        port=row.settings["port"],
        security=MailSecurity(security) if security else None,
        sender=row.settings.get("sender"),
        user=row.settings.get("user"),
        failing_since=row.failing_since,
        is_stopped=row.is_stopped,
        next_try_at=row.next_try_at,
        error=row.error,
        next_step=row.next_step,
        last_sent_at=row.last_sent_at,
    )


def _channel_draft(body: MessageChannelDraft) -> ChannelDraft:
    return ChannelDraft(
        kind=body.kind,
        name=body.name,
        is_on=body.is_on,
        host=body.host,
        port=body.port,
        security=body.security,
        sender=body.sender,
        user=body.user,
        password=Secret(body.password) if body.password else None,
        url=Secret(body.url) if body.url.strip() else None,
        allow=body.allow,
        allow_internal=body.allow_internal,
        session_only=body.session_only,
    )


def _rule(row: RuleRow) -> MessageRule:
    return MessageRule(
        id=row.id,
        channel_id=row.channel_id,
        project_id=row.project_id,
        person_id=row.person_id,
        person_name=row.person_name,
        address=row.address,
        about=[About(one) for one in row.about],
        time_zone=row.time_zone,
        quiet_from=row.quiet_from,
        quiet_until=row.quiet_until,
        summary_at=row.summary_at,
        is_on=row.is_on,
    )


def _rule_draft(body: MessageRuleDraft) -> RuleDraft:
    def read(text: str | None) -> time | None:
        return time.fromisoformat(text) if text else None

    return RuleDraft(
        channel_id=body.channel_id,
        about=body.about,
        project_id=body.project_id,
        person_id=body.person_id,
        person_name=body.person_name,
        address=body.address,
        time_zone=body.time_zone,
        quiet_from=read(body.quiet_from),
        quiet_until=read(body.quiet_until),
        summary_at=read(body.summary_at),
        is_on=body.is_on,
    )


def _sent(row: MessageRow, channel_name: str) -> SentMessage:
    return SentMessage(
        id=row.id,
        channel_id=row.channel_id,
        channel_name=channel_name,
        person_name=row.person_name,
        address=row.address,
        summary=Content.from_json(row.content).subject,
        item_count=row.count,
        state=MessageState(row.state),
        error=row.error,
        next_step=row.next_step,
        created_at=row.created_at,
        ended_at=row.ended_at,
    )
