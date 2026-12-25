"""The services that the user set up: address, key, and which catalogue models they offer."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue, ModelEntry, ModelKind
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.pricing import PathKind, PurchasePath
from nx_engine.contracts.security import (
    Audit,
    AuditCategory,
    Egress,
    EgressPurpose,
    EgressRefusedError,
    EgressRule,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Secrets,
    SecretStoreLockedError,
)
from nx_engine.core.errors import InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.llm.kinds import KINDS, ConnectionKind
from nx_engine.modules.llm.models import ConnectionRow, OfferedModelRow
from nx_engine.modules.llm.sender import Address, Sender
from nx_engine.modules.llm.troubles import explain
from nx_engine.modules.llm.wire import HttpCall, Trouble

type OpenSession = Callable[[], AbstractContextManager[Session]]

DEFAULT_PARALLEL = 8
"""Calls at the same time to one service (proposed). The user can change it."""

MOST_PARALLEL = 64
MOST_GPUS = 64
SCREEN_PATH = "/catalogue/connections"
_NOTE = "Model connection"

_SERVICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\-]{0,199}")


class ConnectionNotFoundError(NotFoundError):
    code = "llm.connection_not_found"

    def __init__(self) -> None:
        super().__init__(
            "This connection does not exist.", next_step="Go back to the list of connections."
        )


class ConnectionNotValidError(InvalidError):
    code = "llm.connection_not_valid"


@dataclass(frozen=True, slots=True, kw_only=True)
class OfferedModel:
    model_id: str
    """In the catalogue."""

    service_name: str
    """What the service calls exactly this model."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Connection:
    id: str
    name: str
    kind: ConnectionKind
    base_url: str
    path: str
    gpu: str | None
    """The GPU behind it, when it is paid by the hour."""

    gpu_count: int
    max_parallel: int
    models: tuple[OfferedModel, ...]
    created_at: datetime
    updated_at: datetime

    @property
    def secret_name(self) -> str:
        return f"llm/{self.id}/api_key"


