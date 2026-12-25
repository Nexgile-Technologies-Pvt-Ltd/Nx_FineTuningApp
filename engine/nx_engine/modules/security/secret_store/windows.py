"""Windows Credential Manager, through the `keyring` library.

Windows encrypts these entries for the signed-in user with DPAPI. That protects them
from other users of the computer and from someone who takes the disk. It does not
protect them from another program that runs as the same user.
"""

from __future__ import annotations

import contextlib
import functools
from typing import Any

from nx_engine.contracts.security import (
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
)
from nx_engine.modules.security.secret_store.base import APP_NAME

_USER_NAME = "nx-finetuningapp"


class WindowsStore:
    name = "Windows Credential Manager"

    # One entry holds at most 5 * 512 bytes, and the library writes two bytes for each
    # character. `service.py` splits longer values.
    # https://learn.microsoft.com/windows/win32/api/wincred/ns-wincred-credentialw
    max_length: int | None = 1200

    @functools.cached_property
    def _vault(self) -> Any:
        # Named here on purpose. `keyring.get_keyring()` would let a settings file or an
        # environment variable put a plain-text store in this place.
        from keyring.backends.Windows import WinVaultKeyring

        vault: Any = WinVaultKeyring()  # type: ignore[no-untyped-call]
        # The default is "enterprise", which can copy the entry to other computers of
        # the user through a roaming profile.
        vault.persist = "local machine"
        return vault

    def status(self) -> SecretStoreStatus:
        try:
            self._vault.get_password(f"{APP_NAME}/status", _USER_NAME)
        except Exception as error:
            return SecretStoreStatus(
                state=SecretStoreState.UNAVAILABLE,
                name=self.name,
                reason=f"Windows Credential Manager gave an error ({_code(error)}).",
                next_step=(
                    "Check that the Windows service “Credential Manager” is running and that your "
                    "company allows saved credentials."
                ),
            )
        return SecretStoreStatus(state=SecretStoreState.READY, name=self.name)

    def read(self, key: str) -> str | None:
        with _Failures(self.name):
            value: str | None = self._vault.get_password(f"{APP_NAME}/{key}", _USER_NAME)
            return value

    def write(self, key: str, value: str) -> None:
        with _Failures(self.name):
            self._vault.set_password(f"{APP_NAME}/{key}", _USER_NAME, value)

    def remove(self, key: str) -> None:
        from keyring.errors import PasswordDeleteError

        with _Failures(self.name), contextlib.suppress(PasswordDeleteError):  # it is not there
            self._vault.delete_password(f"{APP_NAME}/{key}", _USER_NAME)

    def unlock(self) -> None:
        """Windows unlocks it when the user signs in."""


def _code(error: BaseException) -> str:
    """The number of the error only. The text could repeat what was passed in."""
    return str(getattr(error, "winerror", type(error).__name__))


class _Failures:
    def __init__(self, name: str) -> None:
        self._name = name

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: object, error: BaseException | None, _: object) -> None:
        if isinstance(error, Exception):
            raise SecretStoreUnavailableError(
                f"{self._name} gave an error ({_code(error)}), so the secret was not saved or read."
            ) from None
