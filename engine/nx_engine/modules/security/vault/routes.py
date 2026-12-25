"""Routes for the vaults of the customer. No route gives a value from a vault."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr

from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.security.audit.routes import leaves, leaves_none
from nx_engine.modules.security.identity.rights import MARK
from nx_engine.modules.security.vault.references import NAME, Reference
from nx_engine.modules.security.vault.service import Vault, Vaults
from nx_engine.modules.security.vault.settings import VaultSettings, hosts

router = APIRouter(prefix="/vaults")
ADMINS = {MARK: "manage everywhere"}


def _service() -> Vaults:
    from nx_engine.modules.security.service import for_workspace

    return for_workspace().vaults


Service = Annotated[Vaults, Depends(_service)]
Text = Annotated[str, Field(max_length=500, pattern=r"^[^\x00-\x1f\x7f]*$")]


class VaultLogin(ContractModel):
    """Where the vault is, and how the app logs in. Nothing here is secret."""

    way: Literal["credential", "token", "computer"]
    """`credential`: with a name and a password. `token`: with a token, only in HashiCorp Vault. `computer`:
    the cluster or the cloud knows this computer, so there is no password."""
    begins_with: Text = ""
    """The app reads only what begins with this. Whoever builds in the project can use all of it."""
    test_path: Annotated[Text, Field(min_length=1)]
    """A secret that the app reads to test the vault, with “#” and a field when it has several."""
    address: Text = ""
    internal: bool = False
    client_id: Text = ""
    namespace: Text = ""
    mount: Text = "secret"
    version: Literal[1, 2] = 2
    login_path: Text = ""
    role: Text = ""
    tenant: Text = ""
    region: Text = ""
    google_project: Text = ""

    def settings(self) -> VaultSettings:
        return VaultSettings(**{name: getattr(self, name) for name in VaultLogin.model_fields})

    @classmethod
    def from_settings(cls, settings: VaultSettings) -> Self:
        return cls(**{name: getattr(settings, name) for name in VaultLogin.model_fields})


class VaultChange(ContractModel):
    login: VaultLogin
    credential: Annotated[SecretStr, Field(max_length=20_000)] | None = None
    """The secret ID, the client secret, the secret access key, the JSON file or the token. When you change a
    vault, nothing here means that the one from before stays."""

    def credential_value(self) -> str | None:
        return self.credential.get_secret_value().strip() or None if self.credential else None


class NewVault(VaultChange):
    name: Annotated[str, Field(pattern=f"^{NAME}$")]
    """It is part of every reference, so it never changes."""
    kind: Literal["hashicorp", "azure", "aws", "google"]
    project_id: Id | None = None
    """Only this project can use it. None: every project."""


class VaultPlace(ContractModel):
    """What a form knows so far about where the vault is."""

    kind: Literal["hashicorp", "azure", "aws", "google"]
    way: Literal["credential", "token", "computer"]
    address: Text = ""
    region: Text = ""


class VaultHosts(ContractModel):
    hosts: list[str]
    """With the port when it is not the usual one. Empty while the address or the region is not right yet."""


class VaultView(ContractModel):
    id: Id
    name: str
    kind: Literal["hashicorp", "azure", "aws", "google"]
    project_id: Id | None
    login: VaultLogin
    example: str
    """A reference that works, to copy."""
    used_by: list[str]
    """What the passwords are for that come from it."""
    added_at: UtcDatetime
    answered_at: UtcDatetime
    """The last time it gave a secret. The app notes this once an hour."""
    failing_since: UtcDatetime | None
    problem: str | None
    next_step: str | None

    @classmethod
    def of(cls, service: Vaults, vault: Vault) -> Self:
        path, _, field = vault.settings.test_path.partition("#")
        return cls(
            id=vault.id,
            name=vault.name,
            kind=vault.kind,
            project_id=vault.project_id,
            login=VaultLogin.from_settings(vault.settings),
            example=str(Reference(vault.name, path, field or None)),
            used_by=service.used_by(vault),
            added_at=vault.added_at,
            answered_at=vault.answered_at,
            failing_since=vault.failing_since,
            problem=vault.problem,
            next_step=vault.next_step,
        )


@router.get("", openapi_extra=ADMINS)
def list_vaults(service: Service) -> list[VaultView]:
    """The vaults from which the app reads passwords."""
    return [VaultView.of(service, it) for it in service.all()]


@router.post("", status_code=201, openapi_extra=ADMINS | leaves("security.vault_added"))
def add_vault(service: Service, body: NewVault) -> VaultView:
    """Read passwords from this vault from now on. It is added only when the app can read the secret for the
    test."""
    added = service.add(
        name=body.name, kind=body.kind, project_id=body.project_id,
        settings=body.login.settings(), credential=body.credential_value(),
    )  # fmt: skip
    return VaultView.of(service, added)


@router.post(
    "/hosts",
    openapi_extra=ADMINS | leaves_none("Changes nothing: it says what the app would connect to."),
)
def get_vault_hosts(body: VaultPlace) -> VaultHosts:
    """Every address that the app may connect to once this vault is saved. Nothing is sent there yet."""
    settings = VaultSettings(way=body.way, address=body.address, region=body.region, test_path="")
    return VaultHosts(hosts=list(hosts(body.kind, settings)))


@router.put("/{vault_id}", openapi_extra=ADMINS | leaves("security.vault_changed"))
def change_vault(service: Service, vault_id: Id, body: VaultChange) -> VaultView:
    """Change where it is or how the app logs in. The app reads the secret for the test first."""
    changed = service.change(
        vault_id, settings=body.login.settings(), credential=body.credential_value()
    )
    return VaultView.of(service, changed)


@router.delete(
    "/{vault_id}", status_code=204, openapi_extra=ADMINS | leaves("security.vault_removed")
)
def remove_vault(service: Service, vault_id: Id) -> None:
    """Refused while a password comes from it."""
    service.remove(vault_id)


@router.post(
    "/{vault_id}/test",
    openapi_extra=ADMINS | leaves("security.vault_failed", "security.vault_works_again"),
)
def test_vault(service: Service, vault_id: Id) -> VaultView:
    """Log in again, and read the secret for the test. Nobody gets to see it."""
    return VaultView.of(service, service.test(vault_id))