@dataclass(frozen=True, slots=True, kw_only=True)
class ConnectionDraft:
    """What the user entered. None means the usual value of this kind of service."""

    name: str
    kind: ConnectionKind
    base_url: str | None = None
    path: str | None = None
    gpu: str | None = None
    """The name in the price book, for a server that is paid by the hour."""

    gpu_count: int = 1
    max_parallel: int = DEFAULT_PARALLEL
    models: tuple[OfferedModel, ...] | None = None
    key: str | None = None
    """None keeps the key that is there."""

    session_only: bool = False
    """The user agreed to enter the key again after a restart, because there is no safe store."""

    allow_address: bool | None = None
    """Yes: the app may send questions to this address. No: it may not. None changes nothing."""

    internal: bool = False
    """The user knows that this address is inside the network or on this computer."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ConnectionCheck:
    works: bool
    detail: str
    next_step: str = ""
    missing: tuple[OfferedModel, ...] = ()
    """Models that the service does not list under the name that was entered."""


class Connections:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        catalogue: Catalogue,
        audit: Audit,
        secrets: Secrets,
        egress: Egress,
        sender: Sender,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._catalogue = catalogue
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._sender = sender
        self._now = now

    # --- reading ---------------------------------------------------------------

    def list(self) -> Sequence[Connection]:
        """All connections, the oldest first."""
        with self._read() as session:
            rows = session.scalars(select(ConnectionRow).order_by(ConnectionRow.id)).all()
            return [_connection(row) for row in rows]

    def get(self, connection_id: str) -> Connection:
        with self._read() as session:
            return _connection(_row(session, connection_id))

    def offering(self, model_id: str) -> tuple[Connection, str] | None:
        """The connection for this model, and the service's name for it. The oldest one wins."""
        with self._read() as session:
            found = session.execute(
                select(ConnectionRow, OfferedModelRow.service_name)
                .join(OfferedModelRow)
                .where(OfferedModelRow.model_id == model_id)
                .order_by(ConnectionRow.id)
                .limit(1)
            ).first()
            return (_connection(found[0]), found[1]) if found else None

    def has_key(self, connection: Connection) -> bool:
        try:
            self._secrets.get(connection.secret_name)
        except (SecretNotFoundError, SecretNeedsEntryError):
            return False
        except SecretStoreLockedError:
            return True  # it is there, behind the lock
        return True

    def address(self, connection: Connection) -> Address:
        """Where to call, with the key. Raises the errors of `security.secrets`."""
        info = KINDS[connection.kind]
        try:
            key = self._secrets.get(connection.secret_name).reveal()
        except SecretNotFoundError:
            if connection.kind is not ConnectionKind.COMPATIBLE:
                raise
            key = ""  # a server of the user's own may work without a key
        return Address(
            id=connection.id,
            base_url=connection.base_url,
            key=key,
            service=info.service,
            max_parallel=connection.max_parallel,
            purpose=EgressPurpose.MODEL_CALL,
        )

    def permission(self, connection: Connection) -> EgressRule | None:
        """The rule that lets the app send questions to this address, if there is one."""
        host, port = _host(connection)
        for rule in self._egress.rules():
            covers = rule.host == host or (rule.host[:2] == "*." and host.endswith(rule.host[1:]))
            if covers and rule.port == port and rule.purpose is EgressPurpose.MODEL_CALL:
                return rule
        return None

    # --- changing --------------------------------------------------------------

    def add(self, draft: ConnectionDraft) -> Connection:
        now = self._now()
        connection = self._checked(draft, new_id(), now, now)
        if draft.key is None and draft.kind is not ConnectionKind.COMPATIBLE:
            raise ConnectionNotValidError(
                f"{KINDS[draft.kind].title} needs a key.",
                next_step="Create a key at the service, then enter it here.",
            )
        self._allow(connection, draft)
        self._save_key(connection, draft)
        try:
            with self._session() as session:
                row = ConnectionRow(id=connection.id, created_at=now)
                _fill(row, connection)
                session.add(row)
                self._record("llm.connection_added", connection, session)
        except BaseException:
            self._secrets.delete(connection.secret_name)
            raise
        return connection

    def change(self, connection_id: str, draft: ConnectionDraft) -> Connection:
        old = self.get(connection_id)
        if draft.kind is not old.kind:
            raise ConnectionNotValidError(
                "The kind of service cannot be changed.", next_step="Add a new connection instead."
            )
        connection = self._checked(draft, old.id, old.created_at, self._now())
        if draft.key is None and _host(connection) != _host(old) and self.has_key(old):
            raise ConnectionNotValidError(
                "The new address is at another place, so the app does not send it the old key.",
                next_step="Enter the key for the new address.",
            )
        self._allow(connection, draft)
        self._save_key(connection, draft)
        with self._session() as session:
            _fill(_row(session, connection_id), connection)
            self._record("llm.connection_changed", connection, session)
        if draft.allow_address is False or _host(old) != _host(connection):
            self._take_back(old)
        return connection

    def remove(self, connection_id: str) -> None:
        """Remove it, its key and its allowed address. The records of its calls stay."""
        with self._session() as session:
            row = _row(session, connection_id)
            connection = _connection(row)
            session.delete(row)
            self._record("llm.connection_removed", connection, session)
        self._secrets.delete(connection.secret_name)
        if not any(_host(other) == _host(connection) for other in self.list()):
            self._take_back(connection)

    def check(self, connection_id: str) -> ConnectionCheck:
        """Ask the service for its list of models. That costs nothing and sends no text."""
        connection = self.get(connection_id)
        service = KINDS[connection.kind].service
        try:
            body = self._sender.fetch(
                self.address(connection),
                HttpCall(path=service.models_path, body={}),
                method="GET",
                silent_seconds=20,
            )
            offered = set(service.read_models(body))
        except Trouble as trouble:
            known = explain(trouble, connection.name)
            return ConnectionCheck(works=False, detail=known.detail, next_step=known.next_step)
        except (EgressRefusedError, SecretNotFoundError, SecretNeedsEntryError) as error:
            return ConnectionCheck(works=False, detail=error.detail, next_step=error.next_step)
        missing = tuple(model for model in connection.models if model.service_name not in offered)
        if missing:
            return ConnectionCheck(
                works=True,
                detail=f"The service answers, but {len(missing)} of the models are not in the list of "
                "the service.",
                next_step="Check their names, or whether your account may use them.",
                missing=missing,
            )
        return ConnectionCheck(works=True, detail="The service answers, and it has every model.")

    # --- rules -----------------------------------------------------------------

    def _checked(
        self, draft: ConnectionDraft, id: str, created_at: datetime, updated_at: datetime
    ) -> Connection:
        info = KINDS[draft.kind]
        name = draft.name.strip()
        if not 1 <= len(name) <= 80:
            raise ConnectionNotValidError(
                "The connection needs a name of up to 80 characters.", next_step="Enter a name."
            )
        if not 1 <= draft.max_parallel <= MOST_PARALLEL:
            raise ConnectionNotValidError(
                f"The number of calls at the same time has to be between 1 and {MOST_PARALLEL}.",
                next_step="Enter a smaller number.",
            )
        base_url = _checked_url(draft.base_url or info.base_url or "")
        path = PurchasePath.parse(draft.path or info.path or _path_from(base_url))
        gpu = _checked_gpu(draft, path)
        return Connection(
            id=id,
            name=name,
            kind=draft.kind,
            base_url=base_url,
            path=str(path),
            gpu=gpu,
            gpu_count=draft.gpu_count if gpu else 1,
            max_parallel=draft.max_parallel,
            models=self._checked_models(draft),
            created_at=created_at,
            updated_at=updated_at,
        )

    def _checked_models(self, draft: ConnectionDraft) -> tuple[OfferedModel, ...]:
        every = {model.id: model for model in self._catalogue.list_models()}
        models = draft.models
        if models is None:
            own = (m for m in every.values() if m.provider == draft.kind.value)
            models = tuple(OfferedModel(model_id=m.id, service_name=m.id) for m in own)
        if not models:
            raise ConnectionNotValidError(
                "The connection does not say which models it offers.",
                next_step="Choose at least one model of the catalogue.",
            )
        if len({model.model_id for model in models}) < len(models):
            raise ConnectionNotValidError(
                "One model is there twice.", next_step="Remove one of the two."
            )
        for offered in models:
            _check_model(offered, every, draft.kind)
        return tuple(sorted(models, key=lambda model: model.model_id))

    def _save_key(self, connection: Connection, draft: ConnectionDraft) -> None:
        if draft.key is not None:
            self._secrets.put(
                connection.secret_name,
                draft.key.strip(),
                label=f"Key of “{connection.name}”",
                screen_path=SCREEN_PATH,
                session_only=draft.session_only,
            )

    def _allow(self, connection: Connection, draft: ConnectionDraft) -> None:
        if draft.allow_address:
            host, port = _host(connection)
            self._egress.allow(
                host,
                port,
                EgressPurpose.MODEL_CALL,
                internal=draft.internal,
                note=f"{_NOTE} “{connection.name}”",
            )

    def _take_back(self, old: Connection) -> None:
        """Close the address that a connection had opened."""
        place = _host(old)
        for rule in self._egress.rules():
            same = (rule.host, rule.port) == place and rule.purpose is EgressPurpose.MODEL_CALL
            if same and not rule.managed and rule.note.startswith(_NOTE):
                self._egress.take_back(rule.id)

    def _record(self, action: str, connection: Connection, session: Session) -> None:
        details = {
            "name": connection.name,
            "kind": connection.kind.value,
            "host": _host(connection)[0],
            "model_count": len(connection.models),
        }
        self._audit.record(
            action,
            "llm_connection",
            connection.id,
            details,
            category=AuditCategory.POLICY_CHANGE,
            session=session,
        )


