"""Routes of the login. They answer on the team server only.

`/sign-in/...` is open to everybody, because nobody is signed in yet. `/session` and `/sessions`
are for the person who is signed in. `/identity/...` is for admins, and for the first setup.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Cookie, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import Field, SecretStr

from nx_engine.contracts.security import Right, SecurityError
from nx_engine.core import host
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.identity import pages, who
from nx_engine.modules.security.identity.oidc import SCOPES, OidcSettings
from nx_engine.modules.security.identity.options import Limits
from nx_engine.modules.security.identity.provider import clean_name, ending_soon
from nx_engine.modules.security.identity.providers import ROUTES, KnownProvider, answer_addresses
from nx_engine.modules.security.identity.rights import (
    MARK,
    RIGHTS_OF,
    ROLE_TITLES,
    TITLES,
    in_order,
    title_of,
)
from nx_engine.modules.security.identity.roles import Grant, Role, RoleRule, key_of
from nx_engine.modules.security.identity.saml import read_metadata
from nx_engine.modules.security.identity.service import IdentityService
from nx_engine.modules.security.identity.sessions import OpenSession, SignedOutError
from nx_engine.modules.security.identity.sign_in import TIME_TO_SIGN_IN, Done

COOKIE = "nx-sign-in"
SCIM_PLACE = "/api/v1/security/scim/v2"
ADMINS = {MARK: "manage everywhere"}


class NoLoginHereError(SecurityError):
    code = "security.login_not_available"
    status = 404
    next_step = "Connect the app to a team server to sign in."


def _service() -> IdentityService:
    from nx_engine.modules.security.service import for_workspace

    if not who.on_server():
        raise NoLoginHereError("The app on this computer has one user and no login.")
    return for_workspace().identity


Service = Annotated[IdentityService, Depends(_service)]


def _signed_in() -> who.Caller:
    caller = who.caller()
    if caller is None or caller.session_id is None:
        raise SignedOutError("Nobody is signed in.")
    return caller


SignedIn = Annotated[who.Caller, Depends(_signed_in)]

router = APIRouter()

# -- sign in ------------------------------------------------------------------------------- #

Text = Annotated[str, Field(min_length=1, max_length=300)]
ONE_LINE = r"^[^\x00-\x1f\x7f]*$"


class SignInChoice(ContractModel):
    id: Id
    name: str


class SignInOptions(ContractModel):
    choices: list[SignInChoice]
    setup_is_open: bool
    """Nobody has signed in as an admin yet. The app then asks for the setup code."""


class SignInCode(ContractModel):
    code: Annotated[SecretStr, Field(max_length=200)]
    verifier: Annotated[SecretStr, Field(min_length=43, max_length=128)]
    device: Text


class NewSessionView(ContractModel):
    token: str
    """The app keeps it in the secret store of the computer."""
    ends_at: UtcDatetime
    person_id: Id
    name: str


@router.get("/sign-in")
def get_sign_in_options(service: Service) -> SignInOptions:
    """How people can sign in to this team server."""
    return SignInOptions(
        choices=[SignInChoice(id=it.id, name=it.name) for it in service.providers.all()],
        setup_is_open=service.options.setup_is_open(),
    )


@router.get("/sign-in/start", response_class=RedirectResponse, status_code=302)
def start_sign_in(
    service: Service,
    provider: Annotated[str, Query(max_length=64)],
    challenge: Annotated[str, Query(max_length=43, description="PKCE, S256")],
    state: Annotated[str, Query(max_length=200)],
    port: Annotated[int | None, Query(description="where the app listens on 127.0.0.1")] = None,
    browser: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> Response:
    """The app opens this address in the browser of the person."""
    try:
        begun = service.sign_ins.start(
            provider, challenge=challenge, app_state=state, port=port, browser=browser
        )
    except SecurityError as error:
        return pages.refused(error)
    answer = RedirectResponse(begun.url, status_code=302, headers={"cache-control": "no-store"})
    # The answer of a SAML provider is a form from another site, so the cookie has to be allowed
    # there. It opens nothing by itself: it only shows that this browser began the sign-in.
    answer.set_cookie(
        COOKIE,
        begun.browser,
        max_age=int(TIME_TO_SIGN_IN.total_seconds()),
        path=ROUTES,
        secure=True,
        httponly=True,
        samesite="none",
    )
    return answer


@router.get("/sign-in/oidc/answer", response_class=RedirectResponse, status_code=303)
def take_oidc_answer(
    request: Request,
    service: Service,
    browser: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> Response:
    """The provider sends the browser here. It goes on to the app with a code."""
    form = dict(request.query_params)
    try:
        done = service.sign_ins.answer("oidc", form.get("state"), browser, form)
    except SecurityError as error:
        return pages.refused(error)
    return _back_to_app(done)


@router.post(
    "/sign-in/saml/answer",
    response_class=RedirectResponse,
    status_code=303,
    openapi_extra=leaves("security.signed_in", "security.sign_in_refused"),
)
def take_saml_answer(
    service: Service,
    answer: Annotated[str, Form(alias="SAMLResponse", max_length=2_000_000)],
    state: Annotated[str | None, Form(alias="RelayState", max_length=200)] = None,
    browser: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> Response:
    """The provider lets the browser send its signed answer here."""
    try:
        done = service.sign_ins.answer("saml", state, browser, {"SAMLResponse": answer})
    except SecurityError as error:
        return pages.refused(error)
    return _back_to_app(done)


def _back_to_app(done: Done) -> Response:
    if done.port is None:
        return pages.with_code(done.name, done.code)
    # Both parts are made of letters, digits, “-” and “_”, so nothing has to be encoded.
    return RedirectResponse(
        f"http://127.0.0.1:{done.port}/signed-in?code={done.code}&state={done.app_state}",
        status_code=303,
        headers={"cache-control": "no-store", "referrer-policy": "no-referrer"},
    )


@router.get("/sign-in/saml/metadata", response_class=Response)
def get_saml_metadata(service: Service) -> Response:
    """For the provider: the name and the address of this server."""
    return Response(service.providers.our_metadata(), media_type="application/samlmetadata+xml")


class EmergencySignIn(ContractModel):
    code: Annotated[SecretStr, Field(max_length=100)]
    name: Annotated[str, Field(min_length=2, max_length=100, pattern=ONE_LINE)]
    """Nobody can check it. The log and the alert say so."""
    why: Annotated[str, Field(min_length=10, max_length=250, pattern=ONE_LINE)]
    device: Text


@router.post("/sign-in/emergency", openapi_extra=leaves("security.emergency_started"))
def sign_in_with_emergency_code(service: Service, body: EmergencySignIn) -> NewSessionView:
    """When the login service does not work: an hour with what an Admin may do, to repair the login."""
    opened = service.sessions.begin_emergency(
        body.code.get_secret_value(),
        name=clean_name(body.name, "Unknown"),
        why=body.why.strip(),
        device=clean_name(body.device, "Unknown device")[:100],
    )
    return NewSessionView(
        token=opened.token,
        ends_at=opened.ends_at,
        person_id=opened.actor.id,
        name=opened.actor.name,
    )


@router.post("/sign-in/exchange", openapi_extra=leaves("security.signed_in"))
def exchange_sign_in_code(service: Service, body: SignInCode) -> NewSessionView:
    """The app gives the code and its own secret, and gets a session. Works once."""
    opened = service.sign_ins.exchange(
        body.code.get_secret_value().strip(), body.verifier.get_secret_value(), body.device
    )
    return NewSessionView(
        token=opened.token,
        ends_at=opened.ends_at,
        person_id=opened.actor.id,
        name=opened.actor.name,
    )


# -- my session ------------------------------------------------------------------------------ #


class GrantView(ContractModel):
    role: str
    title: str
    project_id: Id | None
    """None means every project."""

    @classmethod
    def of(cls, grant: Grant) -> Self:
        role = grant.role
        return cls(role=key_of(role), title=title_of(role), project_id=grant.project_id or None)


class SessionView(ContractModel):
    id: Id
    device: str
    started_at: UtcDatetime
    used_at: UtcDatetime
    ends_at: UtcDatetime
    is_this_one: bool

    @classmethod
    def of(cls, session: OpenSession, this: str | None) -> Self:
        return cls(
            id=session.id,
            device=session.device,
            started_at=session.started_at,
            used_at=session.used_at,
            ends_at=session.ends_at,
            is_this_one=session.id == this,
        )


class Me(ContractModel):
    person_id: Id
    name: str
    grants: list[GrantView]
    ends_at: UtcDatetime | None


@router.get("/session")
def get_my_session(_service: Service, me: SignedIn) -> Me:
    """Who is signed in, with which roles, and until when."""
    return Me(
        person_id=me.actor.id,
        name=me.actor.name,
        grants=[GrantView.of(it) for it in me.grants],
        ends_at=me.ends_at,
    )


@router.delete("/session", status_code=204, openapi_extra=leaves("security.signed_out"))
def sign_out(service: Service, me: SignedIn) -> None:
    """End this session. The others of the same person go on."""
    assert me.session_id is not None
    service.sessions.end(me.session_id)


@router.get("/sessions")
def list_my_sessions(service: Service, me: SignedIn) -> list[SessionView]:
    """Every place where this person is signed in, the newest first."""
    return [SessionView.of(it, me.session_id) for it in service.sessions.of(me.actor.id)]


@router.delete("/sessions", status_code=204, openapi_extra=leaves("security.signed_out_everywhere"))
def sign_out_everywhere(service: Service, me: SignedIn) -> None:
    """End every session of this person, also this one."""
    service.sessions.end_all(me.actor.id)


# -- roles and rights --------------------------------------------------------------------------- #


class ProjectRights(ContractModel):
    project_id: Id
    rights: list[Right]
    """Also those that the person has for every project."""


class MyRights(ContractModel):
    """What the screens hide. The engine checks each request again."""

    everywhere: list[Right]
    """For every project, and for what all projects share."""
    projects: list[ProjectRights]
    people_sign_in: bool
    """False in the desktop app, and on a server that has one token for all."""
    on_team_server: bool
    """False in the desktop app only."""


class RightView(ContractModel):
    id: Right
    title: str


class RoleView(ContractModel):
    id: Role
    title: str
    rights: list[Right]


class Roles(ContractModel):
    roles: list[RoleView]
    rights: list[RightView]


@router.get("/my-rights", openapi_extra={MARK: "everyone"})
def get_my_rights() -> MyRights:
    """What whoever asks may do. The user of the desktop app may do everything."""
    everywhere, projects = who.rights()
    return MyRights(
        everywhere=everywhere,
        projects=[ProjectRights(project_id=it, rights=rights) for it, rights in projects.items()],
        people_sign_in=who.on_server(),
        on_team_server=host.current().is_server,
    )


@router.get("/roles", openapi_extra={MARK: "everyone"})
def list_roles() -> Roles:
    """The roles, and what each may do."""
    return Roles(
        roles=[
            RoleView(id=role, title=ROLE_TITLES[role], rights=in_order(RIGHTS_OF[role]))
            for role in Role
        ],
        rights=[RightView(id=right, title=TITLES[right]) for right in Right],
    )


# -- settings of the login --------------------------------------------------------------------- #


class CertificateView(ContractModel):
    fingerprint: str
    ends_at: UtcDatetime


class PeopleListView(ContractModel):
    """The login service sends its people and groups by itself (SCIM)."""

    decides: bool
    """Only people from the list get in, and their roles come from the groups in the list."""
    token_made_at: UtcDatetime
    heard_at: UtcDatetime | None
    people: int
    groups: int


class ProviderView(ContractModel):
    id: Id
    kind: Literal["oidc", "saml"]
    name: str
    address: str
    """What the provider calls itself."""
    client_id: str | None
    groups_from: str
    certificates: list[CertificateView]
    ends_soon_at: UtcDatetime | None
    """The login stops working then, unless somebody adds the next certificate."""
    people_list: PeopleListView | None

    @classmethod
    def of(cls, known: KnownProvider, service: IdentityService) -> Self:
        settings, certificates = known.settings, service.providers.certificates(known)
        sync = next((it for it in service.directory.all() if it.provider_id == known.id), None)
        if isinstance(settings, OidcSettings):
            address, client_id, groups = settings.issuer, settings.client_id, settings.groups_claim
        else:
            address, client_id, groups = settings.entity_id, None, settings.groups_attribute
        return cls(
            id=known.id,
            kind=known.kind,
            name=known.name,
            address=address,
            client_id=client_id,
            groups_from=groups,
            certificates=[
                CertificateView(fingerprint=it.fingerprint, ends_at=it.ends_at)
                for it in certificates
            ],
            ends_soon_at=ending_soon(certificates, service.now()),
            people_list=PeopleListView(
                decides=sync.decides,
                token_made_at=sync.token_made_at,
                heard_at=sync.heard_at,
                people=sync.people,
                groups=sync.groups,
            )
            if sync
            else None,
        )


class RoleRuleView(ContractModel):
    id: Id
    provider_id: Id
    group: str
    role: str
    """One of the four roles, or `custom:` and the ID of a custom role."""
    role_title: str
    project_id: Id | None

    @classmethod
    def of(cls, rule: RoleRule) -> Self:
        return cls(
            id=rule.id,
            provider_id=rule.provider_id,
            group=rule.group,
            role=key_of(rule.role),
            role_title=title_of(rule.role),
            project_id=rule.project_id or None,
        )


class LimitsView(ContractModel):
    longest_minutes: int
    idle_minutes: int


class IdentityView(ContractModel):
    address: str | None
    answer_addresses: list[str]
    """What an admin enters at the provider."""
    limits: LimitsView
    setup_is_open: bool
    providers: list[ProviderView]
    role_rules: list[RoleRuleView]


class ServerAddress(ContractModel):
    address: Text


class NewOidcProvider(ContractModel):
    name: Text
    issuer: Annotated[str, Field(pattern=r"^https://", max_length=500)]
    client_id: Text
    client_secret: SecretStr | None = None
    """Empty for a public client, which has only PKCE."""
    scopes: Text = SCOPES
    groups_claim: Text = "groups"
    subject_claim: Text = "sub"
    internal: bool = False
    """The provider is in the company's own network."""


