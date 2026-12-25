"""The services that take messages, and the rules that say who hears about what."""

from __future__ import annotations

import base64
import re
import secrets as random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import ProjectNotFoundError, ProjectsError
from nx_engine.contracts.security import (
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    Secret,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Security,
)
from nx_engine.core import db, events
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now
from nx_engine.modules.projects.messages.people import People
from nx_engine.modules.projects.messages.senders import (
    KEY_PREFIX,
    Channel,
    ChannelKind,
    Hook,
    Mailbox,
    MailSecurity,
)
from nx_engine.modules.projects.messages.what import About
from nx_engine.modules.projects.models import ChannelRow, HeardRow, ProjectRow, RuleRow
from nx_engine.modules.projects.periods import read_zone

CHANGED = "projects.messages_changed"
"""A channel, a rule or a message changed. Without data, because only admins may see more."""
SCREEN = "/projects/messages"
_EMAIL = re.compile(r"[^\s@<>,;:\"()\[\]\\]+@[^\s@<>,;:\"()\[\]\\]+")
_NOTE = "Messages by “{}”"


class ChannelNotFoundError(ProjectsError):
    code = "projects.message_channel_not_found"
    next_step = "Load the list again."


class RuleNotFoundError(ProjectsError):
    code = "projects.message_rule_not_found"
    next_step = "Load the list again."


class SettingsError(ProjectsError):
    code = "projects.message_settings_not_valid"
    status = 422
    next_step = "Correct the field, then save again."


class AddressNotAllowedError(ProjectsError):
    """Nobody has allowed the app to send anything there. The screen shows the address and asks."""

    code = "projects.message_address_not_allowed"
    status = 403
    next_step = "Check the address. If it is right, allow it for messages."


class AddressInsideError(AddressNotAllowedError):
    """It leads to a computer inside the network. That needs a yes of its own."""

    code = "projects.message_address_inside"
    next_step = "Allow it only if you know the service that runs there."

    def __init__(self, place: str) -> None:
        super().__init__(f"“{place}” is an address inside your network. Messages would go there.")


@dataclass(frozen=True, slots=True, kw_only=True)
class ChannelDraft:
    """What somebody typed. An empty password or address stands for the one that is saved."""

    kind: ChannelKind
    name: str
    is_on: bool = True
    host: str = ""
    port: int = 587
    security: MailSecurity = MailSecurity.STARTTLS
    sender: str = ""
    user: str = ""
    password: Secret | None = None
    url: Secret | None = None
    allow: str = ""
    """The address that the user saw and said yes to, such as `hooks.example.com:443`."""
    allow_internal: bool = False
    session_only: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class RuleDraft:
    channel_id: str
    about: Sequence[About]
    project_id: str | None = None
    person_id: str | None = None
    person_name: str = ""
    address: str = ""
    time_zone: str = "UTC"
    quiet_from: time | None = None
    quiet_until: time | None = None
    summary_at: time | None = None
    is_on: bool = True


@dataclass(frozen=True, slots=True)
class MadeChannel:
    row: ChannelRow
    signing_key: str | None = field(default=None, repr=False)
    """Only for a new webhook, and only this once."""


