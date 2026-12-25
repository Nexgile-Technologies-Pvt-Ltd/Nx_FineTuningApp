"""The login services that this server knows, with their settings."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Literal, assert_never
from urllib.parse import urlsplit

import sqlalchemy as sa

from nx_engine.contracts.security import (
    AuditCategory,
    EgressPurpose,
    SecretNotFoundError,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.oidc import Oidc, OidcSettings
from nx_engine.modules.security.identity.options import Options
from nx_engine.modules.security.identity.provider import Certificate, Provider, clean_name
from nx_engine.modules.security.identity.roles import LastAdminError, RoleRules, is_admin_rule
from nx_engine.modules.security.identity.saml import (
    Ours,
    Saml,
    SamlSettings,
    checked,
    our_metadata,
)
from nx_engine.modules.security.models import (
    IdentityProviderRow,
    PersonRow,
    RoleRuleRow,
    SessionRow,
    Sessions,
    SignInRow,
    SyncedGroupRow,
    SyncedPersonRow,
    SyncRow,
)
from nx_engine.modules.security.secret_store.service import SecretService

type Kind = Literal["oidc", "saml"]
type ProviderSettings = OidcSettings | SamlSettings

ROUTES = "/api/v1/security/sign-in"
OIDC_ANSWER, SAML_ANSWER = f"{ROUTES}/oidc/answer", f"{ROUTES}/saml/answer"
SAML_NAME = f"{ROUTES}/saml/metadata"
TIME_LIMIT = 10.0


class ProviderNotFoundError(SecurityError):
    code = "security.provider_not_found"
    next_step = "Load the page again. Somebody else may have removed it."


class NoServerAddressError(SecurityError):
    """The provider sends people back to this address, so it has to be known first."""

    code = "security.server_address_required"
    next_step = "Enter the address of this server first."


class LastCertificateError(SecurityError):
    code = "security.certificate_required"
    next_step = "Add the new certificate first, then remove the old one."


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownProvider:
    id: str
    name: str
    settings: ProviderSettings
    added_at: datetime

    @property
    def kind(self) -> Kind:
        return "oidc" if isinstance(self.settings, OidcSettings) else "saml"


class Providers:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        secrets: SecretService,
        egress: EgressService,
        options: Options,
        rules: RoleRules,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._options = options
        self._rules = rules
        self._lock = threading.Lock()
        self._ready: dict[str, tuple[str, ProviderSettings, Provider]] = {}

    # -- read ------------------------------------------------------------------- #

    def all(self) -> Sequence[KnownProvider]:
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(IdentityProviderRow).order_by(IdentityProviderRow.id))
            return [_known(row) for row in rows]

    def get(self, provider_id: str) -> KnownProvider:
        with self._sessions.read_session() as session:
            if row := session.get(IdentityProviderRow, provider_id):
                return _known(row)
        raise ProviderNotFoundError("This login service is not set up here.")

    def open(self, provider_id: str) -> Provider:
        """Ready to sign somebody in. It is kept, because it remembers the provider's keys."""
        known, address = self.get(provider_id), self.address()
        with self._lock:
            kept = self._ready.get(provider_id)
            if kept and kept[:2] == (address, known.settings):
                return kept[2]
            made = self._make(known, address)
            self._ready[provider_id] = (address, known.settings, made)
            return made

    def certificates(self, known: KnownProvider) -> Sequence[Certificate]:
        if isinstance(known.settings, OidcSettings):
            return ()
        return Saml(known.settings, _ours("https://not-needed.invalid")).certificates()

    def address(self) -> str:
        if address := self._options.address():
            return address
        raise NoServerAddressError("Nobody has entered the address of this server yet.")

    def our_metadata(self) -> bytes:
        return our_metadata(_ours(self.address()))

    # -- change ------------------------------------------------------------------- #

    def add_oidc(self, name: str, settings: OidcSettings, client_secret: str | None) -> str:
        """Ask the provider for its description first, so that a wrong address shows at once."""
        provider_id = new_id()
        if client_secret:
            self._secrets.put(
                secret_name(provider_id), client_secret, label=f"Client secret of “{name}”"
            )
        try:
            self._allow_places(settings, name)
            self._add(provider_id, name, settings)
        except Exception:
            self._secrets.delete(secret_name(provider_id))
            self._take_back_places()
            raise
        return provider_id

    def add_saml(self, name: str, settings: SamlSettings) -> str:
        provider_id = new_id()
        self._add(provider_id, name, checked(settings))
        return provider_id

    def change(self, provider_id: str, *, name: str, settings: ProviderSettings) -> None:
        before = self.get(provider_id)
        if type(before.settings) is not type(settings):
            raise ProviderNotFoundError("This login service is of another kind.")
        if isinstance(settings, SamlSettings):
            if not settings.certificates:
                raise LastCertificateError(
                    "Without a certificate no answer of the login service could be checked."
                )
            settings = checked(settings)
        else:
            self._allow_places(settings, name)
        with self._sessions.session() as session:
            self._audit.record(
                "security.provider_changed", "identity_provider", provider_id,
                _details(name, settings), category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(
                sa.update(IdentityProviderRow)
                .where(IdentityProviderRow.id == provider_id)
                .values(name=name, settings=_text(settings))
            )
        self._take_back_places()

    def _keep_approvers_safe(self, provider_id: str) -> None:
        """Whoever has the key to a certificate can say who is in which group. During emergency access
        nobody can become an approver that way (ADM-11)."""
        found = who.caller()
        if found and found.emergency:
            for rule in self._rules.all():
                if rule.provider_id == provider_id and who.lets_approve(rule.role):
                    raise who.NotInEmergencyError(
                        f"Whoever is in “{rule.group}” at this login service may approve.",
                        next_step="Remove that role from the group first. An admin can give it back "
                        "after the emergency.",
                    )

    def add_certificate(self, provider_id: str, text: str) -> None:
        known = self.get(provider_id)
        self._keep_approvers_safe(provider_id)
        settings = _saml(known)
        more = replace(settings, certificates=(*settings.certificates, text))
        self.change(provider_id, name=known.name, settings=more)

    def remove_certificate(self, provider_id: str, fingerprint: str) -> None:
        known = self.get(provider_id)
        settings = _saml(known)
        pairs = zip(settings.certificates, self.certificates(known), strict=True)
        rest = tuple(text for text, it in pairs if it.fingerprint != fingerprint)
        self.change(provider_id, name=known.name, settings=replace(settings, certificates=rest))

    def set_client_secret(self, provider_id: str, value: str) -> None:
        known = self.get(provider_id)
        if not isinstance(known.settings, OidcSettings):
            raise ProviderNotFoundError("This login service has no client secret.")
        self._secrets.put(secret_name(provider_id), value, label=f"Client secret of “{known.name}”")

    def remove(self, provider_id: str) -> None:
        """Everybody who came through this provider is signed out."""
        known = self.get(provider_id)
        if not self._options.setup_is_open():
            others = [it for it in self._rules.all() if it.provider_id != provider_id]
            if not any(map(is_admin_rule, others)):
                raise LastAdminError("All admins of this server sign in through this service.")
        people = sa.select(PersonRow.id).where(PersonRow.provider_id == provider_id)
        with self._sessions.session() as session:
            self._audit.record(
                "security.provider_removed", "identity_provider", provider_id,
                _details(known.name, known.settings), category=AuditCategory.SECURITY,
                session=session,
            )  # fmt: skip
            session.execute(sa.delete(SessionRow).where(SessionRow.person_id.in_(people)))
            for table in (SignInRow, RoleRuleRow, SyncedGroupRow, SyncedPersonRow, SyncRow):
                session.execute(sa.delete(table).where(table.provider_id == provider_id))
            session.execute(
                sa.delete(IdentityProviderRow).where(IdentityProviderRow.id == provider_id)
            )
        with self._lock:
            self._ready.pop(provider_id, None)
        self._secrets.delete(secret_name(provider_id))
        self._take_back_places()

    def check(self, provider_id: str) -> None:
        """Ask the provider again, for example after it moved. Raises when it does not answer."""
        known = self.get(provider_id)
        if isinstance(known.settings, OidcSettings):
            with self._lock:
                self._ready.pop(provider_id, None)
            self._allow_places(known.settings, known.name)
            self._take_back_places()

    def _add(self, provider_id: str, name: str, settings: ProviderSettings) -> None:
        with self._sessions.session() as session:
            self._audit.record(
                "security.provider_added", "identity_provider", provider_id,
                _details(name, settings), category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.add(
                IdentityProviderRow(
                    id=provider_id,
                    kind="oidc" if isinstance(settings, OidcSettings) else "saml",
                    name=name,
                    settings=_text(settings),
                    added_at=utc_now(),
                )
            )

    # -- parts ---------------------------------------------------------------------- #

    def _make(self, known: KnownProvider, address: str) -> Provider:
        settings = known.settings
        if isinstance(settings, SamlSettings):
            return Saml(settings, _ours(address))
        return self._oidc(settings, address, self._secret_of(known.id))

    def _oidc(
        self, settings: OidcSettings, address: str, client_secret: Callable[[], str | None]
    ) -> Oidc:
        return Oidc(
            settings,
            redirect_uri=f"{address}{OIDC_ANSWER}",
            http=lambda: self._egress.client(
                EgressPurpose.IDENTITY_PROVIDER, timeout=TIME_LIMIT, follow_redirects=False
            ),
            client_secret=client_secret,
        )

    def _secret_of(self, provider_id: str) -> Callable[[], str | None]:
        def read() -> str | None:
            try:
                return self._secrets.get(secret_name(provider_id)).reveal()
            except SecretNotFoundError:
                return None  # a public client, which has only PKCE

        return read

    def _allow_places(self, settings: OidcSettings, name: str) -> None:
        """The admin entered this address, so this server may ask it. It can name a second one
        for its keys or tokens, and then that one is allowed as well."""
        self._allow(settings.issuer, settings, name)
        described = self._oidc(settings, "https://not-needed.invalid", lambda: None).describe()
        for place in described.places:
            self._allow(place, settings, name)

    def _allow(self, url: str, settings: OidcSettings, name: str) -> None:
        host, port = _place(url)
        if (host, port) in {(it.host, it.port) for it in self._allowed()}:
            return
        self._egress.allow(
            host,
            port,
            EgressPurpose.IDENTITY_PROVIDER,
            internal=settings.internal,
            note=f"Sign people in with “{name}”",
        )

    def _allowed(self) -> list[_Rule]:
        return [
            _Rule(it.id, it.host, it.port)
            for it in self._egress.rules()
            if it.purpose is EgressPurpose.IDENTITY_PROVIDER and not it.managed
        ]

    def _take_back_places(self) -> None:
        """Addresses that no provider needs any more."""
        needed: set[tuple[str, int]] = set()
        for known in self.all():
            if isinstance(known.settings, OidcSettings):
                needed.add(_place(known.settings.issuer))
                try:
                    described = self.open(known.id)
                    assert isinstance(described, Oidc)
                    needed.update(map(_place, described.describe().places))
                except SecurityError:
                    return  # it does not answer now, so nobody knows what it needs
        for rule in self._allowed():
            if (rule.host, rule.port) not in needed:
                self._egress.take_back(rule.id)


@dataclass(frozen=True, slots=True)
class _Rule:
    id: str
    host: str
    port: int


def secret_name(provider_id: str) -> str:
    return f"security/{provider_id}/client_secret"


def _ours(address: str) -> Ours:
    return Ours(entity_id=f"{address}{SAML_NAME}", answer_url=f"{address}{SAML_ANSWER}")


def answer_addresses(address: str) -> list[str]:
    """What an admin enters at an OIDC provider, and at a SAML provider."""
    return [f"{address}{OIDC_ANSWER}", f"{address}{SAML_ANSWER}"]


def _place(url: str) -> tuple[str, int]:
    place = urlsplit(url)
    return (place.hostname or "").lower(), place.port or 443


def _saml(known: KnownProvider) -> SamlSettings:
    if not isinstance(known.settings, SamlSettings):
        raise ProviderNotFoundError("This login service changes its keys by itself.")
    return known.settings


def _text(settings: ProviderSettings) -> str:
    return json.dumps(asdict(settings), ensure_ascii=False)


def _known(row: IdentityProviderRow) -> KnownProvider:
    found = json.loads(row.settings)
    settings: ProviderSettings
    kind: Kind = "oidc" if row.kind == "oidc" else "saml"
    match kind:
        case "oidc":
            settings = OidcSettings(**found)
        case "saml":
            settings = SamlSettings(**{**found, "certificates": tuple(found["certificates"])})
        case _:
            assert_never(kind)
    return KnownProvider(id=row.id, name=row.name, settings=settings, added_at=row.added_at)


def _details(name: str, settings: ProviderSettings) -> dict[str, str | int]:
    if isinstance(settings, OidcSettings):
        return {"name": name[:100], "kind": "oidc", "issuer": clean_name(settings.issuer, "")}
    return {
        "name": name[:100],
        "kind": "saml",
        "issuer": clean_name(settings.entity_id, ""),
        "certificates": len(settings.certificates),
    }
