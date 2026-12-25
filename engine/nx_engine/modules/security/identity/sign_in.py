"""One sign-in, from the question to the session.

    app ──opens──> browser ──> start ──> login page of the company ──> answer ──> app ──> exchange

The app keeps a secret (`verifier`) and gives us only its digest (`challenge`, PKCE). The browser
gets a cookie, and brings the answer of the provider. We then hand the browser a code for the app.
Only the app that has the secret can turn the code into a session. So neither the browser history
nor another program that sees the code can sign in with it.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa

from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    AuditCategory,
    AuditResult,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity.oidc import challenge_of
from nx_engine.modules.security.identity.options import Options, digest
from nx_engine.modules.security.identity.provider import (
    Answer,
    Refusal,
    SignInRefusedError,
    clean_name,
    ending_soon,
    refused_by_list,
    wrong,
)
from nx_engine.modules.security.identity.providers import Kind, Providers
from nx_engine.modules.security.identity.roles import RoleRules, manages_the_server
from nx_engine.modules.security.identity.scim.directory import Directory
from nx_engine.modules.security.identity.sessions import NewSession, OpenSessions, actor_of
from nx_engine.modules.security.models import PersonRow, Sessions, SignInRow

TIME_TO_SIGN_IN = timedelta(minutes=10)
"""(proposed) Enough to find the phone for the second factor."""
TIME_TO_EXCHANGE = timedelta(minutes=2)
"""(proposed) The app does it at once. Two minutes are for somebody who copies the code by hand."""
MOST_AT_ONCE = 5_000
"""Anybody can begin a sign-in, so there is an end to how many we keep."""

CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
APP_STATE = re.compile(r"[A-Za-z0-9_-]{1,200}")
BROWSER = re.compile(r"[A-Za-z0-9_-]{43}")


class SignInNotValidError(SecurityError):
    """The app sent something that no app of ours sends."""

    code = "security.sign_in_not_valid"
    next_step = "Update the app, and start again."


class ServerBusyError(SecurityError):
    code = "security.sign_in_busy"
    next_step = "Try again in a few minutes."


@dataclass(frozen=True, slots=True, kw_only=True)
class Begun:
    url: str
    browser: str
    """The browser keeps this as a cookie and shows it again with the answer."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Done:
    code: str
    app_state: str
    port: int | None
    """Where the app listens on the computer of the person. None when they copy the code."""
    name: str


