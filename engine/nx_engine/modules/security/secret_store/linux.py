"""The Secret Service of the Linux desktop: GNOME Keyring, oo7, KWallet or KeePassXC.

Linux has no store of its own, so three things can be missing, and in each case the app
refuses to save (DSK-11):

* no service at all, for example on a server or in a small window manager;
* a service that this file does not know, so nobody can say how it saves;
* a keyring without a password. GNOME Keyring and oo7 then write each secret into a file
  as readable text. This happens in practice, for example when somebody left the
  password empty to stop the question at sign-in. The service does not tell, so the app
  saves a random word and looks for it in the keyring files.
"""

from __future__ import annotations

import os
import secrets as random
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from nx_engine.contracts.security import (
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
)
from nx_engine.modules.security.secret_store.base import APP_NAME

_APP_ID = "nx-finetuningapp"
_BUS_NAME = "org.freedesktop.secrets"

# The start of the program's name, as the kernel gives it (15 characters at most).
_SAVES_TO_KEYRING_FILES = {"gnome-keyring-d": "GNOME Keyring", "oo7-daemon": "oo7 (GNOME)"}
_ALWAYS_ENCRYPTS = {
    "kwalletd5": "KWallet",
    "kwalletd6": "KWallet",
    "ksecretd": "KWallet",
    "keepassxc": "KeePassXC",
}

_SET_UP = (
    "Install and start GNOME Keyring, KWallet or KeePassXC, sign in again and try again. "
    "Until then you can use the secret for this session only."
)


def _refused(reason: str, next_step: str = _SET_UP) -> SecretStoreUnavailableError:
    return SecretStoreUnavailableError(reason, next_step=next_step)


class LinuxStore:
    name = "Secret Service"
    max_length: int | None = None

    def __init__(self) -> None:
        self._checked: set[str] = set()
        """Collections that were seen to encrypt what they save."""

    # -- the calls --------------------------------------------------------- #

    def status(self) -> SecretStoreStatus:
        try:
            with self._collection() as collection:
                self._require_encrypted(collection)
        except SecretStoreLockedError as error:
            state = SecretStoreState.LOCKED
            return SecretStoreStatus(
                state=state, name=self.name, reason=error.detail, next_step=error.next_step
            )
        except SecretStoreUnavailableError as error:
            state = SecretStoreState.UNAVAILABLE
            return SecretStoreStatus(
                state=state, name=self.name, reason=error.detail, next_step=error.next_step
            )
        return SecretStoreStatus(state=SecretStoreState.READY, name=self.name)

    def read(self, key: str) -> str | None:
        with self._collection() as collection:
            for item in collection.search_items(_attributes(key)):
                value: bytes = item.get_secret()
                return value.decode("utf-8", "replace")
        return None

    def write(self, key: str, value: str) -> None:
        with self._collection() as collection:
            self._require_encrypted(collection)
            collection.create_item(
                f"{APP_NAME}: {key}", _attributes(key), value.encode(), replace=True
            )

    def remove(self, key: str) -> None:
        with self._collection() as collection:
            for item in list(collection.search_items(_attributes(key))):
                item.delete()

    def unlock(self) -> None:
        with self._connection() as connection:
            import secretstorage  # type: ignore[import-not-found]

            # Asks for a new password when the user has no keyring yet.
            collection = secretstorage.get_default_collection(connection)
            if collection.is_locked() and collection.unlock():
                raise SecretStoreLockedError(f"{self.name} was not unlocked.")

    # -- helpers ----------------------------------------------------------- #

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        try:
            import secretstorage  # type: ignore[import-not-found]
            from jeepney import DBusErrorResponse  # type: ignore[import-not-found, import-untyped]
            from secretstorage.exceptions import (  # type: ignore[import-not-found]
                LockedException,
                SecretServiceNotAvailableException,
                SecretStorageException,
            )
        except ImportError as error:
            raise _refused(
                f"A part of the app is missing ({error.name}), so secrets cannot be saved.",
                "Install the app again.",
            ) from None
        try:
            with closing(secretstorage.dbus_init()) as connection:
                if not secretstorage.check_service_availability(connection):
                    raise _refused("This computer has no secret store that is running.")
                self.name = _provider(connection)[1]
                yield connection
        except LockedException:
            raise self._locked() from None
        except SecretServiceNotAvailableException:
            raise _refused("This computer has no secret store that is running.") from None
        except (SecretStorageException, DBusErrorResponse, OSError) as error:
            raise _refused(
                f"The secret store of this computer cannot be used ({type(error).__name__})."
            ) from None

    @contextmanager
    def _collection(self) -> Iterator[Any]:
        """The user's default keyring, unlocked. Never shows a window."""
        with self._connection() as connection:
            import secretstorage  # type: ignore[import-not-found]
            from secretstorage.util import DBusAddressWrapper  # type: ignore[import-not-found]

            service = DBusAddressWrapper(
                "/org/freedesktop/secrets", "org.freedesktop.Secret.Service", connection
            )
            (path,) = service.call("ReadAlias", "s", "default")
            if path == "/":
                raise SecretStoreLockedError(
                    f"{self.name} has no default keyring yet.",
                    next_step="Choose “Unlock”, set a password for the new keyring and try again.",
                )
            collection = secretstorage.Collection(connection, path)
            if collection.is_locked():
                raise self._locked()
            yield collection

    def _locked(self) -> SecretStoreLockedError:
        return SecretStoreLockedError(f"{self.name} is locked.")

    def _require_encrypted(self, collection: Any) -> None:
        path: str = collection.collection_path
        if path in self._checked:
            return
        program, name = _provider(collection.connection)
        if program in _ALWAYS_ENCRYPTS:
            self._checked.add(path)
            return
        if program not in _SAVES_TO_KEYRING_FILES:
            raise _refused(
                f"The app does not know how “{program}” saves secrets, so it does not use it."
            )
        if path.endswith("/session"):
            raise _refused(f"{name} would forget the secret when you sign out.")
        encrypted = _saves_encrypted(collection)
        if encrypted is None:
            raise _refused(f"The app could not check whether {name} encrypts what it saves.")
        if not encrypted:
            raise _refused(
                f"Your keyring in {name} has no password, so it would save the secret as "
                "readable text.",
                "Set a password for the keyring, for example in the app “Passwords and Keys”, "
                "restart Nx FineTuningApp and try again. Until then you can use the secret for "
                "this session only.",
            )
        self._checked.add(path)


