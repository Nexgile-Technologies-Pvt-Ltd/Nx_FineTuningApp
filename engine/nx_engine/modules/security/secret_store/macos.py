"""The macOS Keychain, through the `keyring` library.

macOS lets a program read an entry when it has the same code signature as the program
that made it. The engine is a Python program, so this only helps when the Python in
the app has its own signature (see docs/decisions/E20.1.md).
"""

from __future__ import annotations

import functools
from typing import Any

from nx_engine.contracts.security import (
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
)
from nx_engine.modules.security.secret_store.base import APP_NAME

# https://developer.apple.com/documentation/security/security-framework-result-codes
_USER_CANCELED = -128
_AUTH_FAILED = -25293
_NOT_FOUND = -25300
_INTERACTION_NOT_ALLOWED = -25308


class MacosStore:
    name = "macOS Keychain"
    max_length: int | None = None

    @functools.cached_property
    def _api(self) -> Any:
        # The library's own functions, and not `keyring.get_keyring()`: a settings file or
        # an environment variable could put a plain-text store in that place.
        from keyring.backends.macOS import api

        return api

    def status(self) -> SecretStoreStatus:
        try:
            self.read("status")
        except SecretStoreLockedError as error:
            return self._status(SecretStoreState.LOCKED, error.detail, error.next_step)
        except Exception as error:
            return self._status(
                SecretStoreState.UNAVAILABLE,
                getattr(error, "detail", f"The Keychain cannot be used ({type(error).__name__})."),
                "Open the app Keychain Access and check that your login keychain is there.",
            )
        return self._status(SecretStoreState.READY)

    def read(self, key: str) -> str | None:
        try:
            value: str | None = self._api.find_generic_password(None, APP_NAME, key, True)
            return value
        except self._api.Error as error:
            raise self._explain(error) from None

    def write(self, key: str, value: str) -> None:
        try:
            self._api.set_generic_password(None, APP_NAME, key, value)
        except self._api.Error as error:
            raise self._explain(error) from None

    def remove(self, key: str) -> None:
        try:
            self._api.delete_generic_password(None, APP_NAME, key)
        except self._api.NotFound:
            pass
        except self._api.Error as error:
            raise self._explain(error) from None

    def unlock(self) -> None:
        """macOS shows its own window when an entry is read."""
        self.read("status")

    def _status(
        self, state: SecretStoreState, reason: str | None = None, next_step: str | None = None
    ) -> SecretStoreStatus:
        return SecretStoreStatus(state=state, name=self.name, reason=reason, next_step=next_step)

    def _explain(self, error: Exception) -> Exception:
        code = error.args[0] if error.args and isinstance(error.args[0], int) else 0
        if code in {_USER_CANCELED, _AUTH_FAILED, _INTERACTION_NOT_ALLOWED}:
            return SecretStoreLockedError(
                "The macOS Keychain is locked, or it did not let the app in.",
                next_step="Unlock your login keychain in Keychain Access, then try again.",
            )
        return SecretStoreUnavailableError(f"The macOS Keychain gave an error ({code}).")
