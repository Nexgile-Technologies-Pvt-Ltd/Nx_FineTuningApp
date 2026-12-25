"""What both kinds of login service have in common: OIDC and SAML."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from nx_engine.contracts.security import SecurityError

CLOCK_TOLERANCE = timedelta(minutes=2)
"""(proposed) How far the clock of the provider may be from ours."""
WARN_BEFORE = timedelta(days=30)
"""(proposed) A certificate that ends sooner than this gives a warning."""
MOST_GROUPS = 1_000
LONGEST_NAME = 300


class Refusal(StrEnum):
    """Why somebody was not signed in. The activity log keeps this word."""

    NO_ROLE = "no_role"
    """The provider knows the person, but no rule gives them a role here."""
    PROVIDER_REFUSED = "provider_refused"
    PROVIDER_DOWN = "provider_down"
    WRONG_ANSWER = "wrong_answer"
    """It is not signed by the provider, it was changed, or it is meant for somebody else."""
    TOO_LATE = "too_late"
    USED_TWICE = "used_twice"
    OTHER_BROWSER = "other_browser"
    TOO_MANY_GROUPS = "too_many_groups"
    NOT_SUPPORTED = "not_supported"
    NOT_IN_LIST = "not_in_list"
    """The login service sends a list of people (SCIM), and this person is not in it."""
    SWITCHED_OFF = "switched_off"
    WAS_AWAY = "was_away"
    """The login service switched them off once, and on again."""


_NEXT_STEP: Mapping[Refusal, str] = {
    Refusal.NO_ROLE: "Ask an admin of this server to give one of your groups a role.",
    Refusal.PROVIDER_REFUSED: "Try again, or ask the people who run your company's login.",
    Refusal.PROVIDER_DOWN: "Try again in a few minutes. Whoever is signed in can go on working.",
    Refusal.WRONG_ANSWER: "Start again from the app. If it happens again, tell your admin.",
    Refusal.TOO_LATE: "Start again from the app.",
    Refusal.USED_TWICE: "Start again from the app.",
    Refusal.OTHER_BROWSER: "Start again from the app, and stay in the browser that it opens.",
    Refusal.TOO_MANY_GROUPS: "Ask your admin to send only the groups that this app needs. The "
    "setup guide says how.",
    Refusal.NOT_SUPPORTED: "Ask your admin to change the settings of the login service. The setup "
    "guide says how.",
    Refusal.NOT_IN_LIST: "Ask the people who run your company's login to give you this app.",
    Refusal.SWITCHED_OFF: "Ask the people who run your company's login.",
    Refusal.WAS_AWAY: "Ask an admin of this server to let you in again.",
}

_NOT_FROM_LIST: Mapping[Refusal, str] = {
    Refusal.NOT_IN_LIST: "Your company's login service does not have you in its list for this app.",
    Refusal.SWITCHED_OFF: "Your company's login service has switched off your access to this app.",
    Refusal.WAS_AWAY: "Your access was switched off once. It does not come back by itself.",
}


class SignInRefusedError(SecurityError):
    """Nobody was signed in."""

    code = "security.sign_in_refused"
    status = 403

    def __init__(self, why: Refusal, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail, next_step=next_step or _NEXT_STEP[why])
        self.why = why


@dataclass(frozen=True, slots=True, kw_only=True)
class Answer:
    """What the provider says about a person, after every check."""

    subject: str
    """The ID that the provider uses for this person, and never for another one."""
    name: str
    email: str | None
    groups: Sequence[str]
    until: datetime | None = None
    """The provider wants the session to end by then."""
    how: str | None = None
    """How the person proved who they are, in the words of the provider."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Certificate:
    """A certificate with which the provider signs its answers."""

    fingerprint: str
    ends_at: datetime


@dataclass(frozen=True, slots=True)
class Start:
    url: str
    """Where the browser goes."""
    asked: Mapping[str, str] = field(repr=False)
    """What the answer has to match. It stays on the server."""


class Provider(Protocol):
    def start(self, state: str, now: datetime) -> Start: ...

    def finish(self, form: Mapping[str, str], asked: Mapping[str, str], now: datetime) -> Answer:
        """Check the answer. Raises SignInRefusedError."""
        ...

    def certificates(self) -> Sequence[Certificate]:
        """Empty when the provider changes its keys by itself."""
        ...


def words_for(why: Refusal) -> str:
    """For an admin who wants to know why somebody cannot come in."""
    return {
        Refusal.NO_ROLE: "None of their groups has a role on this server.",
        Refusal.NOT_IN_LIST: "The login service does not have them in its list for this app.",
        Refusal.SWITCHED_OFF: "The login service has switched them off.",
        Refusal.WAS_AWAY: "The login service switched them off once and on again. An admin has to "
        "let them in.",
    }.get(why, "The login service refuses them.")


def refused_by_list(why: Refusal) -> SignInRefusedError:
    return SignInRefusedError(why, _NOT_FROM_LIST[why])


def ending_soon(certificates: Sequence[Certificate], now: datetime) -> datetime | None:
    """When the login stops working, if that is soon. A second certificate that is good for
    longer means that somebody has prepared the change."""
    last = max((it.ends_at for it in certificates), default=None)
    return last if last and last < now + WARN_BEFORE else None


def clean_name(text: str | None, instead: str) -> str:
    """A name in one line, for screens and the activity log."""
    line = " ".join((text or "").split())
    return line[:LONGEST_NAME] or instead


def clean_groups(groups: Sequence[str]) -> list[str]:
    found = sorted({group.strip() for group in groups if group.strip()})
    if len(found) > MOST_GROUPS:
        raise SignInRefusedError(
            Refusal.TOO_MANY_GROUPS, f"The login service sent {len(found)} groups for you."
        )
    return found


def same_place(first: str, second: str) -> bool:
    return first.rstrip("/") == second.rstrip("/")


def wrong(detail: str) -> SignInRefusedError:
    return SignInRefusedError(Refusal.WRONG_ANSWER, detail)