class MessageSettings:
    def __init__(
        self,
        security: Callable[[], Security],
        people: People,
        *,
        now: Callable[[], datetime] = utc_now,
        changed: Callable[[], None] = lambda: None,
    ) -> None:
        self._security = security
        self._people = people
        self._now = now
        self._changed = changed
        """Something may be ready to go out now."""

    # --- Channels ------------------------------------------------------------------------------

    def channels(self) -> list[ChannelRow]:
        with db.read_session() as session:
            return list(session.scalars(select(ChannelRow).order_by(ChannelRow.id)))

    def add_channel(self, draft: ChannelDraft) -> MadeChannel:
        name = _line(draft.name, "a name", 100)
        settings, url = self._read(draft, saved=None)
        channel_id = new_id()
        key = None
        self._check_address(url, name, draft)
        self._put(channel_id, name, draft, "password", draft.password)
        self._put(channel_id, name, draft, "url", draft.url)
        if draft.kind is ChannelKind.WEBHOOK:
            key = f"{KEY_PREFIX}{base64.b64encode(random.token_bytes(32)).decode()}"
            self._put(channel_id, name, draft, "signing_key", Secret(key))
        now = self._now()
        try:
            with db.session() as session:
                row = ChannelRow(
                    id=channel_id,
                    kind=draft.kind.value,
                    name=name,
                    settings=settings,
                    is_on=draft.is_on,
                    failures=0,
                    is_stopped=False,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                self._note(session, "message_channel_added", row, {"channel_kind": row.kind})
        except Exception:
            self._forget_secrets(channel_id)
            raise
        return MadeChannel(row, key)

    def change_channel(self, channel_id: str, draft: ChannelDraft) -> ChannelRow:
        name = _line(draft.name, "a name", 100)
        with db.read_session() as session:
            old = _channel(session, channel_id)
        if draft.kind != old.kind:
            raise SettingsError(
                "The kind of a channel stays as it is.", next_step="Add another channel instead."
            )
        settings, url = self._read(draft, saved=old)
        self._check_address(url, name, draft)
        self._put(channel_id, name, draft, "password", draft.password)
        self._put(channel_id, name, draft, "url", draft.url)
        with db.session() as session:
            row = _channel(session, channel_id)
            row.name, row.settings, row.is_on = name, settings, draft.is_on
            row.updated_at = self._now()
            works_again(row)
            self._note(session, "message_channel_changed", row, {"is_on": row.is_on})
        self._changed()
        return row

    def delete_channel(self, channel_id: str) -> None:
        """Its rules and what still waits go with it."""
        with db.session() as session:
            row = _channel(session, channel_id)
            self._note(session, "message_channel_deleted", row, {"name": row.name})
            session.delete(row)
        self._forget_secrets(channel_id)

    def _forget_secrets(self, channel_id: str) -> None:
        secrets = self._security().secrets
        for part in ("password", "url", "signing_key"):
            secrets.delete(_secret(channel_id, part))

    def open(self, row: ChannelRow) -> Channel:
        """What is needed to send. Raises SettingsError when a secret has to be entered again."""
        secrets = self._security().secrets

        def read(part: str) -> str:
            try:
                return secrets.get(_secret(row.id, part)).reveal()
            except (SecretNotFoundError, SecretNeedsEntryError):
                what = {"url": "address", "password": "password"}.get(part, "signing key")
                raise SettingsError(
                    f"The {what} of “{row.name}” is not on this computer.",
                    next_step="Enter it again in the settings of the channel.",
                ) from None

        kind, settings = ChannelKind(row.kind), row.settings
        if kind is ChannelKind.EMAIL:
            return Mailbox(
                host=settings["host"],
                port=settings["port"],
                security=MailSecurity(settings["security"]),
                sender=settings["sender"],
                user=settings["user"],
                password=read("password") if settings["user"] else "",
            )
        key = read("signing_key") if kind is ChannelKind.WEBHOOK else ""
        return Hook(kind=kind, url=read("url"), key=key)

    def _read(self, draft: ChannelDraft, *, saved: ChannelRow | None) -> tuple[dict[str, Any], str]:
        """What is kept in the open, and the whole address for the check."""
        if draft.kind is ChannelKind.EMAIL:
            host = _line(draft.host, "the name of the mail server", 253).lower()
            user = draft.user.strip()
            has_password = draft.password is not None or bool(saved and saved.settings["user"])
            if user and not has_password:
                raise SettingsError("The mail server needs a password for this user.")
            sender = _address(draft.sender)
            settings = {
                "host": host,
                "port": draft.port,
                "security": draft.security.value,
                "sender": sender,
                "user": user,
            }
            box = Mailbox(host=host, port=draft.port, security=draft.security, sender=sender)
            return settings, box.url
        if draft.url is not None:
            url = draft.url.reveal().strip()
        elif saved is not None:
            url = self._security().secrets.get(_secret(saved.id, "url")).reveal()
        else:
            raise SettingsError("The address of the webhook is missing.")
        parts = _parts(url)
        return {"host": parts[0], "port": parts[1]}, url

    def _check_address(self, url: str, name: str, draft: ChannelDraft) -> None:
        """Refuse an address that nobody allowed, and one inside the network that nobody allowed as such."""
        egress = self._security().egress
        host, port = _parts(url)
        place = f"{host}:{port}"
        try:
            egress.check(url, EgressPurpose.NOTIFICATION)
            return
        except EgressRefusedError as error:
            is_inside = error.refusal is EgressRefusal.INTERNAL_ADDRESS
            can_ask = error.can_be_allowed and (
                is_inside or error.refusal is EgressRefusal.NOT_ALLOWED
            )
            if not can_ask:
                raise
            if draft.allow != place or (is_inside and not draft.allow_internal):
                if is_inside:
                    raise AddressInsideError(place) from None
                raise AddressNotAllowedError(
                    f"Nobody has allowed the app to send messages to “{place}” yet."
                ) from None
        rule = egress.allow(
            host,
            port,
            EgressPurpose.NOTIFICATION,
            internal=draft.allow_internal,
            note=_NOTE.format(name),
        )
        try:
            egress.check(url, EgressPurpose.NOTIFICATION)
        except EgressRefusedError as error:
            if not is_inside:
                # Only now it shows where the address leads. The yes was not for that.
                egress.take_back(rule.id)
            if error.refusal is not EgressRefusal.INTERNAL_ADDRESS:
                raise
            raise AddressInsideError(place) from None

    def _put(
        self, channel_id: str, name: str, draft: ChannelDraft, part: str, value: Secret | None
    ) -> None:
        if value is None:
            return
        words = {"password": "Password", "url": "Address", "signing_key": "Signing key"}
        self._security().secrets.put(
            _secret(channel_id, part),
            Secret(value.reveal().strip()) if part == "url" else value,
            label=f"{words[part]} of “{name}” for messages",
            screen_path=SCREEN,
            session_only=draft.session_only,
        )

    # --- Rules ---------------------------------------------------------------------------------

    def rules(self, page: PageRequest) -> Page[RuleRow]:
        with db.read_session() as session:
            return db.paginate(session, select(RuleRow), page, key=RuleRow.id, newest_first=True)

    def add_rule(self, draft: RuleDraft) -> RuleRow:
        now = self._now()
        with db.session() as session:
            values = self._rule_values(session, draft)
            if session.scalar(select(RuleRow.id).limit(1)) is None:
                _hear_from_now(session, now)
            row = RuleRow(id=new_id(), created_at=now, updated_at=now, **values)
            session.add(row)
            self._note(session, "message_rule_added", row, _covers(row))
        self._changed()
        return row

    def change_rule(self, rule_id: str, draft: RuleDraft) -> RuleRow:
        with db.session() as session:
            row = _rule(session, rule_id)
            for name, value in self._rule_values(session, draft).items():
                setattr(row, name, value)
            row.updated_at = self._now()
            self._note(session, "message_rule_changed", row, _covers(row))
        self._changed()
        return row

    def delete_rule(self, rule_id: str) -> None:
        """What still waits for this rule does not go out any more."""
        with db.session() as session:
            row = _rule(session, rule_id)
            self._note(session, "message_rule_deleted", row, _covers(row))
            session.delete(row)

    def _rule_values(self, session: Session, draft: RuleDraft) -> dict[str, Any]:
        channel = _channel(session, draft.channel_id)
        if draft.project_id is not None and session.get(ProjectRow, draft.project_id) is None:
            raise ProjectNotFoundError("This project is not there any more.")
        if not draft.about:
            raise SettingsError("Choose at least one thing that the messages are about.")
        if (draft.quiet_from is None) != (draft.quiet_until is None):
            raise SettingsError("The quiet hours need a beginning and an end.")
        read_zone(draft.time_zone)
        person_id, name, address = None, draft.person_name.strip(), ""
        if channel.kind == ChannelKind.EMAIL:
            person_id, name, address = self._person(draft)
        return {
            "channel_id": channel.id,
            "project_id": draft.project_id,
            "person_id": person_id,
            "person_name": _line(name, "a name", 200) if name else "",
            "address": address,
            "about": [one.value for one in About if one in draft.about],
            "time_zone": draft.time_zone,
            "quiet_from": _clock(draft.quiet_from),
            "quiet_until": _clock(draft.quiet_until),
            "summary_at": _clock(draft.summary_at),
            "is_on": draft.is_on,
        }

    def _person(self, draft: RuleDraft) -> tuple[str | None, str, str]:
        if not self._people.has_list:
            name = _line(draft.person_name, "the name of the person", 200)
            return None, name, _address(draft.address)
        found = self._people.find(draft.person_id) if draft.person_id else None
        if found is None:
            raise SettingsError(
                "Choose a person from the list.",
                next_step="People come from your login service. Add them there first.",
            )
        if not found.email:
            raise SettingsError(
                f"The login service has no email address for {found.name}.",
                next_step="Add the address there, or choose another channel.",
            )
        if not self._people.may_look(found.id, draft.project_id):
            raise SettingsError(
                f"{found.name} has no role in this project.",
                next_step="Give them a role first, or choose another project.",
            )
        return found.id, found.name, _address(found.email)

    def _note(
        self, session: Session, action: str, row: ChannelRow | RuleRow, details: dict[str, Any]
    ) -> None:
        kind = "message_channel" if isinstance(row, ChannelRow) else "message_rule"
        self._security().audit.record(
            f"projects.{action}",
            kind,
            row.id,
            details,
            project_id=row.project_id if isinstance(row, RuleRow) else None,
            session=session,
        )
        events.publish(CHANGED, {})


def _hear_from_now(session: Session, now: datetime) -> None:
    """With the first rule. Without one, nobody wrote down which events were looked at."""
    newest = events.hub().newest
    heard = session.get(HeardRow, 1)
    if heard is None:
        session.add(HeardRow(id=1, event_id=newest, at=now))
    else:
        heard.event_id, heard.at = newest, now


def works_again(row: ChannelRow) -> None:
    """Forget what went wrong. The next message tries it."""
    row.failures, row.is_stopped = 0, False
    row.failing_since = row.next_try_at = row.error = row.next_step = None


def _channel(session: Session, channel_id: str) -> ChannelRow:
    row = session.get(ChannelRow, channel_id)
    if row is None:
        raise ChannelNotFoundError("This channel is not there any more.")
    return row


def _rule(session: Session, rule_id: str) -> RuleRow:
    row = session.get(RuleRow, rule_id)
    if row is None:
        raise RuleNotFoundError("This rule is not there any more.")
    return row


def _covers(row: RuleRow) -> dict[str, Any]:
    """For the activity log. It names the person, and never their address."""
    return {
        "about": ", ".join(row.about),
        "channel_id": row.channel_id,
        "person": row.person_name[:200],
        "is_on": row.is_on,
    }


def _secret(channel_id: str, part: str) -> str:
    return f"projects/message_channels/{channel_id}/{part}"


def _line(text: str, what: str, longest: int) -> str:
    found = " ".join(text.split())
    if not found:
        raise SettingsError(f"Enter {what}.")
    if len(found) > longest:
        raise SettingsError(f"This is longer than {longest} characters.")
    return found


def _address(text: str) -> str:
    """One plain address. A name or a second address in the same field could send mail elsewhere."""
    found = text.strip()
    if len(found) > 254 or not found.isprintable() or not _EMAIL.fullmatch(found):
        raise SettingsError("This is not an email address.")
    return found


def _parts(url: str) -> tuple[str, int]:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        host, port = "", None
    known = {"https": 443, "http": 80, "smtp": 587, "smtps": 465}
    if not host or parts.scheme not in known:
        # The address can hold a password, so it is not repeated.
        raise SettingsError("This is not a web address. It begins with https://.")
    return host.lower(), port or known[parts.scheme]


def _clock(at: time | None) -> str | None:
    return None if at is None else f"{at:%H:%M}"