def _attributes(key: str) -> dict[str, str]:
    return {"application": _APP_ID, "key": key}


def _provider(connection: Any) -> tuple[str, str]:
    """The program behind the service, and the name to show."""
    from jeepney import DBusErrorResponse  # type: ignore[import-not-found, import-untyped]
    from jeepney.bus_messages import message_bus  # type: ignore[import-not-found, import-untyped]
    from jeepney.io.blocking import Proxy  # type: ignore[import-not-found, import-untyped]

    bus = Proxy(message_bus, connection)
    try:
        bus.StartServiceByName(_BUS_NAME)
        (process_id,) = bus.GetConnectionUnixProcessID(_BUS_NAME)
        program = Path(f"/proc/{process_id}/comm").read_text().strip()
    except (DBusErrorResponse, OSError):
        program = "unknown"
    names = _SAVES_TO_KEYRING_FILES | _ALWAYS_ENCRYPTS
    return program, names.get(program, "Secret Service")


def _keyring_files() -> dict[Path, tuple[int, int]]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    found = {}
    for path in (home / "keyrings").glob("**/*.keyring"):
        try:
            facts = path.stat()
        except OSError:
            continue
        found[path] = (facts.st_mtime_ns, facts.st_size)
    return found


def _saves_encrypted(collection: Any, patience: float = 2.0) -> bool | None:
    """Save a random word and look for it in the keyring files. None means that no file
    changed, so nobody can say."""
    word = "check-" + random.token_hex(24)
    before = _keyring_files()
    item = collection.create_item(
        f"{APP_NAME}: check", _attributes("check"), word.encode(), replace=True
    )
    try:
        deadline = time.monotonic() + patience
        while True:
            changed = [
                path for path, facts in _keyring_files().items() if before.get(path) != facts
            ]
            try:
                contents = [path.read_bytes() for path in changed]
            except OSError:
                contents = []
            if any(word.encode() in content for content in contents):
                return False
            if contents:
                return True
            if time.monotonic() > deadline:
                return None
            time.sleep(0.05)
    finally:
        item.delete()
