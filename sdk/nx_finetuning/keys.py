"""Where the key comes from: the environment, or the secret store of the computer.

Never from the command line. What stands there is kept in the history of the shell, and every
other program on the computer can read it while the command runs.
"""

from __future__ import annotations

import os
from contextlib import suppress
from typing import Any

from ._http import NxError

KEY = "NX_API_KEY"
SERVICE = "nx-finetuning"
KEYS_START_WITH = "nxapi-"

_INSTALL = 'Install it with: pip install "nx-finetuning[keyring]"'


class KeyMissing(NxError):
    """There is no key for this address, or it cannot be read."""


def find(address: str) -> str:
    """The key for this address. The environment comes first."""
    if key := os.environ.get(KEY, "").strip():
        return key
    # Each system has its own errors, such as a locked store.
    with suppress(Exception):
        if kept := _store().get_password(SERVICE, address):
            return str(kept)
    raise KeyMissing(
        f"There is no key for {address}.",
        next_step=f"Make one in the app, under “API”. Then set the variable {KEY}, or run: nxft login",
    )


def save(address: str, key: str) -> None:
    """Keep the key in the secret store of this computer."""
    _use(lambda store: store.set_password(SERVICE, address, key))


def forget(address: str) -> bool:
    """Take the key out of the secret store. False when there was none."""

    def take_out(store: Any) -> bool:
        if store.get_password(SERVICE, address) is None:
            return False
        store.delete_password(SERVICE, address)
        return True

    return bool(_use(take_out))


def _use(work: Any) -> Any:
    store = _store()
    try:
        return work(store)
    except Exception as error:
        raise KeyMissing(
            f"The secret store of this computer does not answer: {type(error).__name__}.",
            next_step=f"Unlock it and try again, or set the variable {KEY} instead.",
        ) from None


def _store() -> Any:
    try:
        import keyring
    except ImportError:
        raise KeyMissing(
            "The secret store needs the package keyring.",
            next_step=f"{_INSTALL}. Or set the variable {KEY} instead.",
        ) from None
    return keyring
