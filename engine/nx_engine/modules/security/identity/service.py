"""`security.identity`: who is acting, and everything around the login of the team server."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from nx_engine.contracts.security import Actor, ActorKind
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.options import Options
from nx_engine.modules.security.identity.providers import Providers
from nx_engine.modules.security.identity.roles import RoleRules
from nx_engine.modules.security.identity.sessions import OpenSessions
from nx_engine.modules.security.identity.sign_in import SignIns
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.secret_store.service import SecretService

FIRST_SETUP = Actor(kind=ActorKind.USER, name="First setup", id="first-setup")


class IdentityService:
    """Implements `nx_engine.contracts.security.Identity`."""

    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        secrets: SecretService,
        egress: EgressService,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.options = Options(sessions, audit)
        self.rules = RoleRules(sessions, audit)
        self.providers = Providers(sessions, audit, secrets, egress, self.options, self.rules)
        self.sessions = OpenSessions(sessions, audit, self.options, self.rules, now)
        self.sign_ins = SignIns(
            sessions, audit, self.options, self.providers, self.rules, self.sessions, now
        )
        self.now = now

    def current(self) -> Actor:
        return who.current()

    def caller_with(self, token: str, *, counts_as_use: bool = True) -> who.Caller:
        """Who sent this request. Raises SignedOutError."""
        if self.options.is_setup_code(token):
            return who.Caller(actor=FIRST_SETUP, session_id=None, grants=(), ends_at=None)
        return self.sessions.find(token, counts_as_use=counts_as_use)
