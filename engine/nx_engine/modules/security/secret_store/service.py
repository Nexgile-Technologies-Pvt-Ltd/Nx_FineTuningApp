"""`security.secrets`: names, workspaces, and values that come back whole or not at all.

The store of the operating system holds the values. The workspace holds only a list:
the name, the label and a random number for each value. With the list the app can say
what has to be entered again on a new computer. With the number it notices when the
store gives an older value back.

A secret can also stay in a vault of the customer. Then the list has a reference instead,
the store has nothing, and each `get` asks the vault (`vault/service.py`).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import secrets as random
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol

from nx_engine.contracts.security import (
    Audit,
    AuditCategory,
    AuditResult,
    Details,
    Secret,
    SecretInfo,
    SecretNeedsEntryError,
    SecretNotFoundError,
    SecretState,
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
    SecurityError,
    VaultReferenceError,
    check_secret,
)
from nx_engine.modules.security.secret_store.base import OsStore
from nx_engine.modules.security.secret_store.masking import Masker
from nx_engine.modules.security.vault.references import is_reference

_FORMAT = "nx1"


@dataclass(frozen=True, slots=True, kw_only=True)
class ListedSecret:
    """One row of the list in the workspace. It never holds the value."""

    name: str
    label: str
    screen_path: str | None
    version: str | None
    """Changes with each new value. None when the value was for one session only."""
    parts: int
    updated_at: datetime
    reference: str | None = None
    """Where it lies in a vault. Then the store has no value."""


class SecretList(Protocol):
    def all(self) -> Sequence[ListedSecret]: ...

    def find(self, name: str) -> ListedSecret | None: ...

    def save(self, secret: ListedSecret) -> None: ...

    def remove(self, name: str) -> None: ...


class Vaults(Protocol):
    def accept(self, name: str, reference: str) -> str:
        """Read it once for the secret with this name, and return the reference in the one way in which the app writes it. Raises when
        whoever asks may not use this vault, or when nothing comes back."""
        ...

    def read(self, reference: str) -> Secret: ...


class SecretService:
    vaults: Vaults | None = None
    """Set by `SecurityService`, because the vaults keep their own passwords here."""

    def __init__(
        self,
        *,
        workspace_id: str,
        store: OsStore,
        listed: SecretList,
        audit: Audit,
        masker: Masker,
    ) -> None:
        self._workspace_id = workspace_id
        self._store = store
        self._listed = listed
        self._audit = audit
        self._masker = masker
        self._session: dict[str, Secret] = {}
        self._lock = threading.RLock()

    def put(
        self,
        name: str,
        value: str | Secret,
        *,
        label: str | None = None,
        screen_path: str | None = None,
        session_only: bool = False,
    ) -> SecretInfo:
        secret = check_secret(name, value)
        reference = None
        if is_reference(secret.reveal()):
            # Before the lock: a slow vault does not hold up the other secrets.
            reference = self._the_vaults().accept(name, secret.reveal())
        else:
            self._masker.add(secret.reveal())
        with self._lock:
            before = self._listed.find(name)
            listed = ListedSecret(
                name=name,
                label=label or (before.label if before else name),
                screen_path=screen_path or (before.screen_path if before else None),
                version=None,
                parts=0,
                updated_at=datetime.now(UTC),
                reference=reference,
            )
            if reference:
                self._refer(listed, before)
                return self._info(listed, SecretState.IN_VAULT)
            action = "security.secret_kept_for_session" if session_only else "security.secret_saved"
            self._note(action, name, AuditResult.STARTED)
            try:
                if session_only:
                    self._forget_saved(before)
                    self._session[name] = secret
                else:
                    listed = self._save(listed, secret)
                    self._session.pop(name, None)
                self._listed.save(listed)
            except Exception as error:
                self._note(action, name, AuditResult.FAILED, getattr(error, "code", None))
                raise
            self._note(action, name, AuditResult.SUCCEEDED)
            return self._info(listed, self._state(listed))

    def _refer(self, listed: ListedSecret, before: ListedSecret | None) -> None:
        """Keep the reference, and forget the value that was saved before."""
        action, details = "security.secret_saved", {"reference": listed.reference}
        self._note(action, listed.name, AuditResult.STARTED, details)
        try:
            self._forget_saved(before)
            self._listed.save(listed)
            self._session.pop(listed.name, None)
        except Exception as error:
            details["reason_code"] = getattr(error, "code", None)
            self._note(action, listed.name, AuditResult.FAILED, details)
            raise
        self._note(action, listed.name, AuditResult.SUCCEEDED, details)

    def get(self, name: str) -> Secret:
        with self._lock:
            if name in self._session:
                return self._session[name]
            listed = self._listed.find(name)
            if listed is None:
                raise SecretNotFoundError(f"There is no secret with the name {name}.")
            if listed.reference is None:
                secret = self._read(listed)
        if listed.reference is not None:
            secret = self._the_vaults().read(listed.reference)
        self._masker.add(secret.reveal())
        return secret

    def _the_vaults(self) -> Vaults:
        if self.vaults is None:
            raise VaultReferenceError("This app has no vault to read from.")
        return self.vaults

    def delete(self, name: str) -> None:
        with self._lock:
            listed = self._listed.find(name)
            if listed is None:
                return
            self._note("security.secret_deleted", name, AuditResult.STARTED)
            try:
                if listed.version is not None:
                    self._remove_from_store(listed)
                self._session.pop(name, None)
                self._listed.remove(name)
            except Exception as error:
                code = getattr(error, "code", None)
                self._note("security.secret_deleted", name, AuditResult.FAILED, code)
                raise
            self._note("security.secret_deleted", name, AuditResult.SUCCEEDED)

    def list(self) -> Sequence[SecretInfo]:
        with self._lock:
            rows = sorted(self._listed.all(), key=lambda row: row.name)
            return [self._info(row, self._state(row)) for row in rows]

    def references(self) -> Sequence[SecretInfo]:
        """The secrets that stay in a vault."""
        rows = sorted(self._listed.all(), key=lambda row: row.name)
        return [self._info(row, SecretState.IN_VAULT) for row in rows if row.reference]

    def status(self) -> SecretStoreStatus:
        return self._store.status()

    def unlock(self) -> SecretStoreStatus:
        """Let the operating system ask the user. This can take minutes."""
        self._store.unlock()
        return self._store.status()

    def mask(self, text: str) -> str:
        return self._masker.mask(text)

    # -- one value in the store --------------------------------------------- #

    def _save(self, listed: ListedSecret, secret: Secret) -> ListedSecret:
        state = self._store.status()
        if state.state is SecretStoreState.UNAVAILABLE:
            raise SecretStoreUnavailableError(
                f"The secret was not saved. {state.reason or ''}".strip(),
                next_step=state.next_step,
            )
        version = random.token_hex(8)
        text = base64.b64encode(secret.reveal().encode("utf-8", "surrogatepass")).decode()
        size = self._store.max_length
        room = size - 100 if size else max(len(text), 1)
        parts = [text[start : start + room] for start in range(0, len(text), room)]
        key = self._key(listed.name)
        before = self._header(self._store.read(key))

        # The first part goes last. Until then the old value is whole, and a stop in the
        # middle leaves only parts that nobody points to.
        for number, part in enumerate(parts[1:], start=1):
            self._store.write(f"{key}#{version}.{number}", part)
        self._store.write(key, f"{_FORMAT} {version} {len(parts)} {_digest(text)} {parts[0]}")
        saved = replace(listed, version=version, parts=len(parts))
        if self._read(saved) != secret:
            raise SecretStoreUnavailableError(
                f"{self._store.name} did not give the secret back as it was saved."
            )
        if before is not None:
            self._remove_parts(key, before[0], before[1])
        return saved

    def _read(self, listed: ListedSecret) -> Secret:
        def again(reason: str) -> SecretNeedsEntryError:
            return SecretNeedsEntryError(f"“{listed.label}” {reason}")

        if listed.version is None:
            raise again("was kept for one session only, and that session has ended.")
        key = self._key(listed.name)
        try:
            first = self._store.read(key)
            if first is None:
                raise again("is not on this computer.")
            header = self._header(first)
            if header is None:
                raise again("is damaged.")
            version, count, digest, text = header
            if version != listed.version:
                raise again("is an older value than the one that was saved last.")
            for number in range(1, count):
                text += self._store.read(f"{key}#{version}.{number}") or ""
        except SecretStoreUnavailableError as error:
            raise again(f"cannot be read. {error.detail}") from None
        if _digest(text) != digest:
            raise again("is damaged.")
        return Secret(base64.b64decode(text).decode("utf-8", "surrogatepass"))

    @staticmethod
    def _header(first: str | None) -> tuple[str, int, str, str] | None:
        """Version, number of parts, digest and first part."""
        fields = first.split(" ") if first else []
        if len(fields) != 5 or fields[0] != _FORMAT or not fields[2].isascii():
            return None
        if not fields[2].isdigit() or not 1 <= int(fields[2]) <= 1000:
            return None
        return fields[1], int(fields[2]), fields[3], fields[4]

    def _remove_from_store(self, listed: ListedSecret) -> None:
        key = self._key(listed.name)
        header = self._header(self._store.read(key))
        self._store.remove(key)
        if header is not None:
            self._remove_parts(key, header[0], header[1])
        if listed.version is not None and (header is None or header[0] != listed.version):
            self._remove_parts(key, listed.version, listed.parts)

    def _remove_parts(self, key: str, version: str, count: int) -> None:
        for number in range(1, count):
            self._store.remove(f"{key}#{version}.{number}")

    def _forget_saved(self, listed: ListedSecret | None) -> None:
        """The user chose "this session only" over a value that was saved before."""
        if listed is None or listed.version is None:
            return
        with contextlib.suppress(SecretStoreUnavailableError):  # then there is nothing to remove
            self._remove_from_store(listed)

    def _key(self, name: str) -> str:
        return f"{self._workspace_id}/{name}"

    # -- helpers ------------------------------------------------------------- #

    def _state(self, listed: ListedSecret) -> SecretState:
        if listed.name in self._session:
            return SecretState.SESSION_ONLY
        if listed.reference:
            return SecretState.IN_VAULT
        try:
            self._read(listed)
        except SecretNeedsEntryError:
            return SecretState.NEEDS_ENTRY
        except SecretStoreLockedError:
            return SecretState.SAVED  # `status` says that the store is locked
        return SecretState.SAVED

    @staticmethod
    def _info(listed: ListedSecret, state: SecretState) -> SecretInfo:
        return SecretInfo(
            name=listed.name,
            label=listed.label,
            state=state,
            updated_at=listed.updated_at,
            screen_path=listed.screen_path,
            reference=listed.reference,
        )

    def _note(
        self, action: str, name: str, result: AuditResult, details: Details | str | None = None
    ) -> None:
        # When the log cannot be written, "started" raises and nothing changes. At the end
        # the change is made and "started" is in the log already, so that one may fail.
        started = result is AuditResult.STARTED
        with contextlib.nullcontext() if started else contextlib.suppress(SecurityError):
            self._audit.record(
                action,
                "secret",
                name,
                {"reason_code": details} if isinstance(details, str) else details,
                category=AuditCategory.SECURITY,
                result=result,
            )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:32]