class NewSamlProvider(ContractModel):
    name: Text
    metadata: Annotated[str, Field(max_length=1_000_000)]
    """The metadata file of the provider."""
    groups_attribute: Text = "groups"
    name_attribute: Text = "name"
    email_attribute: Text = "email"


class NewCertificate(ContractModel):
    certificate: Annotated[str, Field(max_length=20_000)]


class NewClientSecret(ContractModel):
    client_secret: SecretStr


RoleKey = Annotated[
    str, Field(pattern=r"^(admin|builder|approver|viewer|custom:[0-9a-f-]{1,64})$", max_length=80)
]


class NewRoleRule(ContractModel):
    provider_id: Id
    group: Text
    role: RoleKey
    project_id: Id | None = None


@router.get("/identity")
def get_identity_settings(service: Service) -> IdentityView:
    """Everything about the sign-in: providers, roles of groups, and limits."""
    limits, address = service.options.limits(), service.options.address()
    return IdentityView(
        address=address,
        answer_addresses=answer_addresses(address) if address else [],
        limits=LimitsView(
            longest_minutes=_minutes(limits.longest), idle_minutes=_minutes(limits.idle)
        ),
        setup_is_open=service.options.setup_is_open(),
        providers=[ProviderView.of(it, service) for it in service.providers.all()],
        role_rules=[RoleRuleView.of(it) for it in service.rules.all()],
    )