def _check_model(
    offered: OfferedModel, every: Mapping[str, ModelEntry], kind: ConnectionKind
) -> None:
    """The licence gate decides by the catalogue model, so the connection must not call one
    model by the name of another."""
    model = every.get(offered.model_id)
    if model is None:
        raise ConnectionNotValidError(
            f"The catalogue has no model “{offered.model_id[:80]}”.",
            next_step="Choose the model of the catalogue that the service really runs.",
        )
    if not _SERVICE_NAME.fullmatch(offered.service_name) or ".." in offered.service_name:
        raise ConnectionNotValidError(
            f"The service's name for {model.name} is empty or has characters that do not fit.",
            next_step="Copy the name from the documentation of the service.",
        )
    if kind is not ConnectionKind.COMPATIBLE and (
        model.kind is not ModelKind.HOSTED or model.provider != kind.value
    ):
        raise ConnectionNotValidError(
            f"{KINDS[kind].title} does not offer {model.name}.",
            next_step="Choose “Another service” as the kind of connection for this model.",
        )
    wanted = offered.service_name.casefold()
    for other in every.values():
        names = (other.id, other.repository, *other.aliases)
        same = any(wanted == name.casefold() for name in names if name)
        if same and other.id != model.id:
            raise ConnectionNotValidError(
                f"“{offered.service_name}” is the name of {other.name}, not of {model.name}.",
                next_step=f"Choose {other.name} from the catalogue. Its own licence terms apply.",
            )


