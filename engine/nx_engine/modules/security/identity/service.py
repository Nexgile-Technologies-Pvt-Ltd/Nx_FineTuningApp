"""`security.identity`: who is acting, and everything around the login of the team server."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from contextlib import AbstractContextManager
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    AuditCategory,
    AuditResult,
    OwnWorkError,
    Person,
    Right,
)
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.emergency.service import Emergency
from nx_engine.modules.security.identity import separation, service_accounts, who
from nx_engine.modules.security.identity.custom_roles import CustomRoles
from nx_engine.modules.security.identity.known_logins import KnownLogins
from nx_engine.modules.security.identity.options import Options
from nx_engine.modules.security.identity.people import People
from nx_engine.modules.security.identity.providers import Providers
from nx_engine.modules.security.identity.rights import EVERYWHERE, Need, reach_of
from nx_engine.modules.security.identity.roles import Role, RoleRules
from nx_engine.modules.security.identity.scim.directory import TOKEN_START, Directory
from nx_engine.modules.security.identity.service_accounts import ServiceAccounts
from nx_engine.modules.security.identity.sessions import OpenSessions, SignedOutError
from nx_engine.modules.security.identity.sign_in import SignIns
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.secret_store.service import SecretService

SAME_REFUSAL = timedelta(minutes=10)
"""(proposed) A screen may ask the same thing every few seconds. The log notes it once in this time."""
FIRST_SETUP = Actor(kind=ActorKind.USER, name="First setup", id="first-setup")


class IdentityService:
    """Implements `nx_engine.contracts.security.Identity`."""

    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        secrets: SecretService,
        egress: EgressService,
        alerts: Alerts,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.options = Options(sessions, audit)
        self.custom_roles = CustomRoles(sessions, audit)
        self.rules = RoleRules(
            sessions, audit, lambda it: self.custom_roles.get(it).role, self.custom_roles.spread
        )
        self.providers = Providers(sessions, audit, secrets, egress, self.options, self.rules)
        self.directory = Directory(sessions, audit, self.rules, now)
        self.emergency = Emergency(sessions, audit, self.options, alerts, now)
        self.sessions = OpenSessions(
            sessions, audit, self.options, self.rules, self.directory, self.emergency, now
        )
        self.sign_ins = SignIns(
            sessions,
            audit,
            self.options,
            self.providers,
            self.rules,
            self.directory,
            self.sessions,
            now,
        )
        self.known = People(sessions, audit, self.rules, self.directory, self.sessions)
        self.service_accounts = ServiceAccounts(
            sessions, audit, self.rules, self.known, alerts, now
        )
        self._logins = KnownLogins(sessions, self.directory)
        self.custom_roles.also_used_by = self.service_accounts.with_role
        self.now = now
        self._audit = audit
        self._refused: dict[tuple[str, str], datetime] = {}

    def current(self) -> Actor:
        return who.current()

    def can(self, right: Right, project_id: str | None = None) -> bool:
        caller = who.caller()
        return caller is None or reach_of(caller.grants, right).covers(project_id)

    def check_not_own_work(self, made_by: Collection[str]) -> None:
        me = who.current().id
        if me and me in made_by:
            raise OwnWorkError("You made this yourself, so another person has to approve it.")
        if me and me in self.service_accounts.people_behind(made_by):
            raise OwnWorkError(
                "A program made this, and you answer for it or made a key for it. So another person "
                "has to approve it."
            )

    def whole_server(self, session: Session | None = None) -> AbstractContextManager[None]:
        return separation.whole_server(session)

    def acting_as(self, actor: Actor) -> AbstractContextManager[None]:
        return who.acting_as(actor)

    def people_with(self, right: Right, project_id: str | None = None) -> Sequence[Person]:
        return self.known.with_right(right, project_id)

    def person(self, person_id: str) -> Person | None:
        return self.known.person(person_id)

    def person_can(self, person_id: str, right: Right, project_id: str | None = None) -> bool:
        return self.known.can(person_id, right, project_id)

    def login_directory(self) -> KnownLogins | None:
        return self._logins if self.providers.all() else None

    def server_address(self) -> str | None:
        return self.options.address()

    def manages(self, caller: who.Caller) -> bool:
        """Whether they may change what all projects share, and see the folders of the server."""
        return reach_of(caller.grants, Right.MANAGE).everywhere

    def note_refusal(self, caller: who.Caller, method: str, route: str, need: Need) -> None:
        now, key = self.now(), (caller.actor.id, f"{method} {route}")
        self._refused = {
            it: at for it, at in self._refused.items() if timedelta() <= now - at < SAME_REFUSAL
        }
        if key in self._refused:
            return
        self._refused[key] = now
        self._audit.record(
            "security.request_refused",
            "route",
            key[1],
            {"needs": str(need), "roles": _in_words(caller)},
            category=AuditCategory.SECURITY,
            result=AuditResult.REFUSED,
            actor=caller.actor,
        )

    def caller_with(self, token: str, *, counts_as_use: bool = True) -> who.Caller:
        """Who sent this request. Raises SignedOutError."""
        if self.options.is_setup_code(token):
            # A rule for one project leaves an entry in the log of that project, so the setup reaches
            # them all. The gate lets it do nothing but the settings of the login.
            return who.Caller(
                actor=FIRST_SETUP, session_id=None, grants=(), ends_at=None, reach=EVERYWHERE
            )
        if token.startswith(TOKEN_START):
            if sender := self.directory.sender(token):
                provider_id, actor = sender
                return who.Caller(
                    actor=actor, session_id=None, grants=(), ends_at=None, provider_id=provider_id
                )
            raise SignedOutError(
                "This token is not valid any more.",
                next_step="Make a new token in this app, and enter it at your login service.",
            )
        if token.startswith(service_accounts.TOKEN_START):
            return self.service_accounts.find(token, counts_as_use=counts_as_use)
        return self.sessions.find(token, counts_as_use=counts_as_use)


def _in_words(caller: who.Caller) -> str:
    """The roles, such as "builder in 2 projects, viewer"."""
    counted: dict[str, set[str]] = {}
    for grant in caller.grants:
        name = grant.role.value if isinstance(grant.role, Role) else grant.role.title
        counted.setdefault(name, set()).add(grant.project_id)
    return ", ".join(
        role if "" in projects else f"{role} in {len(projects)} projects"
        for role, projects in sorted(counted.items())
    )