class SignIns:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        options: Options,
        providers: Providers,
        rules: RoleRules,
        directory: Directory,
        open_sessions: OpenSessions,
        now: Callable[[], datetime],
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._options = options
        self._providers = providers
        self._rules = rules
        self._directory = directory
        self._open_sessions = open_sessions
        self._now = now

    # -- 1. to the provider -------------------------------------------------------- #

    def start(
        self,
        provider_id: str,
        *,
        challenge: str,
        app_state: str,
        port: int | None,
        browser: str | None = None,
    ) -> Begun:
        if not CHALLENGE.fullmatch(challenge) or not APP_STATE.fullmatch(app_state):
            raise SignInNotValidError("This sign-in does not come from the app.")
        if port is not None and not 1024 <= port <= 65535:
            raise SignInNotValidError("The app cannot listen there.")
        now = self._now()
        if browser is None or not BROWSER.fullmatch(browser):
            browser = secrets.token_urlsafe(32)
        state = secrets.token_urlsafe(32)
        begun = self._providers.open(provider_id).start(state, now)
        with self._sessions.session() as session:
            session.execute(sa.delete(SignInRow).where(SignInRow.ends_at <= now))
            count = session.scalar(sa.select(sa.func.count()).select_from(SignInRow)) or 0
            if count >= MOST_AT_ONCE:
                raise ServerBusyError("Too many people are signing in at this moment.")
            session.add(
                SignInRow(
                    state_digest=digest(state),
                    provider_id=provider_id,
                    browser_digest=digest(browser),
                    asked=json.dumps(dict(begun.asked)),
                    challenge=challenge,
                    app_state=app_state,
                    port=port,
                    ends_at=now + TIME_TO_SIGN_IN,
                    answered=False,
                )
            )
        return Begun(url=begun.url, browser=browser)

    # -- 2. back from the provider ------------------------------------------------- #

    def answer(
        self, kind: Kind, state: str | None, browser: str | None, form: Mapping[str, str]
    ) -> Done:
        now = self._now()
        row = self._take(kind, state, browser, now)
        found: Answer | None = None
        try:
            found = self._providers.open(row.provider_id).finish(form, json.loads(row.asked), now)
            standing = self._directory.standing(row.provider_id, found.subject)
            if standing.refusal:
                raise refused_by_list(standing.refusal)
            groups = found.groups if standing.groups is None else standing.groups
            if not self._rules.grants(row.provider_id, groups):
                raise SignInRefusedError(
                    Refusal.NO_ROLE,
                    f"You signed in as {found.name}, but you have no role on this server.",
                )
        except SignInRefusedError as error:
            self._note_refusal(error.why, row.provider_id, found)
            raise
        code = secrets.token_urlsafe(32)
        with self._sessions.session() as session:
            person = session.scalar(
                sa.select(PersonRow).where(
                    PersonRow.provider_id == row.provider_id, PersonRow.subject == found.subject
                )
            )
            if person is None:
                person = PersonRow(
                    id=new_id(), provider_id=row.provider_id, subject=found.subject,
                    added_at=now, is_shared=False,
                )  # fmt: skip
                session.add(person)
            person.name, person.email, person.signed_in_at = found.name, found.email, now
            person.groups = json.dumps(list(found.groups), ensure_ascii=False)
            session.execute(
                sa.update(SignInRow)
                .where(SignInRow.state_digest == row.state_digest)
                .values(
                    code_digest=digest(code),
                    person_id=person.id,
                    groups=person.groups,
                    how=found.how,
                    session_until=found.until,
                    ends_at=now + TIME_TO_EXCHANGE,
                )
            )
        self._note_certificates(row.provider_id, now)
        return Done(code=code, app_state=row.app_state, port=row.port, name=found.name)

    def _take(self, kind: Kind, state: str | None, browser: str | None, now: datetime) -> SignInRow:
        """Find the sign-in that this answer belongs to, and use it up. Of two answers, only
        one gets through, also when both arrive at the same moment."""
        too_late = SignInRefusedError(
            Refusal.TOO_LATE, "This sign-in took too long, or it never began here."
        )
        state_digest = digest(state or "")
        with self._sessions.read_session() as session:
            row = session.get(SignInRow, state_digest)
        if row is None or row.ends_at <= now:
            raise too_late
        if self._providers.get(row.provider_id).kind != kind:
            raise wrong("The answer comes from another login service.")
        if not secrets.compare_digest(row.browser_digest, digest(browser or "")):
            self._note_refusal(Refusal.OTHER_BROWSER, row.provider_id, None)
            raise SignInRefusedError(
                Refusal.OTHER_BROWSER, "This sign-in began in another browser."
            )
        with self._sessions.session() as session:
            used = session.execute(
                sa.update(SignInRow)
                .where(SignInRow.state_digest == state_digest, SignInRow.answered.is_(False))
                .values(answered=True)
                .returning(SignInRow.state_digest)
            ).all()
        if not used:
            self._note_refusal(Refusal.USED_TWICE, row.provider_id, None)
            raise SignInRefusedError(Refusal.USED_TWICE, "This answer was used before.")
        return row

    # -- 3. to the app --------------------------------------------------------------- #

    def exchange(self, code: str, verifier: str, device: str) -> NewSession:
        """One try for each code. It is used up and the session begins in one step, so that a person
        whom the login service switches off in this moment does not slip through."""
        now = self._now()
        opened: NewSession | None = None
        refused = SignInRefusedError(Refusal.TOO_LATE, "This code is not valid any more.")
        with self._sessions.session() as session:
            taken = session.execute(
                sa.delete(SignInRow)
                .where(SignInRow.code_digest == digest(code))
                .returning(
                    SignInRow.challenge, SignInRow.person_id, SignInRow.groups, SignInRow.how,
                    SignInRow.session_until, SignInRow.ends_at, SignInRow.provider_id,
                )
            ).one_or_none()  # fmt: skip
            person = session.get(PersonRow, taken.person_id) if taken else None
            if taken is None or person is None or taken.ends_at <= now:
                pass
            elif not secrets.compare_digest(taken.challenge, challenge_of(verifier)):
                refused = wrong("This code belongs to a sign-in of another app.")
            else:
                device = clean_name(device, "Unknown device")[:100]
                opened = self._open_sessions.begin(
                    session, person, groups=taken.groups, device=device, until=taken.session_until
                )
                self._audit.record(
                    "security.signed_in", "person", person.id,
                    {
                        "provider_id": taken.provider_id, "device": device,
                        "how": taken.how, "ends_at": opened.ends_at.isoformat(timespec="seconds"),
                    },
                    category=AuditCategory.SECURITY, actor=actor_of(person), session=session,
                )  # fmt: skip
        if taken is not None and refused.why is Refusal.WRONG_ANSWER:
            self._note_refusal(Refusal.WRONG_ANSWER, taken.provider_id, None)
        if opened is None:
            raise refused
        if manages_the_server(self._open_sessions.find(opened.token).grants):
            with self._sessions.session() as session:
                self._options.close_setup(session)
        return opened

    # -- notes ------------------------------------------------------------------------ #

    def _note_refusal(self, why: Refusal, provider_id: str, found: Answer | None) -> None:
        actor = THE_APP
        if found:
            actor = Actor(kind=ActorKind.USER, name=found.name)
        self._audit.record(
            "security.sign_in_refused", "identity_provider", provider_id,
            {
                "reason": why.value, "email": found.email if found else None,
                "group_count": len(found.groups) if found else None,
            },
            category=AuditCategory.SECURITY, result=AuditResult.REFUSED, actor=actor,
        )  # fmt: skip

    def _note_certificates(self, provider_id: str, now: datetime) -> None:
        """Once a day while a certificate is about to end. The page of the login shows it too."""
        known = self._providers.get(provider_id)
        ends_at = ending_soon(self._providers.certificates(known), now)
        if ends_at and self._options.is_new_day(f"identity.certificate_noted.{provider_id}", now):
            self._audit.record(
                "security.certificate_ends_soon", "identity_provider", provider_id,
                {"name": known.name[:100], "ends_at": ends_at.isoformat(timespec="seconds")},
                category=AuditCategory.SECURITY, actor=THE_APP,
            )  # fmt: skip
