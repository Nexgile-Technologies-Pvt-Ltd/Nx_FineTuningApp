"""The key of a team server. A server has no keyring and no user who types a recovery key.

Its admin gives it one more secret, the file `encryption-key`. That key opens only one thing: the key of
this server, which is random, and lies locked in the database. So the admin can replace the file without
encrypting everything again, and a copy of the database opens nothing.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nx_engine.contracts.security import AuditCategory, SecurityError
from nx_engine.core import artifacts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.encryption.keys import WorkspaceKey
from nx_engine.modules.security.models import Sessions, SettingRow

NAME: Final = "encryption-key"
MAKE_ONE: Final = "openssl rand -base64 32"
FOLDER: Final = "NX_SECRETS_DIR"
_USUAL_FOLDER: Final = "/run/nx/secrets"
_SETTING: Final = "server.key"
_STORED_FILES: Final = "server.stored_files"
_ENCRYPTED: Final = "encrypted"
_PLAIN: Final = "plain"
_BYTES: Final = 32


class ServerKeyError(SecurityError):
    """The server does not start with this. It would otherwise write readable files beside the
    encrypted ones."""

    code = "security.server_key_not_valid"
    next_step = f"Correct the file `{NAME}` in the secret of this server, then start it again."


def from_file() -> Sequence[bytes]:
    """The keys in the file, the newest first. Empty when there is no such file."""
    file = Path(os.environ.get(FOLDER) or _USUAL_FOLDER) / NAME
    try:
        lines = file.read_text("utf-8").split()
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError) as error:
        raise ServerKeyError(f"The file `{NAME}` of this server cannot be read.") from error
    return [_key(line) for line in lines]


def _key(line: str) -> bytes:
    try:
        key = base64.b64decode(line, validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != _BYTES:
        raise ServerKeyError(
            f"The file `{NAME}` of this server needs one key of {_BYTES} random bytes in each line.",
            next_step=f"Make a key with `{MAKE_ONE}`, and put it into the secret of this server.",
        )
    return key


def open_key(
    sessions: Sessions, audit: AuditService, given: Sequence[bytes]
) -> WorkspaceKey | None:
    """The key of this server. The first start makes it. None: the server has no key, and never had one."""
    with sessions.read_session() as session:
        row = session.get(SettingRow, _SETTING)
        locked = json.loads(row.value) if row else None
    if locked is None:
        if not given:
            return None
        key = WorkspaceKey.new()
        _save(sessions, audit, "security.server_key_made", key, given[0])
        return key
    if not given:
        raise ServerKeyError(
            f"The file `{NAME}` of this server is gone. Without it, nobody can read the files and "
            "the secrets of this server.",
            next_step="Put the same key back into the secret of this server, then start it again.",
        )
    for place, master in enumerate(given):
        if _name_of(master) == locked["by"] and (found := _unlock(locked, master)):
            if place > 0:
                _save(sessions, audit, "security.server_key_locked_again", found, given[0])
            return found
    raise ServerKeyError(
        f"The key in the file `{NAME}` does not open this server. It belongs to another one, or a newer "
        "key took its place.",
        next_step="Add the earlier key as one more line at the end of the file, then start the server "
        "again. After that start, the earlier key is not needed any more.",
    )


def encrypts_stored_files(sessions: Sessions) -> bool:
    """Whether the files of the store are encrypted. Not when the server ran without a key first: then
    nobody could tell a file from before from one that somebody has put in its place."""
    with sessions.read_session() as session:
        row = session.get(SettingRow, _STORED_FILES)
        known = row.value if row else None
    if known is None:
        known = _PLAIN if any(it.files for it in artifacts.space()) else _ENCRYPTED
        with sessions.session() as session:
            session.merge(SettingRow(name=_STORED_FILES, value=known))
    return known == _ENCRYPTED


def _save(
    sessions: Sessions,
    audit: AuditService,
    action: str,
    key: WorkspaceKey,
    master: bytes,
) -> None:
    nonce = os.urandom(12)
    box = AESGCM(master).encrypt(nonce, key.to_text().encode(), key.id)
    value = json.dumps(
        {
            "key_id": key.id.hex(),
            "by": _name_of(master),
            "nonce": nonce.hex(),
            "box": box.hex(),
        }
    )
    with sessions.session() as session:
        audit.record(
            action, "server", "server", {"key_id": key.id.hex(), "opened_by": _name_of(master)},
            category=AuditCategory.SECURITY, session=session,
        )  # fmt: skip
        session.merge(SettingRow(name=_SETTING, value=value))


def _unlock(locked: dict[str, str], master: bytes) -> WorkspaceKey | None:
    nonce, box, key_id = (bytes.fromhex(locked[it]) for it in ("nonce", "box", "key_id"))
    try:
        text = AESGCM(master).decrypt(nonce, box, key_id).decode()
    except InvalidTag:
        return None
    return WorkspaceKey.from_text(text)


def _name_of(master: bytes) -> str:
    """Says which key it was, and nothing about the key: it is random, so nobody can guess it back."""
    return hashlib.sha256(b"nx server key 1" + master).hexdigest()[:16]
