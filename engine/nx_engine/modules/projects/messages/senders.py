"""Hands one message to one service, and says what went wrong in words that a person can act on.

Nothing here tries again. `post.py` decides that from the kind of error.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib  # egress: only inside egress.connection()
import socket
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from enum import StrEnum
from typing import Any, NoReturn
from urllib.parse import urlsplit

import httpx

from nx_engine.contracts.security import Egress, EgressPurpose, EgressRefusedError
from nx_engine.modules.projects.messages.content import (
    Content,
    as_data,
    as_slack,
    as_teams,
    as_text,
)

SECONDS = 10.0
"""So long a service may take for each step (proposed)."""
KEY_PREFIX = "whsec_"
LARGEST_ANSWER = 2_000


class ChannelKind(StrEnum):
    EMAIL = "email"
    SLACK = "slack"
    TEAMS = "teams"
    WEBHOOK = "webhook"


class MailSecurity(StrEnum):
    STARTTLS = "starttls"
    TLS = "tls"


@dataclass(frozen=True, slots=True, kw_only=True)
class Mailbox:
    """The mail server that sends for the app."""

    host: str
    port: int
    security: MailSecurity
    sender: str
    user: str = ""
    password: str = ""

    @property
    def url(self) -> str:
        scheme = "smtps" if self.security is MailSecurity.TLS else "smtp"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{scheme}://{host}:{self.port}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Hook:
    """An address that takes a message. For Slack and Teams, whoever knows it can write there."""

    kind: ChannelKind
    url: str
    key: str = ""
    """Signs what goes to a webhook."""


type Channel = Mailbox | Hook


class SendError(Exception):
    """The service cannot be reached now, or is too busy. Try again later."""

    def __init__(self, detail: str, next_step: str, *, wait: timedelta | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step
        self.wait = wait


class SetupError(SendError):
    """It will not work until somebody changes the settings. Trying again could lock the account."""


class NobodyThereError(SendError):
    """The service works, and does not know this person."""


class UnclearError(SendError):
    """The message may have arrived. Sending it again could tell somebody the same thing twice."""


def send(
    channel: Channel, egress: Egress, content: Content, *, to: str, message_id: str, now: datetime,
    server: str | None,
) -> None:  # fmt: skip
    """Send it once. Raises SendError or one of its kinds."""
    try:
        if isinstance(channel, Mailbox):
            _mail(channel, egress, _letter(channel, content, to, message_id, now, server), to)
        else:
            _post(channel, egress, content, message_id, now, server)
    except EgressRefusedError as error:
        # An address inside the network ends here too, unless somebody allowed it by hand.
        raise SetupError(error.detail, error.next_step) from None


# --- Slack, Teams and webhooks -----------------------------------------------------------------------

_SLACK_SAYS = {
    "no_service": "Slack has switched this webhook off, or it was removed.",
    "no_active_hooks": "Slack has switched this webhook off.",
    "invalid_token": "Slack does not know this address any more.",
    "channel_is_archived": "The Slack channel is archived.",
    "channel_not_found": "The Slack channel is gone.",
    "action_prohibited": "An admin of Slack does not allow messages to this channel.",
    "posting_to_general_channel_denied": "An admin of Slack does not allow messages to this channel.",
    "team_disabled": "This Slack workspace is not in use any more.",
}
_NEW_ADDRESS = "Make a new webhook there, and enter its address here."
_LOOK_THERE = "Look at the service itself. The app tries again by itself."


def _post(
    hook: Hook, egress: Egress, content: Content, message_id: str, now: datetime, server: str | None
) -> None:
    headers = {"content-type": "application/json", "user-agent": "NxFineTuningApp"}
    if hook.kind is ChannelKind.SLACK:
        body = _json(as_slack(content, server))
    elif hook.kind is ChannelKind.TEAMS:
        body = _json(as_teams(content, server))
    else:
        body = _json(as_data(content, server, at=now))
        headers |= signed(hook.key, message_id, now, body)
    host = urlsplit(hook.url).hostname or "the service"
    try:
        # A redirect could lead anywhere, so the address has to be the right one.
        with (
            egress.client(
                EgressPurpose.NOTIFICATION, timeout=SECONDS, follow_redirects=False
            ) as http,
            http.stream("POST", hook.url, content=body, headers=headers) as response,
        ):
            said = _first_part(response)
            status, asked = response.status_code, response.headers.get("retry-after")
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError):
        raise SendError(f"{host} did not answer.", _LOOK_THERE) from None
    except httpx.TransportError:
        if hook.kind is ChannelKind.WEBHOOK:
            # It carries the ID of the message, so a program can tell that it comes a second time.
            raise SendError(f"{host} took too long to answer.", _LOOK_THERE) from None
        raise UnclearError(
            f"{host} took the message and did not say whether it arrived.",
            "Look there. If it is not there, send it again here.",
        ) from None
    _check_answer(hook.kind, host, status, said, asked)


def _first_part(response: httpx.Response) -> str:
    """An answer can be endless. The words that matter come first."""
    read = b""
    for part in response.iter_bytes():
        read += part
        if len(read) >= LARGEST_ANSWER:
            break
    return read[:LARGEST_ANSWER].decode("utf-8", "replace").strip()


def _check_answer(kind: ChannelKind, host: str, status: int, said: str, asked: str | None) -> None:
    if kind is ChannelKind.TEAMS and "returned HTTP error 429" in said:
        status = 429  # Teams says so in the text of a good answer.
    if 200 <= status < 300:
        return
    if kind is ChannelKind.SLACK and said in _SLACK_SAYS:
        raise SetupError(_SLACK_SAYS[said], _NEW_ADDRESS)
    if status == 429:
        raise SendError(f"{host} has too many messages now.", _LOOK_THERE, wait=_seconds(asked))
    if status in (404, 410):
        raise SetupError(f"{host} does not know this address any more.", _NEW_ADDRESS)
    if status in (401, 403):
        raise SetupError(f"{host} does not let the app in (error {status}).", _NEW_ADDRESS)
    if 300 <= status < 400:
        raise SetupError(
            f"{host} sends the app to another address.", "Enter the new address of the service."
        )
    if status < 500 and status != 408:
        raise SetupError(
            f"{host} does not take the message (error {status}).",
            "Check that the address belongs to the service that you chose.",
        )
    raise SendError(f"{host} has a problem (error {status}).", _LOOK_THERE, wait=_seconds(asked))


def _seconds(text: str | None) -> timedelta | None:
    return timedelta(seconds=min(int(text), 86_400)) if text and text.isdecimal() else None


def _json(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def signed(key: str, message_id: str, at: datetime, body: bytes) -> dict[str, str]:
    """The three headers of Standard Webhooks, with which the receiver knows who sent it.

    https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md
    """
    moment = str(int(at.timestamp()))
    text = b".".join([message_id.encode(), moment.encode(), body])
    raw = base64.b64decode(key.removeprefix(KEY_PREFIX))
    signature = base64.b64encode(hmac.new(raw, text, hashlib.sha256).digest()).decode()
    return {
        "webhook-id": message_id,
        "webhook-timestamp": moment,
        "webhook-signature": f"v1,{signature}",
    }


# --- Email -------------------------------------------------------------------------------------------


def _letter(
    box: Mailbox, content: Content, to: str, message_id: str, now: datetime, server: str | None
) -> EmailMessage:
    letter = EmailMessage()
    letter["From"] = box.sender
    letter["To"] = to
    letter["Subject"] = content.subject
    letter["Date"] = format_datetime(now)
    letter["Message-ID"] = f"<{message_id}@{box.sender.rpartition('@')[2]}>"
    # So that no program answers to it: https://www.rfc-editor.org/rfc/rfc3834#section-5
    letter["Auto-Submitted"] = "auto-generated"
    letter.set_content(as_text(content, server))
    return letter


def _mail(box: Mailbox, egress: Egress, letter: EmailMessage, to: str) -> None:
    with egress.connection(box.url, EgressPurpose.NOTIFICATION) as connection:
        try:
            _hand_over(box, connection.permit.addresses, letter, to)
        except ssl.SSLCertVerificationError:
            raise SetupError(
                f"Nobody can tell that {box.host} is the right mail server.",
                "Its certificate is not valid for this name. Ask whoever runs it.",
            ) from None
        except (OSError, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
            # `_hand_over` turns a break after the text of the letter into UnclearError.
            raise SendError(f"The mail server {box.host} did not answer.", _LOOK_THERE) from None
        connection.count(sent=len(letter.as_bytes()))


def _hand_over(box: Mailbox, addresses: Sequence[str], letter: EmailMessage, to: str) -> None:
    trusted = ssl.create_default_context()
    with _open(box, addresses, trusted) as server:
        try:
            if box.security is MailSecurity.STARTTLS:
                # Raises when the server does not offer it. Without it, everybody could read along.
                server.starttls(context=trusted)
            if box.user:
                server.login(box.user, box.password)
        except smtplib.SMTPNotSupportedError:
            raise SetupError(
                f"The mail server {box.host} does not offer a safe connection or a sign-in here.",
                "Try port 465 with “TLS from the start”, or ask whoever runs it.",
            ) from None
        except smtplib.SMTPAuthenticationError:
            raise SetupError(
                f"The mail server {box.host} does not take this user name and password.",
                "Enter them again. Some services need a password that is made for one app.",
            ) from None
        except smtplib.SMTPResponseException as error:
            _refused(box, error.smtp_code)
        _give(server, box, letter, to)


def _give(server: smtplib.SMTP, box: Mailbox, letter: EmailMessage, to: str) -> None:
    try:
        server.send_message(letter, from_addr=box.sender, to_addrs=[to])
    except smtplib.SMTPRecipientsRefused as error:
        code = next(iter(error.recipients.values()))[0]
        if 500 <= code < 600:
            raise NobodyThereError(
                "The mail server does not know this address.", "Check the address in the rule."
            ) from None
        _refused(box, code)
    except smtplib.SMTPSenderRefused as error:
        if 500 <= error.smtp_code < 600:
            raise SetupError(
                f"The mail server does not let the app write as {box.sender}.",
                "Enter an address that this user may send from.",
            ) from None
        _refused(box, error.smtp_code)
    except smtplib.SMTPResponseException as error:
        _refused(box, error.smtp_code)
    except (OSError, smtplib.SMTPServerDisconnected):
        raise UnclearError(
            "The connection broke while the mail server took the message.",
            "Ask the person. If it did not arrive, send it again here.",
        ) from None


def _refused(box: Mailbox, code: int) -> NoReturn:
    if 500 <= code < 600:
        raise SetupError(
            f"The mail server {box.host} does not take the message (error {code}).",
            "Ask whoever runs the mail server, and tell them the number.",
        )
    raise SendError(f"The mail server {box.host} is busy (error {code}).", _LOOK_THERE)


def _open(box: Mailbox, addresses: Sequence[str], trusted: ssl.SSLContext) -> smtplib.SMTP:
    # Without it, smtplib asks DNS for the name of this computer, and tells it to the mail server.
    name = box.sender.rpartition("@")[2]
    if box.security is MailSecurity.TLS:
        return _SafeMail(box.host, box.port, name, addresses, trusted)
    return _PlainMail(box.host, box.port, name, addresses)


def _reach(addresses: Sequence[str], port: int) -> socket.socket:
    """Connect to one of the addresses that were checked. The name could lead elsewhere a moment later."""
    failure: OSError | None = None
    for address in addresses:
        try:
            return socket.create_connection(  # egress: a checked address of egress.connection()
                (address, port), SECONDS
            )
        except OSError as error:
            failure = error
    raise failure or OSError("no address")


class _PlainMail(smtplib.SMTP):
    """Starts without encryption, and `_hand_over` turns it on before anything is said."""

    def __init__(self, host: str, port: int, name: str, addresses: Sequence[str]) -> None:
        self._addresses = addresses
        super().__init__(host, port, name, timeout=SECONDS)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return _reach(self._addresses, port)


class _SafeMail(smtplib.SMTP_SSL):
    def __init__(
        self, host: str, port: int, name: str, addresses: Sequence[str], trusted: ssl.SSLContext
    ) -> None:
        self._addresses = addresses
        super().__init__(host, port, name, timeout=SECONDS, context=trusted)

    def _get_socket(self, host: str, port: int, timeout: float) -> ssl.SSLSocket:
        return self.context.wrap_socket(_reach(self._addresses, port), server_hostname=host)
