"""Routes for the page “Keys and regions” of a team server: the key of the customer, the regions in which data
stays, and the look whether every connection is encrypted (#193)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends
from pydantic import Field

from nx_engine.contracts.security import SecurityError
from nx_engine.core import db, host
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.security import key_service
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import MARK
from nx_engine.modules.security.key_service.keeper import EVERY, GOES_ON, KeyReport
from nx_engine.modules.security.key_service.settings import NAMES
from nx_engine.modules.security.residency.regions import CARRY_DATA, region_in
from nx_engine.modules.security.service import SecurityService, for_workspace
from nx_engine.modules.security.transport.scan import Scan
from nx_engine.modules.security.vault.settings import Kind

router = APIRouter(prefix="/protection")


def _named(key: str) -> str:
    """A key service has a name with a colon. The key in the file of the server has only a fingerprint."""
    return key if ":" in key else f"{server_key.NAME} ({key})"


ADMINS = {MARK: "manage everywhere"}


class OnlyOnAServerError(SecurityError):
    code = "security.only_on_a_server"
    status = 404
    next_step = "Connect the app to a team server."


class NoKeyServiceError(SecurityError):
    code = "security.no_key_service"
    status = 409
    title = "This server has no key service"
    next_step = "Its admin adds one with the file `key-service.json`, see docs/customer-keys.md."


def _service() -> SecurityService:
    if not host.current().is_server:
        raise OnlyOnAServerError("The app on this computer has its own key and no such settings.")
    return for_workspace()


Service = Annotated[SecurityService, Depends(_service)]
Region = Annotated[str, Field(max_length=60)]


class ServerKeyView(ContractModel):
    state: Literal["works", "no_answer", "locked"]
    kind: str
    name: str
    """Which key it is. Backups of the database need the same one."""
    last_yes_at: UtcDatetime
    asked_at: UtcDatetime
    locks_at: UtcDatetime | None
    locked_at: UtcDatetime | None
    problem: str | None
    next_step: str | None
    not_changed: str | None
    asks_every_seconds: float
    goes_on_seconds: float

    @classmethod
    def of(cls, report: KeyReport) -> Self:
        kind: Kind | None = next((it for it in NAMES if report.name.startswith(f"{it}:")), None)
        return cls(
            state=report.state.value, kind=NAMES[kind] if kind else "", name=_named(report.name),
            last_yes_at=report.last_yes_at, asked_at=report.asked_at, locks_at=report.locks_at,
            locked_at=report.locked_at, problem=report.problem, next_step=report.next_step,
            not_changed=report.not_changed, asks_every_seconds=EVERY, goes_on_seconds=GOES_ON,
        )  # fmt: skip


class ServerKeyLockView(ContractModel):
    name: str
    since: UtcDatetime
    until: UtcDatetime | None
    """None for the one that locks the server now."""


class ServerPartView(ContractModel):
    id: str
    title: str
    address: str
    region: str | None
    is_known: bool


class DataPlaceView(ContractModel):
    rule_id: str
    purpose: str
    host: str
    port: int
    note: str
    region: str | None
    is_known: bool
    managed: bool


class ProtectionView(ContractModel):
    is_encrypted: bool
    key: ServerKeyView | None
    """None: the key of this server lies in its own secret, or it has none."""
    keys: Sequence[ServerKeyLockView]
    regions: Sequence[str]
    parts: Sequence[ServerPartView]
    places: Sequence[DataPlaceView]
    """The allowed addresses that get data."""

    @classmethod
    def of(cls, security: SecurityService) -> Self:
        history = server_key.history(db.current())
        ends = [None, *(it.since for it in history)]
        return cls(
            is_encrypted=security.is_encrypted,
            key=ServerKeyView.of(security.key_keeper.report()) if security.key_keeper else None,
            keys=[
                ServerKeyLockView(name=_named(it.by), since=it.since, until=end)
                for it, end in zip(history, ends, strict=False)
            ],
            regions=security.residency.regions,
            parts=[
                ServerPartView(
                    id=it.id, title=it.title, address=it.address, region=it.region, is_known=it.is_known
                )
                for it in security.residency.parts()
            ],
            places=[
                DataPlaceView(
                    rule_id=it.id, purpose=it.purpose.value, host=it.host, port=it.port, note=it.note,
                    region=it.region, is_known=region_in(it.host) is not None, managed=it.managed,
                )
                for it in security.egress.rules()
                if it.purpose in CARRY_DATA
            ],
        )  # fmt: skip


class DataRegionsIn(ContractModel):
    regions: Annotated[Sequence[Region], Field(max_length=50)]
    """Empty: the data may go to every region."""
    parts: Mapping[str, Region] = {}
    """Where the parts of the server are whose address does not say it."""


class DataPlaceIn(ContractModel):
    region: Region | None


class ScannedLinkView(ContractModel):
    title: str
    address: str
    state: Literal["encrypted", "plain", "not_seen"]
    says: str


class ServerKeyLockedAgainView(ContractModel):
    seconds: float
    name: str


@router.get("", openapi_extra=ADMINS)
def show(security: Service) -> ProtectionView:
    """The key of this server, and where its data may go."""
    return ProtectionView.of(security)


@router.post(
    "/key/ask",
    openapi_extra=ADMINS
    | leaves(
        "security.key_service_no_answer", "security.server_key_locked", "security.server_key_open_again"
    ),
)  # fmt: skip
def ask_key_service(security: Service) -> ServerKeyView:
    """Ask the key service now, without waiting for the next minute."""
    if security.key_keeper is None:
        raise NoKeyServiceError("The key of this server does not lie with a key service.")
    return ServerKeyView.of(security.key_keeper.ask())


@router.post("/key/lock-again", openapi_extra=ADMINS | leaves("security.server_key_locked_again"))
def lock_key_again(security: Service) -> ServerKeyLockedAgainView:
    """Lock the key of the server with the newest version of the customer's key, or with the key that the
    admin of the server has entered since the start. No data is encrypted again, and nothing stops."""
    who.not_in_an_emergency()
    if security.key_keeper is None:
        raise NoKeyServiceError("The key of this server does not lie with a key service.")
    seconds = security.key_keeper.lock_again(key_service.masters(security.egress))
    return ServerKeyLockedAgainView(
        seconds=round(seconds, 3), name=_named(security.key_keeper.report().name)
    )


@router.put("/regions", openapi_extra=ADMINS | leaves("security.regions_changed"))
def choose_regions(security: Service, body: DataRegionsIn) -> ProtectionView:
    """Keep the data in these regions. Refused while a part of the server is somewhere else."""
    who.not_in_an_emergency()
    security.residency.choose(body.regions, body.parts)
    return ProtectionView.of(security)


@router.put("/places/{rule_id}", openapi_extra=ADMINS | leaves("security.address_placed"))
def place_address(security: Service, rule_id: str, body: DataPlaceIn) -> ProtectionView:
    """Say in which region an allowed address is."""
    who.not_in_an_emergency()
    security.egress.place(rule_id, body.region)
    return ProtectionView.of(security)


@router.post("/scan", openapi_extra=ADMINS | leaves("security.connections_scanned"))
def scan_connections(security: Service) -> list[ScannedLinkView]:
    """Look at every connection of this server, and say which ones are not encrypted. It opens a connection to
    each allowed address, and sends nothing of yours."""
    return [
        ScannedLinkView(title=it.title, address=it.address, state=it.state.value, says=it.says)
        for it in Scan(security.egress, security.audit).run()
    ]