def _checked_url(text: str) -> str:
    text = text.strip().rstrip("/")
    try:
        parts = urlsplit(text)
        port_is_fine = parts.port is None or parts.port > 0
    except ValueError:
        parts, port_is_fine = urlsplit(""), False
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or not port_is_fine
        or parts.username is not None
        or parts.query
        or parts.fragment
    ):
        raise ConnectionNotValidError(
            "This is not a complete address of a service.",
            next_step="Enter it as in the documentation, for example https://models.example.com/v1",
        )
    return text


def _host(connection: Connection) -> tuple[str, int]:
    parts = urlsplit(connection.base_url)
    return (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)


def is_here(url: str) -> bool:
    """Whether the address leads to a program on this computer."""
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _checked_gpu(draft: ConnectionDraft, path: PurchasePath) -> str | None:
    """A GPU has a price for an hour, so somebody has to say which one it is."""
    gpu = (draft.gpu or "").strip()
    if path.kind is not PathKind.OWN_GPU:
        if gpu:
            raise ConnectionNotValidError(
                f"The way of buying “{path}” has a price for each token, and no GPU.",
                next_step="Leave the GPU empty, or enter a way of buying that starts with own_gpu:",
            )
        return None
    if str(path) == THIS_COMPUTER:
        return None  # the app knows it
    if not 1 <= len(gpu) <= 100:
        raise ConnectionNotValidError(
            "This server is paid by the hour, and the name of its GPU is missing."
            if not gpu
            else "The name of the GPU is longer than 100 characters.",
            next_step="Enter its name as in the price book, for example nvidia-h100.",
        )
    if not 1 <= draft.gpu_count <= MOST_GPUS:
        raise ConnectionNotValidError(
            f"The number of GPUs has to be between 1 and {MOST_GPUS}.",
            next_step="Enter how many GPUs the server has.",
        )
    return gpu


def _path_from(base_url: str) -> str:
    """A way of buying for a service that is not known: "direct:" and its host name. That has no
    price, also for an address on this computer: what answers there can pass the question on to a
    service that costs money. Somebody has to say that it does not."""
    host = re.sub(r"[^a-z0-9.\-]", "-", (urlsplit(base_url).hostname or "").lower()).strip(".-")
    return f"direct:{host or 'unknown'}"


def _row(session: Session, connection_id: str) -> ConnectionRow:
    row = session.get(ConnectionRow, connection_id)
    if row is None:
        raise ConnectionNotFoundError
    return row


def _fill(row: ConnectionRow, connection: Connection) -> None:
    row.name = connection.name
    row.kind = connection.kind.value
    row.base_url = connection.base_url
    row.path = connection.path
    row.gpu = connection.gpu
    row.gpu_count = connection.gpu_count
    row.max_parallel = connection.max_parallel
    row.updated_at = connection.updated_at
    there = {model.model_id: model for model in row.models}
    row.models = []
    for offered in connection.models:
        model = there.get(offered.model_id) or OfferedModelRow(model_id=offered.model_id)
        model.service_name = offered.service_name
        row.models.append(model)


def _connection(row: ConnectionRow) -> Connection:
    return Connection(
        id=row.id,
        name=row.name,
        kind=ConnectionKind(row.kind),
        base_url=row.base_url,
        path=row.path,
        gpu=row.gpu,
        gpu_count=row.gpu_count,
        max_parallel=row.max_parallel,
        models=tuple(
            OfferedModel(model_id=m.model_id, service_name=m.service_name) for m in row.models
        ),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
