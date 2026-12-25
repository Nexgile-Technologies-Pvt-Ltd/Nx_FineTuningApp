"""How the app gets to a source: its secrets, the addresses that a user allowed, the sign-in."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from nx_engine.contracts.security import EgressPurpose
from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connect import (
    Address,
    addresses,
    find_kind,
    is_allowed,
    open_connector,
    secret_name,
)
from nx_engine.modules.sources.connectors.base import Access, Connector, HasPlaces, Place
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.signin import SignIns

_NOTE = "Source"


class SecretNameError(SourcesError):
    code = "sources.input_not_valid"
    status = 422


class NoPlacesError(SourcesError):
    code = "sources.no_places"
    status = 409


class Connections:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports
        self.sign_ins = SignIns(ports.security)

    def open(
        self,
        source: SourceRow,
        *,
        should_stop: Callable[[], bool] | None = None,
        found: Callable[[int], None] | None = None,
    ) -> Connector:
        access = Access(
            source.id,
            self._ports.security,
            should_stop=should_stop or (lambda: False),
            found=found or (lambda _: None),
        )
        return open_connector(source.kind, source.settings, access)

    def list_places(self, source: SourceRow, inside: str | None, search: str) -> Sequence[Place]:
        connector = self.open(source)
        try:
            if not isinstance(connector, HasPlaces):
                raise NoPlacesError(
                    "This kind of source has no list of places.", "Enter the place yourself."
                )
            return connector.list_places(inside, search)
        finally:
            connector.close()

    # Addresses

    def addresses(self, source: SourceRow) -> list[tuple[Address, bool]]:
        """What the source connects to, and whether the user allowed it."""
        security = self._ports.security
        return [
            (address, is_allowed(address, security))
            for address in addresses(source.kind, source.settings)
        ]

    def allow(self, source: SourceRow) -> list[str]:
        """The user said yes to the addresses of this source. Returns the new ones."""
        new = [address for address, allowed in self.addresses(source) if not allowed]
        for address in new:
            self._ports.security.egress.allow(
                address.host,
                address.port,
                EgressPurpose.SOURCE_SYNC,
                internal=address.internal,
                note=f"{_NOTE} “{source.name}”",
            )
        return [address.host for address in new]

    def take_back(self, old: Sequence[Address], others: Sequence[SourceRow]) -> None:
        """Closes the addresses that no other source needs."""
        needed = {address for row in others for address in addresses(row.kind, row.settings)}
        egress = self._ports.security.egress
        for rule in egress.rules():
            ours = rule.purpose is EgressPurpose.SOURCE_SYNC and rule.note.startswith(_NOTE)
            if not ours or rule.managed:
                continue
            place = (rule.host, rule.port)
            if place in {(address.host, address.port) for address in old} and place not in {
                (address.host, address.port) for address in needed
            }:
                egress.take_back(rule.id)

    # Secrets

    def put_secrets(
        self, source: SourceRow, secrets: Mapping[str, str], *, session_only: bool
    ) -> None:
        allowed = find_kind(source.kind).secrets
        for field, value in secrets.items():
            if field not in allowed:
                raise SecretNameError(
                    f"A source of this kind has no secret named “{field}”.", "Leave it out."
                )
            self._ports.security.secrets.put(
                secret_name(source.id, field),
                value,
                label=f"{field.replace('_', ' ').capitalize()} of “{source.name}”",
                screen_path=f"/sources/connections/{source.id}",
                session_only=session_only,
            )

    def delete_secrets(self, source: SourceRow) -> None:
        kind = find_kind(source.kind)
        for field in (*kind.secrets, *kind.hidden_secrets):
            self._ports.security.secrets.delete(secret_name(source.id, field))

    def close(self) -> None:
        self.sign_ins.close()
