"""Routes of `security`. The app adds `/api/v1/security` in front of each path.

Each route that changes something names the action that it leaves in the activity log:
`openapi_extra=leaves("security.address_allowed")`. See `audit/routes.py`.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import Field, SecretStr, WithJsonSchema

from nx_engine.contracts.security import (
    ActorKind,
    AuditCategory,
    AuditEntry,
    AuditFilter,
    AuditHead,
    AuditResult,
    EgressConnection,
    EgressPurpose,
    EgressRefusal,
    EgressRule,
    EgressState,
    Secret,
    SecretInfo,
    SecretNotFoundError,
    SecretState,
    SecretStoreState,
    SecretStoreStatus,
    WorkspaceLock,
    WorkspaceLockedError,
)
from nx_engine.core import db, host
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.security import licences, protection
from nx_engine.modules.security.alerts import routes as alert_routes
from nx_engine.modules.security.audit import export
from nx_engine.modules.security.audit.routes import leaves, leaves_none
from nx_engine.modules.security.console import routes as console_routes
from nx_engine.modules.security.egress.journal import Destination
from nx_engine.modules.security.emergency import routes as emergency_routes
from nx_engine.modules.security.identity import people_routes, service_account_routes
from nx_engine.modules.security.identity import routes as identity_routes
from nx_engine.modules.security.identity.scim import routes as scim_routes
from nx_engine.modules.security.log_export import routes as log_export_routes
from nx_engine.modules.security.retention import routes as retention_routes
from nx_engine.modules.security.service import SecurityService, for_workspace, keeper
from nx_engine.modules.security.vault import routes as vault_routes

router = APIRouter()
router.include_router(identity_routes.router)
router.include_router(scim_routes.router)
router.include_router(people_routes.router)
router.include_router(service_account_routes.router)
router.include_router(vault_routes.router)
router.include_router(protection.router)
router.include_router(console_routes.router)
router.include_router(emergency_routes.router)
router.include_router(alert_routes.router)
router.include_router(log_export_routes.router)
router.include_router(retention_routes.router)


_NOT_IN_THE_TABLE = {
    EgressPurpose.DOCUMENT_READING,
    EgressPurpose.IDENTITY_PROVIDER,
    EgressPurpose.KEY_SERVICE,
    EgressPurpose.TEAM_SERVER,
    EgressPurpose.TICKETS,
    EgressPurpose.VAULT,
}
ShownPurpose = Annotated[
    EgressPurpose,
    WithJsonSchema(
        {"type": "string", "enum": [it for it in EgressPurpose if it not in _NOT_IN_THE_TABLE]}
    ),
]
"""Leaves some out of the description until the table of dev39 in
`features/desktop/connection/steps.ts` knows them (asked on #3). The answers have them already."""


def _service() -> SecurityService:
    """These routes exist only while the real module is enabled, so the real one answers."""
    return for_workspace()


# -- activity log ------------------------------------------------------------------------- #


class ActivityEntry(ContractModel):
    number: int
    id: Id
    at: UtcDatetime
    actor: str
    actor_kind: ActorKind
    actor_id: str
    """Empty in the desktop app, which has one user."""
    action: str
    category: AuditCategory
    object_type: str
    object_id: str
    project_id: str | None
    result: AuditResult
    details: dict[str, str | int | bool | None]
    digest: str

    @classmethod
    def of(cls, entry: AuditEntry) -> Self:
        return cls(
            number=entry.number,
            id=entry.id,
            at=entry.at,
            actor=entry.actor.name,
            actor_kind=entry.actor.kind,
            actor_id=entry.actor.id,
            action=entry.action,
            category=entry.category,
            object_type=entry.object_type,
            object_id=entry.object_id,
            project_id=entry.project_id,
            result=entry.result,
            details=dict(entry.details),
            digest=entry.digest,
        )


class ActivityLogEnd(ContractModel):
    """The last entry. Keep it outside this computer to prove later that nobody replaced
    the log."""

    number: int
    digest: str

    @classmethod
    def of(cls, head: AuditHead | None) -> Self | None:
        return cls(number=head.number, digest=head.digest) if head else None


class ActivityLogCheck(ContractModel):
    intact: bool
    checked: int
    last_entry: ActivityLogEnd | None
    first_damaged: int | None
    reason: str | None


def _filter(
    text: Annotated[str | None, Query(max_length=200)] = None,
    category: Annotated[list[AuditCategory] | None, Query()] = None,
    result: Annotated[list[AuditResult] | None, Query()] = None,
    object_type: str | None = None,
    object_id: str | None = None,
    project_id: str | None = None,
    since: UtcDatetime | None = None,
    until: UtcDatetime | None = None,
) -> AuditFilter:
    return AuditFilter(
        text=text,
        categories=category or (),
        results=result or (),
        object_type=object_type,
        object_id=object_id,
        project_id=project_id,
        since=since,
        until=until,
    )


FilterQuery = Annotated[AuditFilter, Depends(_filter)]


@router.get("/activity")
def list_activity(wanted: FilterQuery, page: PageQuery) -> Page[ActivityEntry]:
    """Search the activity log, the newest entry first."""
    found = _service().audit.search(wanted, cursor=page.cursor, limit=page.limit)
    return Page(
        items=[ActivityEntry.of(entry) for entry in found.entries], next_cursor=found.next_cursor
    )


@router.get("/activity/check")
def check_activity_log(
    number: Annotated[int | None, Query(ge=1)] = None,
    digest: Annotated[str | None, Query(pattern="^[0-9a-f]{64}$")] = None,
) -> ActivityLogCheck:
    """Read the whole log and name the first damaged place. With the number and the digest of an
    earlier export, also check that the log still has that entry."""
    expected = AuditHead(number=number, digest=digest) if number and digest else None
    check = _service().audit.verify(expected)
    return ActivityLogCheck(
        intact=check.intact,
        checked=check.checked,
        last_entry=ActivityLogEnd.of(check.head),
        first_damaged=check.first_damaged,
        reason=check.reason,
    )


@router.get("/activity/export", response_class=StreamingResponse)
def export_activity(
    wanted: FilterQuery, file_format: Annotated[Literal["csv", "jsonl"], Query(alias="format")]
) -> StreamingResponse:
    """The entries as a file, the oldest first. The export itself is noted in the log."""
    audit = _service().audit
    audit.record(
        "security.activity_exported",
        "activity_log",
        "activity_log",
        {"format": file_format},
        category=AuditCategory.SECURITY,
    )
    return StreamingResponse(
        export.lines(audit.all(wanted), audit.head(), file_format),
        media_type="text/csv; charset=utf-8" if file_format == "csv" else "application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="activity-log.{file_format}"'},
    )


# -- secrets -------------------------------------------------------------------------------- #


class SecretStoreView(ContractModel):
    state: SecretStoreState
    name: str
    reason: str | None
    next_step: str | None

    @classmethod
    def of(cls, status: SecretStoreStatus) -> Self:
        return cls(
            state=status.state, name=status.name, reason=status.reason, next_step=status.next_step
        )


class SecretView(ContractModel):
    """What the app may show about a secret. No route gives the value."""

    name: str
    label: str
    state: SecretState
    updated_at: UtcDatetime
    screen_path: str | None
    reference: str | None
    """Where it lies in a vault of the customer. Then the app has no value."""

    @classmethod
    def of(cls, info: SecretInfo) -> Self:
        return cls(
            name=info.name,
            label=info.label,
            state=info.state,
            updated_at=info.updated_at,
            screen_path=info.screen_path,
            reference=info.reference,
        )


class SecretsView(ContractModel):
    store: SecretStoreView
    secrets: list[SecretView]


class SecretEntry(ContractModel):
    """A new value for a secret that is on the list."""

    name: str = Field(max_length=200)
    value: SecretStr
    """Or a reference to a vault, such as "vault:claims/crm/login#password"."""
    session_only: bool = False
    """The user chose to keep it in memory only, because there is no safe store."""


NO_CONTENT = {"x-no-training-content": "a reference says where a password lies in a vault"}


@router.get("/secrets", openapi_extra=NO_CONTENT)
def list_secrets() -> SecretsView:
    """The secrets of this workspace by name, and the state of the store. Never a value."""
    secrets = _service().secrets
    return SecretsView(
        store=SecretStoreView.of(secrets.status()),
        secrets=[SecretView.of(info) for info in secrets.list()],
    )


@router.post(
    "/secrets/unlock",
    openapi_extra={"x-audit": "Changes no data: the operating system asks for its password."},
)
def unlock_secret_store() -> SecretStoreView:
    """Let the operating system ask the user to unlock the store. This can take minutes."""
    return SecretStoreView.of(_service().secrets.unlock())


@router.put(
    "/secrets",
    openapi_extra=leaves("security.secret_saved", "security.secret_kept_for_session") | NO_CONTENT,
)
def enter_secret_again(body: SecretEntry) -> SecretView:
    """Enter the value of a secret again, for example on a new computer."""
    secrets = _service().secrets
    if all(info.name != body.name for info in secrets.list()):
        raise SecretNotFoundError(
            "This secret is not on the list.",
            next_step="Enter it in the settings of the connection that needs it.",
        )
    value = Secret(body.value.get_secret_value())
    return SecretView.of(secrets.put(body.name, value, session_only=body.session_only))


@router.delete("/secrets", status_code=204, openapi_extra=leaves("security.secret_deleted"))
def delete_secret(name: Annotated[str, Query(max_length=200)]) -> None:
    """Remove a secret from the store of the operating system."""
    _service().secrets.delete(name)


# -- outgoing connections ----------------------------------------------------------------------- #


class ConnectionView(ContractModel):
    id: Id
    purpose: ShownPurpose
    host: str
    port: int
    started_at: UtcDatetime
    ended_at: UtcDatetime | None
    state: EgressState
    bytes_sent: int
    bytes_received: int
    refusal: EgressRefusal | None

    @classmethod
    def of(cls, connection: EgressConnection) -> Self:
        return cls(
            id=connection.id,
            purpose=connection.purpose,
            host=connection.host,
            port=connection.port,
            started_at=connection.started_at,
            ended_at=connection.ended_at,
            state=connection.state,
            bytes_sent=connection.bytes_sent,
            bytes_received=connection.bytes_received,
            refusal=connection.refusal,
        )


class DestinationView(ContractModel):
    """All connections to one address for one purpose, added up."""

    purpose: ShownPurpose
    host: str
    port: int
    connections: int
    refused: int
    bytes_sent: int
    bytes_received: int
    last_at: UtcDatetime

    @classmethod
    def of(cls, found: Destination) -> Self:
        return cls(
            purpose=found.purpose,
            host=found.host,
            port=found.port,
            connections=found.connections,
            refused=found.refused,
            bytes_sent=found.bytes_sent,
            bytes_received=found.bytes_received,
            last_at=found.last_at,
        )


class AllowedAddress(ContractModel):
    id: Id
    purpose: ShownPurpose
    host: str
    port: int
    internal: bool
    note: str
    added_at: UtcDatetime
    managed: bool

    @classmethod
    def of(cls, rule: EgressRule) -> Self:
        return cls(
            id=rule.id,
            purpose=rule.purpose,
            host=rule.host,
            port=rule.port,
            internal=rule.internal,
            note=rule.note,
            added_at=rule.added_at,
            managed=rule.managed,
        )


class NewAllowedAddress(ContractModel):
    purpose: ShownPurpose
    host: str = Field(max_length=255)
    port: int = Field(default=443, ge=1, le=65535)
    internal: bool = False
    """The user agreed that the address may be inside the company's network."""
    note: str = Field(default="", max_length=200)


class NetworkSettings(ContractModel):
    offline: bool
    proxy: str
    """`system`, `none`, or the address of a proxy."""
    certificate_file: str | None


class NetworkSettingsChange(ContractModel):
    """What is left out stays as it is."""

    offline: bool | None = None
    proxy: str | None = Field(default=None, max_length=300)
    certificate_file: str | None = Field(default=None, max_length=1000)
    """An empty text removes the file."""


@router.get("/connections")
def list_outgoing_connections(
    page: PageQuery,
    purpose: EgressPurpose | None = None,
    state: EgressState | None = None,
    host: Annotated[str | None, Query(max_length=255)] = None,
) -> Page[ConnectionView]:
    """Each connection that left this computer or was refused, the newest first."""
    found, cursor = _service().egress.journal.page(
        cursor=page.cursor, limit=page.limit, purpose=purpose, state=state, host=host
    )
    return Page(items=[ConnectionView.of(item) for item in found], next_cursor=cursor)


@router.get("/destinations")
def list_destinations() -> list[DestinationView]:
    """Each address once, with the number and the size of its connections."""
    return [DestinationView.of(item) for item in _service().egress.journal.destinations()]


@router.get("/allowed-addresses")
def list_allowed_addresses() -> list[AllowedAddress]:
    """The addresses that may be used, for each purpose."""
    return [AllowedAddress.of(rule) for rule in _service().egress.rules()]


@router.post(
    "/allowed-addresses", status_code=201, openapi_extra=leaves("security.address_allowed")
)
def allow_address(body: NewAllowedAddress) -> AllowedAddress:
    """Allow an address for one purpose. It counts from the next connection on."""
    rule = _service().egress.allow(
        body.host, body.port, body.purpose, internal=body.internal, note=body.note
    )
    return AllowedAddress.of(rule)


@router.delete(
    "/allowed-addresses/{address_id}",
    status_code=204,
    openapi_extra=leaves("security.address_taken_back"),
)
def take_back_address(address_id: Id) -> None:
    """Take the permission back. It counts from the next connection on."""
    _service().egress.take_back(address_id)


@router.get("/network-settings")
def get_network_settings() -> NetworkSettings:
    """How the app reaches the internet: offline mode, proxy, and the certificates of the company."""
    egress = _service().egress
    return NetworkSettings(
        offline=egress.offline, proxy=egress.proxy_setting, certificate_file=egress.certificate_file
    )


@router.patch(
    "/network-settings",
    openapi_extra=leaves(
        "security.offline_mode_changed",
        "security.proxy_changed",
        "security.certificate_file_changed",
    ),
)
def change_network_settings(body: NetworkSettingsChange) -> NetworkSettings:
    """Work offline, or name the company's proxy and its certificates."""
    egress = _service().egress
    if body.offline is not None:
        egress.set_offline(body.offline)
    if body.proxy is not None:
        egress.set_proxy(body.proxy)
    if body.certificate_file is not None:
        egress.set_certificate_file(body.certificate_file or None)
    return get_network_settings()


# -- the key of the workspace ---------------------------------------------------------------- #
#
# These routes work while no workspace is open, because they are the way to open it.


class WorkspaceKeyStatus(ContractModel):
    is_open: bool
    lock: WorkspaceLock | None
    """Why the workspace cannot be opened, when the user can do something about it."""
    detail: str | None
    next_step: str | None
    store: str
    """The secret store of this computer, in words."""
    key_is_saved: bool
    """False when the user enters the recovery key at each start."""
    recovery_key_made_at: UtcDatetime | None
    """Empty until the user has saved a recovery key. Remind them."""


class RecoveryKey(ContractModel):
    """Shown once. The app does not keep it."""

    recovery_key: str


class RecoveryKeyEntry(ContractModel):
    recovery_key: SecretStr = Field(max_length=200)


class RecoveryKeyEnd(ContractModel):
    last_group: str = Field(max_length=20)


@router.get("/workspace-key")
def read_workspace_key() -> WorkspaceKeyStatus:
    """Say whether the workspace is open, and what it needs."""
    kept = keeper()
    problem = kept.problem
    return WorkspaceKeyStatus(
        is_open=kept.unlocked is not None,
        lock=problem.reason if isinstance(problem, WorkspaceLockedError) else None,
        detail=problem.detail if problem else None,
        next_step=problem.next_step if problem else None,
        store=kept.store.name,
        key_is_saved=kept.unlocked is not None and kept.unlocked.key_is_saved,
        recovery_key_made_at=kept.recovery_made_at,
    )


@router.post(
    "/workspace-key/unlock-store",
    openapi_extra=leaves_none("Opens the workspace and changes nothing in it."),
)
def unlock_store() -> WorkspaceKeyStatus:
    """Ask the operating system to unlock its secret store, then open the workspace."""
    keeper().unlock_store()
    return _open_now()


@router.post("/workspace-key/recover", openapi_extra=leaves("security.workspace_recovered"))
def recover_workspace(body: RecoveryKeyEntry) -> WorkspaceKeyStatus:
    """Open the workspace with its recovery key, and save the key on this computer."""
    keeper().recover(body.recovery_key.get_secret_value())
    return _open_now()


@router.post(
    "/workspace-key/recovery-key",
    openapi_extra=leaves_none("The key counts only after it was confirmed."),
)
def make_recovery_key() -> RecoveryKey:
    """Make a new recovery key and show it this once. The old one works until it is confirmed."""
    return RecoveryKey(recovery_key=keeper().offer_recovery_key().reveal())


@router.post(
    "/workspace-key/recovery-key/confirm", openapi_extra=leaves("security.recovery_key_made")
)
def confirm_recovery_key(body: RecoveryKeyEnd) -> WorkspaceKeyStatus:
    """The user typed the last group, so a copy exists. From now on the new key counts."""
    kept = keeper()
    if kept.unlocked is None:
        kept.confirm_recovery_key(body.last_group)
        return _open_now()
    service = _service()
    with db.session():  # no new key without its entry in the activity log
        service.audit.record("security.recovery_key_made", "workspace", service.workspace_id)
        kept.confirm_recovery_key(body.last_group)
    return read_workspace_key()


def _open_now() -> WorkspaceKeyStatus:
    host.current().open(keeper().folder)
    return read_workspace_key()


# -- licences of the parts of the app, for "About" ---------------------------------------- #


class LicencePart(ContractModel):
    number: int
    """Its place on the list. Asks for its text."""

    name: str
    version: str
    licence: str
    found_in: str
    url: str
    has_text: bool


class LicenceText(ContractModel):
    text: str


@router.get("/licences")
def list_licences() -> list[LicencePart]:
    """All at once, because the list never grows while the app runs."""
    return [
        LicencePart(
            number=number,
            name=part.name,
            version=part.version,
            licence=part.licence,
            found_in=part.found_in,
            url=part.url,
            has_text=bool(part.texts),
        )
        for number, part in enumerate(licences.notices().parts)
    ]


@router.get("/licences/{number}")
def get_licence_text(number: int) -> LicenceText:
    """The whole text of one licence in the list under "About"."""
    return LicenceText(text=licences.notices().text_of(number))
