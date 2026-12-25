"""The vaults of the customer: which ones there are, who may use them, and reading a secret from them.

The database has the reference and never the value. In memory a value stays for ten seconds, so that a
hundred requests to a model do not become a hundred requests to the vault. When the vault is down, work
that has already begun goes on for up to an hour with the value that was read last.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Final, cast

import sqlalchemy as sa

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import (
    THE_APP,
    AuditCategory,
    AuditResult,
    EgressPurpose,
    Right,
    Secret,
    SecretNotInVaultError,
    SecurityError,
    VaultReferenceError,
    VaultUnavailableError,
    check_secret,
)
from nx_engine.core import registry
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import reach_of
from nx_engine.modules.security.models import Sessions, VaultRow
from nx_engine.modules.security.secret_store.service import SecretService
from nx_engine.modules.security.vault.clients import CLIENTS, Client, LoginRefusedError
from nx_engine.modules.security.vault.references import (
    Reference,
    is_reference,
    read_reference,
)
from nx_engine.modules.security.vault.settings import (
    KINDS,
    Kind,
    VaultNotValidError,
    VaultSettings,
    check_path,
    checked,
    places,
)

FRESH: Final = 10.0
"""Seconds for which a value is used again without asking the vault (proposed). So a password that changes in
the vault counts here after ten seconds."""
GOES_ON: Final = 3600.0
"""Seconds for which work goes on with the value that was read last, while the vault does not answer
(proposed)."""
PAUSE: Final = 15.0
"""Seconds after a failure in which the app does not ask the vault again (proposed)."""
LONGEST_WAIT: Final = 30.0
"""Seconds to wait while another thread asks the same vault (proposed). Without an end, that thread could wait
for the database while this one holds it."""
_NOTE_ANSWER_EVERY: Final = timedelta(hours=1)
_NOTE: Final = "Vault "
_LOGIN: Final = "/vault_login"
_NOT_FROM_A_VAULT: Final = "The login to a vault cannot come from a vault."


class VaultNotFoundError(NotFoundError):
    code = "security.vault_not_found"

    def __init__(self) -> None:
        super().__init__("This vault does not exist.", next_step="Load the page again.")


class VaultInUseError(ConflictError):
    code = "security.vault_in_use"


@dataclass(frozen=True, slots=True, kw_only=True)
class Vault:
    id: str
    name: str
    kind: Kind
    project_id: str | None
    settings: VaultSettings
    added_at: datetime
    answered_at: datetime
    failing_since: datetime | None
    problem: str | None
    next_step: str | None


@dataclass(slots=True)
class _Known:
    value: Secret
    read_at: float


class _Open:
    """The connection to one vault, and what was read from it."""

    def __init__(self, client: Client) -> None:
        self.client = client
        self.lock = threading.Lock()
        self.known: dict[str, _Known] = {}
        self.paused_until = 0.0
        self.failure: VaultUnavailableError | None = None

    @contextmanager
    def turn(self) -> Iterator[None]:
        if not self.lock.acquire(timeout=LONGEST_WAIT):
            raise VaultUnavailableError("The vault takes too long to answer.")
        try:
            yield
        finally:
            self.lock.release()


class Vaults:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        secrets: SecretService,
        egress: EgressService,
        alerts: Alerts,
        now: Callable[[], datetime] = utc_now,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._alerts = alerts
        self._now = now
        self._clock = clock
        self._open: dict[str, _Open] = {}
        self._lock = threading.Lock()

    # -- which ones there are -------------------------------------------------------------------------- #

    def all(self) -> list[Vault]:
        with self._sessions.read_session() as session:
            return [
                _vault(row) for row in session.scalars(sa.select(VaultRow).order_by(VaultRow.name))
            ]

    def get(self, vault_id: str) -> Vault:
        with self._sessions.read_session() as session:
            if row := session.get(VaultRow, vault_id):
                return _vault(row)
        raise VaultNotFoundError

    def add(
        self,
        *,
        name: str,
        kind: Kind,
        project_id: str | None,
        settings: VaultSettings,
        credential: str | None,
    ) -> Vault:
        """Only when the app can read the secret for the test. So a wrong address or login shows at once."""
        settings, vault_id = checked(kind, settings), new_id()
        if any(it.name == name for it in self.all()):
            raise VaultNotValidError(f"There is a vault with the name “{name}” already.")
        if project_id is not None:
            registry.get(Projects).get(project_id)
        self._try(vault_id, name, kind, settings, _checked_credential(settings, credential))
        now = self._now()
        if credential and settings.way != "computer":
            self._secrets.put(_secret(vault_id), credential, label=f"Login to the vault “{name}”")
        row = VaultRow(
            id=vault_id, name=name, kind=kind, project_id=project_id, settings=json.dumps(asdict(settings)),
            added_at=now, answered_at=now,
        )  # fmt: skip
        with self._sessions.session() as session:
            self._audit.record(
                "security.vault_added", "vault", vault_id, _details(name, kind, settings),
                category=AuditCategory.SECURITY, project_id=project_id, session=session,
            )  # fmt: skip
            session.add(row)
        return self.get(vault_id)

    def change(self, vault_id: str, *, settings: VaultSettings, credential: str | None) -> Vault:
        """Without a new password the one from before stays, but it goes only to where it went before."""
        before = self.get(vault_id)
        settings = checked(before.kind, settings)
        kept: Secret | None = None
        if settings.way != "computer" and not credential:
            if _goes_to(settings) != _goes_to(before.settings):
                raise VaultNotValidError(
                    "The app does not send the saved password to another place, or with another name.",
                    next_step="Enter the password again.",
                )
            kept = self._secrets.get(_secret(vault_id))
        usable = kept or _checked_credential(settings, credential)
        self._try(vault_id, before.name, before.kind, settings, usable)
        if settings.way == "computer":
            self._secrets.delete(_secret(vault_id))
        elif credential:
            label = f"Login to the vault “{before.name}”"
            self._secrets.put(_secret(vault_id), credential, label=label)
        with self._sessions.session() as session:
            self._audit.record(
                "security.vault_changed", "vault", vault_id,
                _details(before.name, before.kind, settings),
                category=AuditCategory.SECURITY, project_id=before.project_id, session=session,
            )  # fmt: skip
            session.execute(
                sa.update(VaultRow)
                .where(VaultRow.id == vault_id)
                .values(settings=json.dumps(asdict(settings)))
            )
        self._forget(vault_id)
        self._answered(self.get(vault_id))
        self._take_back_places()
        return self.get(vault_id)

    def remove(self, vault_id: str) -> None:
        vault = self.get(vault_id)
        if used := self.used_by(vault):
            raise VaultInUseError(
                f"Passwords still come from this vault, for example “{used[0]}”.",
                next_step="Enter these passwords in another way first. Then remove the vault.",
            )
        with self._sessions.session() as session:
            self._audit.record(
                "security.vault_removed", "vault", vault_id,
                _details(vault.name, vault.kind, vault.settings),
                category=AuditCategory.SECURITY, project_id=vault.project_id, session=session,
            )  # fmt: skip
            session.execute(sa.delete(VaultRow).where(VaultRow.id == vault_id))
        self._secrets.delete(_secret(vault_id))
        self._forget(vault_id)
        self._take_back_places()

    def test(self, vault_id: str) -> Vault:
        """Log in again and read the secret for the test now."""
        vault = self.get(vault_id)
        path, _, field = vault.settings.test_path.partition("#")
        opened = self._opened(vault)
        with opened.turn():
            opened.client.forget_login()
            self._ask(vault, opened, Reference(vault.name, path, field or None))
        return self.get(vault_id)

    def used_by(self, vault: Vault) -> list[str]:
        """What the secrets are for that come from this vault."""
        return [
            it.label
            for it in self._secrets.references()
            if it.reference and read_reference(it.reference).vault == vault.name
        ]

    def forget_project(self, project_id: str) -> None:
        """The project is deleted, and so are its connections. Nothing can use its vaults any more."""
        for vault in self.all():
            if vault.project_id == project_id and not self.used_by(vault):
                self.remove(vault.id)

    # -- read a secret --------------------------------------------------------------------------------- #

    def accept(self, name: str, reference: str) -> str:
        """For a form in which somebody wrote a reference in place of a password."""
        if name.endswith(_LOGIN):
            raise VaultNotValidError(_NOT_FROM_A_VAULT)
        found = read_reference(reference)
        vault = self._named(found.vault)
        if vault is None or not _may_use(vault):
            # One answer for both. Nobody learns here which vaults other projects have.
            raise VaultReferenceError(
                f"You have no vault with the name “{found.vault}” here.",
                next_step="Ask an admin of this app which vault this project can use.",
            )
        opened = self._opened(vault)
        with opened.turn():
            self._ask(vault, opened, found)
        return str(found)

    def read(self, reference: str) -> Secret:
        found = read_reference(reference)
        vault = self._named(found.vault)
        if vault is None:
            raise SecretNotInVaultError(f"The vault “{found.vault}” was removed from this app.")
        opened = self._opened(vault)
        if (known := opened.known.get(str(found))) and self._age(known) < FRESH:
            return known.value
        try:
            with opened.turn():  # one asks, and the others get the same answer
                known = opened.known.get(str(found))
                if known and self._age(known) < FRESH:
                    return known.value
                if opened.failure and self._clock() < opened.paused_until:
                    raise VaultUnavailableError(
                        opened.failure.detail, next_step=opened.failure.next_step
                    )
                return self._ask(vault, opened, found)
        except VaultUnavailableError:
            if known and self._age(known) < GOES_ON:
                return known.value
            raise

    def _age(self, known: _Known) -> float:
        return self._clock() - known.read_at

    def _ask(self, vault: Vault, opened: _Open, reference: Reference) -> Secret:
        """Ask the vault now. Whoever calls this has the lock of the vault."""
        key = str(reference)
        for name in [name for name, known in opened.known.items() if self._age(known) >= GOES_ON]:
            del opened.known[name]
        try:
            check_path(vault.kind, vault.settings, reference.path)
            value = _checked_value(
                opened.client.read(reference.path, reference.field), reference.path
            )
        except VaultUnavailableError as error:
            opened.failure, opened.paused_until = error, self._clock() + PAUSE
            self._failed(vault, error)
            raise
        except SecurityError as error:
            opened.known.pop(key, None)  # the vault says no, so the app does not go on with it
            if isinstance(error, LoginRefusedError):
                self._failed(vault, error)
            raise
        opened.failure = None
        opened.known[key] = _Known(value, self._clock())
        self._answered(vault)
        return value

    def forget_all(self) -> None:
        """Every value and every login that is in memory."""
        with self._lock:
            self._open.clear()

    # -- parts ----------------------------------------------------------------------------------------- #

    def _named(self, name: str) -> Vault | None:
        with self._sessions.read_session() as session:
            row = session.scalar(sa.select(VaultRow).where(VaultRow.name == name))
            return _vault(row) if row else None

    def _opened(self, vault: Vault) -> _Open:
        with self._lock:
            if vault.id not in self._open:
                self._open[vault.id] = _Open(
                    CLIENTS[vault.kind](
                        vault.name, vault.settings, lambda: self._secrets.get(_secret(vault.id)),
                        self._egress, self._clock,
                    )
                )  # fmt: skip
            return self._open[vault.id]

    def _forget(self, vault_id: str) -> None:
        """Another thread may still read with it, so its connection ends by itself."""
        with self._lock:
            self._open.pop(vault_id, None)

    def _try(
        self,
        vault_id: str,
        name: str,
        kind: Kind,
        settings: VaultSettings,
        credential: Secret | None,
    ) -> None:
        """Read the secret for the test with settings that are not saved yet."""
        self._allow(kind, settings, name)
        path, _, field = settings.test_path.partition("#")
        client = CLIENTS[kind](
            name, settings, lambda: cast(Secret, credential), self._egress, self._clock
        )
        try:
            _checked_value(client.read(path, field or None), path)
        except Exception as error:
            self._audit.record(
                "security.vault_test_failed", "vault", vault_id,
                {**_details(name, kind, settings), "reason_code": getattr(error, "code", "")},
                category=AuditCategory.SECURITY, result=AuditResult.FAILED,
            )  # fmt: skip
            self._take_back_places()
            raise
        finally:
            client.close()

    def _failed(self, vault: Vault, error: SecurityError) -> None:
        with self._sessions.session() as session:
            row = session.get(VaultRow, vault.id)
            if row is None:
                return
            row.problem, row.next_step = error.detail, error.next_step
            if row.failing_since is not None:
                return
            row.failing_since = self._now()
            self._audit.record(
                "security.vault_failed", "vault", vault.id, {"reason_code": error.code},
                category=AuditCategory.SYSTEM, result=AuditResult.FAILED,
                project_id=vault.project_id, actor=THE_APP, session=session,
            )  # fmt: skip
            self._alerts.add(
                session, "security.vault_failed", vault.id,
                f"The app cannot read passwords from the vault “{vault.name}”. {error.detail} Work that "
                "has read its password already goes on for up to one hour, if the vault does not answer. "
                "Other work that needs it stops.",
            )  # fmt: skip
        self._alerts.wake()

    def _answered(self, vault: Vault) -> None:
        now = self._now()
        if vault.failing_since is None and now - vault.answered_at < _NOTE_ANSWER_EVERY:
            return
        with self._sessions.session() as session:
            session.execute(
                sa.update(VaultRow)
                .where(VaultRow.id == vault.id)
                .values(answered_at=now, failing_since=None, problem=None, next_step=None)
            )
            if vault.failing_since:
                self._audit.record(
                    "security.vault_works_again", "vault", vault.id,
                    {"since": vault.failing_since.isoformat(timespec="seconds")},
                    category=AuditCategory.SYSTEM, project_id=vault.project_id, actor=THE_APP,
                    session=session,
                )  # fmt: skip

    def _allow(self, kind: Kind, settings: VaultSettings, name: str) -> None:
        rules = [it for it in self._egress.rules() if it.purpose is EgressPurpose.VAULT]
        for target, internal in places(kind, settings):
            if not any(
                (it.host, it.port) == (target.host, target.port) and (it.internal or not internal)
                for it in rules
            ):
                self._egress.allow(
                    target.host,
                    target.port,
                    EgressPurpose.VAULT,
                    internal=internal,
                    note=f"{_NOTE}“{name}”",
                )

    def _take_back_places(self) -> None:
        """Addresses that no vault needs any more. Those that somebody allowed by hand stay."""
        needed = {
            (target.host, target.port)
            for vault in self.all()
            for target, _ in places(vault.kind, vault.settings)
        }
        for rule in self._egress.rules():
            if (
                rule.purpose is EgressPurpose.VAULT
                and not rule.managed
                and rule.note.startswith(_NOTE)
                and (rule.host, rule.port) not in needed
            ):
                self._egress.take_back(rule.id)


def _may_use(vault: Vault) -> bool:
    """Somebody could otherwise write a reference to the password of another team, and send it to a
    computer of their own."""
    caller = who.caller()
    if caller is None or vault.project_id is None:
        return True
    return any(
        reach_of(caller.grants, right).covers(vault.project_id)
        for right in (Right.BUILD, Right.MANAGE)
    )


def _checked_credential(settings: VaultSettings, credential: str | None) -> Secret | None:
    if settings.way == "computer":
        return None
    if not credential:
        raise VaultNotValidError("The password for the login is missing.")
    if is_reference(credential):
        raise VaultNotValidError(_NOT_FROM_A_VAULT)
    return check_secret("security/vault/login", credential)


def _checked_value(value: str, path: str) -> Secret:
    try:
        return check_secret("security/vault/value", value)
    except SecurityError as error:
        raise SecretNotInVaultError(
            f"The app cannot use the secret “{path}”. {error.detail}"
        ) from None


def _goes_to(settings: VaultSettings) -> tuple[str, ...]:
    it = settings
    return (it.way, it.address, it.namespace, it.login_path, it.client_id, it.tenant, it.region)


def _secret(vault_id: str) -> str:
    return f"security/{vault_id}{_LOGIN}"


def _details(name: str, kind: Kind, settings: VaultSettings) -> dict[str, Any]:
    return {
        "name": name,
        "kind": kind,
        "address": settings.address,
        "login": settings.way,
        "begins_with": settings.begins_with,
    }


def _vault(row: VaultRow) -> Vault:
    kind = next(it for it in KINDS if it == row.kind)
    return Vault(
        id=row.id,
        name=row.name,
        kind=kind,
        project_id=row.project_id,
        settings=VaultSettings(**json.loads(row.settings)),
        added_at=row.added_at,
        answered_at=row.answered_at,
        failing_since=row.failing_since,
        problem=row.problem,
        next_step=row.next_step,
    )