def _minutes(time: timedelta) -> int:
    return int(time.total_seconds() // 60)


@router.put("/identity/address", openapi_extra=leaves("security.server_address_changed"))
def set_server_address(service: Service, body: ServerAddress) -> ServerAddress:
    """The address that people type. The providers send their answers there."""
    return ServerAddress(address=service.options.set_address(body.address))


@router.put(
    "/identity/limits", status_code=204, openapi_extra=leaves("security.session_limits_changed")
)
def set_session_limits(service: Service, body: LimitsView) -> None:
    """How long new sessions last, and how long any session goes on without use."""
    service.options.set_limits(
        Limits(
            longest=timedelta(minutes=body.longest_minutes),
            idle=timedelta(minutes=body.idle_minutes),
        )
    )


@router.post(
    "/identity/providers/oidc", status_code=201, openapi_extra=leaves("security.provider_added")
)
def add_oidc_provider(service: Service, body: NewOidcProvider) -> ProviderView:
    """Ask an OIDC provider for its description, and save it when it fits."""
    secret = body.client_secret.get_secret_value() if body.client_secret else None
    settings = OidcSettings(
        issuer=body.issuer,
        client_id=body.client_id,
        scopes=body.scopes,
        groups_claim=body.groups_claim,
        subject_claim=body.subject_claim,
        internal=body.internal,
    )
    return _view(service, service.providers.add_oidc(body.name, settings, secret or None))


@router.post(
    "/identity/providers/saml", status_code=201, openapi_extra=leaves("security.provider_added")
)
def add_saml_provider(service: Service, body: NewSamlProvider) -> ProviderView:
    """Read the metadata of a SAML provider, and save its address and certificates."""
    settings = replace(
        read_metadata(body.metadata),
        groups_attribute=body.groups_attribute,
        name_attribute=body.name_attribute,
        email_attribute=body.email_attribute,
    )
    return _view(service, service.providers.add_saml(body.name, settings))


def _view(service: IdentityService, provider_id: str) -> ProviderView:
    return ProviderView.of(service.providers.get(provider_id), service)


@router.post(
    "/identity/providers/{provider_id}/check",
    openapi_extra=leaves("security.address_allowed", "security.address_taken_back"),
)
def check_provider(service: Service, provider_id: Id) -> ProviderView:
    """Ask the provider for its description again. An error says why nobody can sign in."""
    service.providers.check(provider_id)
    return _view(service, provider_id)


@router.put(
    "/identity/providers/{provider_id}/client-secret",
    status_code=204,
    openapi_extra=leaves("security.secret_saved"),
)
def set_client_secret(service: Service, provider_id: Id, body: NewClientSecret) -> None:
    """Replace the client secret of an OIDC provider."""
    service.providers.set_client_secret(provider_id, body.client_secret.get_secret_value())


@router.post(
    "/identity/providers/{provider_id}/certificates",
    status_code=201,
    openapi_extra=leaves("security.provider_changed"),
)
def add_certificate(service: Service, provider_id: Id, body: NewCertificate) -> ProviderView:
    """Accept a second certificate, so that the provider can change it without a break."""
    service.providers.add_certificate(provider_id, body.certificate)
    return _view(service, provider_id)


@router.delete(
    "/identity/providers/{provider_id}/certificates/{fingerprint}",
    openapi_extra=leaves("security.provider_changed"),
)
def remove_certificate(service: Service, provider_id: Id, fingerprint: str) -> ProviderView:
    """Stop accepting a certificate. The last one stays."""
    service.providers.remove_certificate(provider_id, fingerprint)
    return _view(service, provider_id)


@router.delete(
    "/identity/providers/{provider_id}",
    status_code=204,
    openapi_extra=leaves("security.provider_removed"),
)
def remove_provider(service: Service, provider_id: Id) -> None:
    """Signs out everybody who came through this provider."""
    service.providers.remove(provider_id)


# -- the list of people that a login service sends (SCIM) ---------------------------------------- #


class PeopleListToken(ContractModel):
    address: str
    token: str
    """Shown once. The server keeps only a digest of it."""


class PeopleListChange(ContractModel):
    decides: bool


@router.post(
    "/identity/providers/{provider_id}/people-list/token",
    status_code=201,
    openapi_extra=ADMINS | leaves("security.sync_token_made"),
)
def make_people_list_token(service: Service, provider_id: Id) -> PeopleListToken:
    """Let this login service send its people and groups. An earlier token stops working now."""
    service.providers.get(provider_id)
    address = service.options.address() or ""
    token = service.directory.turn_on(provider_id)
    return PeopleListToken(address=f"{address}{SCIM_PLACE}", token=token)


@router.put(
    "/identity/providers/{provider_id}/people-list",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.sync_decides_changed"),
)
def change_people_list(service: Service, provider_id: Id, body: PeopleListChange) -> None:
    """Let the list decide who gets in and with which roles, or let each sign-in say it."""
    service.directory.let_it_decide(provider_id, body.decides)


@router.delete(
    "/identity/providers/{provider_id}/people-list",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.sync_turned_off"),
)
def remove_people_list(service: Service, provider_id: Id) -> None:
    """Forget the list and its token. The groups of each sign-in count again."""
    service.directory.turn_off(provider_id)


@router.post(
    "/identity/providers/{provider_id}/people-list/people/{synced_person_id}/access",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.access_given_back"),
)
def give_access_back(service: Service, provider_id: Id, synced_person_id: Id) -> None:
    """Let somebody in again whom the login service switched off once, and on again."""
    service.directory.give_back(provider_id, synced_person_id)


@router.post(
    "/identity/role-rules", status_code=201, openapi_extra=leaves("security.role_rule_added")
)
def add_role_rule(service: Service, body: NewRoleRule) -> RoleRuleView:
    """Give everybody in a group of the provider a role, for one project or for all."""
    service.providers.get(body.provider_id)
    role = service.rules.role(body.role)
    if who.lets_approve(role):
        who.not_in_an_emergency()
    return RoleRuleView.of(
        service.rules.add(
            provider_id=body.provider_id,
            group=body.group.strip(),
            role=role,
            project_id=body.project_id or "",
        )
    )


@router.delete(
    "/identity/role-rules/{rule_id}",
    status_code=204,
    openapi_extra=leaves("security.role_rule_removed"),
)
def remove_role_rule(service: Service, rule_id: Id) -> None:
    """Take a role away from a group. It counts from the next request on."""
    service.rules.remove(rule_id, may_be_last=service.options.setup_is_open())
