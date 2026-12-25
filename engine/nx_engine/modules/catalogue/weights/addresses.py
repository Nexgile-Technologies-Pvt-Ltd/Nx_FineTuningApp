"""The places that the app may load models from: Hugging Face, and private servers like it."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select

from nx_engine.contracts.catalogue import CatalogueError
from nx_engine.contracts.desktop import Desktop, SetByOrganisationError
from nx_engine.contracts.security import (
    LOCAL_USER,
    Audit,
    AuditCategory,
    Egress,
    EgressPurpose,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Secrets,
)
from nx_engine.core import registry
from nx_engine.core.ids import new_id
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.catalogue.models import AddressRow
from nx_engine.modules.catalogue.store import OpenSession
from nx_engine.modules.catalogue.weights.source import HUGGING_FACE, Hub

HUGGING_FACE_ID = "hugging_face"
ORGANISATION_ID = "organisation"
SCREEN_PATH = "/catalogue/import"
_NOTE = "Model address"


class AddressNotValidError(CatalogueError):
    code = "catalogue.address_not_valid"
    status = 422
    next_step = "Correct the address, then save it again."


class AddressNotFoundError(CatalogueError):
    code = "catalogue.address_not_found"
    status = 404
    next_step = "Choose an address from the list, or add it again."


@dataclass(frozen=True, slots=True, kw_only=True)
class Address:
    id: str
    name: str
    url: str
    created_at: datetime | None = None

    @property
    def hosts(self) -> tuple[tuple[str, int], ...]:
        """What the user has to allow. Hugging Face sends large files from other hosts, see
        https://huggingface.co/docs/hub/models-downloading#downloading-behind-a-proxy-or-firewall
        """
        parts = urlsplit(self.url)
        own = (parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80))
        return (own, ("*.hf.co", 443)) if self.id == HUGGING_FACE_ID else (own,)

    @property
    def secret_name(self) -> str:
        return f"catalogue/{self.id}/token"


THE_HUB = Address(id=HUGGING_FACE_ID, name="Hugging Face", url=HUGGING_FACE)


def store_of_the_organisation() -> str | None:
    """The only address that an administrator lets models come from (DSK-17). None when nobody has set
    one, and empty when no address may be used."""
    try:
        return registry.get(Desktop).managed.model_store
    except ModuleNotAvailableError:  # an engine without the part that reads it, such as a tool
        return None


class Addresses:
    """When the organisation has set the address of the models, there is no other one. Those that the
    user has added are not deleted, so they are back when the organisation takes its own away."""

    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        audit: Audit,
        secrets: Secrets,
        egress: Egress,
        clock: Callable[[], datetime],
        store: Callable[[], str | None] = store_of_the_organisation,
    ) -> None:
        self._store = store
        self._session = session
        self._read = read_session
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._clock = clock

    # --- reading -----------------------------------------------------------

    @property
    def is_set_by_organisation(self) -> bool:
        return self._store() is not None

    def usual(self) -> Address | None:
        """Where the models of the catalogue come from. None when no address may be used."""
        store = self._store()
        if store is None:
            return THE_HUB
        return Address(id=ORGANISATION_ID, name="Your organisation", url=store) if store else None

    def list(self) -> Sequence[Address]:
        if self.is_set_by_organisation:
            its = self.usual()
            return [its] if its else []
        with self._read() as session:
            rows = session.scalars(select(AddressRow).order_by(AddressRow.id)).all()
            return [THE_HUB, *(_address(row) for row in rows)]

    def get(self, address_id: str | None) -> Address:
        its = self.usual()
        if self.is_set_by_organisation and (its is None or address_id not in (None, its.id)):
            raise SetByOrganisationError(
                "Your organisation lets no address give models to this app. They can only come from files."
                if its is None
                else f"Your organisation lets models come only from {its.hosts[0][0]}."
            )
        if its and address_id in (None, its.id):
            return its
        with self._read() as session:
            row = session.get(AddressRow, address_id)
            if row is None:
                raise AddressNotFoundError("This address is not on the list any more.")
            return _address(row)

    def hub(self, address: Address) -> Hub:
        return Hub(
            url=address.url,
            client=lambda: self._egress.client(EgressPurpose.MODEL_DOWNLOAD),
            token=lambda: self._token(address),
        )

    def _token(self, address: Address) -> str | None:
        try:
            return self._secrets.get(address.secret_name).reveal()
        except (SecretNotFoundError, SecretNeedsEntryError):
            return None

    def has_token(self, address: Address) -> bool:
        return self._token(address) is not None

    def is_allowed(self, address: Address) -> bool:
        """Whether the user has allowed every host of this address."""
        rules = [r for r in self._egress.rules() if r.purpose is EgressPurpose.MODEL_DOWNLOAD]
        return all(
            any(
                rule.port == port
                and (rule.host == host or (rule.host[:2] == "*." and host.endswith(rule.host[1:])))
                for rule in rules
            )
            for host, port in address.hosts
        )

    # --- changing ----------------------------------------------------------

    def allow(self, address: Address, *, internal: bool = False) -> None:
        """The user agreed that the app loads models from here."""
        if not self.is_allowed(address) or internal:
            for host, port in address.hosts:
                self._egress.allow(
                    host,
                    port,
                    EgressPurpose.MODEL_DOWNLOAD,
                    internal=internal,
                    note=f"{_NOTE} “{address.name}”",
                )

    def add(self, name: str, url: str) -> Address:
        self._refuse_change()
        name, url = name.strip(), checked_url(url)
        if not 1 <= len(name) <= 80:
            raise AddressNotValidError("The address needs a name of up to 80 characters.")
        if any(url.casefold() == other.url.casefold() for other in self.list()):
            raise AddressNotValidError(
                "This address is already on the list.", next_step="Choose it from the list."
            )
        address = Address(id=new_id(), name=name, url=url, created_at=self._clock())
        with self._session() as session:
            self._record("catalogue.address_added", address, session)
            session.add(
                AddressRow(id=address.id, name=name, url=url, created_at=address.created_at)
            )
        return address

    def remove(self, address_id: str) -> None:
        """Remove it, its token and its permission. Models that came from there stay."""
        self._refuse_change()
        if address_id == HUGGING_FACE_ID:
            raise AddressNotValidError(
                "Hugging Face always stays on the list.",
                next_step="To forbid it, take back its permission under Security.",
            )
        address = self.get(address_id)
        with self._session() as session:
            self._record("catalogue.address_removed", address, session)
            session.delete(session.get_one(AddressRow, address_id))
        self._secrets.delete(address.secret_name)
        for rule in self._egress.rules():
            if (
                (rule.host, rule.port) in address.hosts
                and rule.purpose is EgressPurpose.MODEL_DOWNLOAD
                and rule.note.startswith(_NOTE)
                and not rule.managed
            ):
                self._egress.take_back(rule.id)

    def set_token(self, address_id: str, token: str | None, *, session_only: bool = False) -> None:
        """Keep a token in the secret store, or forget it. `security` notes both."""
        address = self.get(address_id)
        if token is None or not token.strip():
            self._secrets.delete(address.secret_name)
            return
        self._secrets.put(
            address.secret_name,
            token.strip(),
            label=f"Token of “{address.name}” for models",
            screen_path=SCREEN_PATH,
            session_only=session_only,
        )

    def _refuse_change(self) -> None:
        if self.is_set_by_organisation:
            raise SetByOrganisationError("Your organisation has set where models come from.")

    def _record(self, action: str, address: Address, session: object) -> None:
        self._audit.record(
            action,
            "model_address",
            address.id,
            {"name": address.name, "host": address.hosts[0][0]},
            category=AuditCategory.POLICY_CHANGE,
            actor=LOCAL_USER,
            session=session,
        )


def _address(row: AddressRow) -> Address:
    return Address(id=row.id, name=row.name, url=row.url, created_at=row.created_at)


def checked_url(text: str) -> str:
    text = text.strip().rstrip("/")
    try:
        parts = urlsplit(text)
        port_is_fine = parts.port is None or parts.port > 0
    except ValueError:
        port_is_fine, parts = False, urlsplit("")
    if not port_is_fine or parts.scheme not in ("https", "http") or not parts.hostname:
        raise AddressNotValidError(
            "This is not a web address.",
            next_step="Enter it with https://, for example https://models.example.com/hf.",
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise AddressNotValidError(
            "The address holds a name, a password or a query.",
            next_step="Enter only the address. A token has a field of its own.",
        )
    return text
