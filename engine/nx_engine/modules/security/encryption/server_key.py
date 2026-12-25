"""The key of a team server. A server has no keyring and no user who types a recovery key.

The key is random, and lies locked in the database, so a copy of the database opens nothing. What locks it is
one of two things, and the admin of the server chooses which:

- The key service of the customer (`key_service/`). Then the customer can take the key back at any time.
- The file `encryption-key`, one more secret of the server.

Either can be replaced without encrypting the data again, because only the key of the server is locked again.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Protocol, Self

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nx_engine.contracts.security import AuditCategory, SecurityError
from nx_engine.core import artifacts
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.encryption.keys import WorkspaceKey
from nx_engine.modules.security.models import Sessions, SettingRow

_log = logging.getLogger(__name__)

NAME: Final = "encryption-key"
MAKE_ONE: Final = "openssl rand -base64 32"
FOLDER: Final = "NX_SECRETS_DIR"
_USUAL_FOLDER: Final = "/run/nx/secrets"
_SETTING: Final = "server.key"
_HISTORY: Final = "server.key_history"
_STORED_FILES: Final = "server.stored_files"
_ENCRYPTED: Final = "encrypted"
_PLAIN: Final = "plain"
_BYTES: Final = 32


class ServerKeyError(SecurityError):
    """The server does not start with this. It would otherwise write readable files beside the
    encrypted ones."""

    code = "security.server_key_not_valid"
    next_step = f"Correct the file `{NAME}` in the secret of this server, then start it again."


class Master(Protocol):
    """Locks the key of the server, and opens it again."""

    @property
    def name(self) -> str:
        """Says which one it is. The database keeps it, so it holds nothing secret."""
        ...

    def lock(self, content: bytes, server: str) -> Mapping[str, str]: ...

    def open(self, box: Mapping[str, str], server: str) -> bytes:
        """Raises a SecurityError when it does not open the box."""
        ...


class FileMaster:
    """One line of the file `encryption-key`."""

    def __init__(self, master: bytes) -> None:
        self._box = AESGCM(master)
        # It is random, so nobody can guess it back from this.
        self.name = hashlib.sha256(b"nx server key 1" + master).hexdigest()[:16]

    @classmethod
    def read(cls, line: str) -> Self:
        try:
            key = base64.b64decode(line, validate=True)
        except (binascii.Error, ValueError):
            key = b""
        if len(key) != _BYTES:
            raise ServerKeyError(
                f"The file `{NAME}` of this server needs one key of {_BYTES} random bytes in each line.",
                next_step=f"Make a key with `{MAKE_ONE}`, and put it into the secret of this server.",
            )
        return cls(key)

    def lock(self, content: bytes, server: str) -> Mapping[str, str]:
        nonce = os.urandom(12)
        return {
            "nonce": nonce.hex(),
            "box": self._box.encrypt(nonce, content, bytes.fromhex(server)).hex(),
        }

    def open(self, box: Mapping[str, str], server: str) -> bytes:
        nonce, content = bytes.fromhex(box["nonce"]), bytes.fromhex(box["box"])
        try:
            return self._box.decrypt(nonce, content, bytes.fromhex(server))
        except InvalidTag:
            raise ServerKeyError("The locked key of this server was changed.") from None


def folder() -> Path:
    return Path(os.environ.get(FOLDER) or _USUAL_FOLDER)


def from_file() -> Sequence[FileMaster]:
    """The keys in the file, the newest first. Empty when there is no such file."""
    try:
        lines = (folder() / NAME).read_text("utf-8").split()
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError) as error:
        raise ServerKeyError(f"The file `{NAME}` of this server cannot be read.") from error
    return [FileMaster.read(line) for line in lines]


@dataclass(frozen=True, slots=True, kw_only=True)
class Opened:
    key: WorkspaceKey
    by: Master
    """What has locked it."""
    not_changed: str | None = None
    """Why a new master could not take over yet."""


def open_key(sessions: Sessions, audit: AuditService, given: Sequence[Master]) -> Opened | None:
    """The key of this server. The first start makes it. None: the server has no key, and never had one.

    The first of `given` locks it from now on. The others only open what they have locked before."""
    locked = _saved(sessions)
    if locked is None:
        if not given:
            return None
        key = WorkspaceKey.new()
        lock_with(sessions, audit, key, given[0], "security.server_key_made")
        return Opened(key=key, by=given[0])
    by = locked["by"]
    if not given:
        raise ServerKeyError(
            f"The key of this server is locked with “{by}”, and the secret of this server does not say how "
            "to open it. Without it, nobody can read the files and the passwords of this server.",
            next_step=f"Put the same `{NAME}` or `key-service.json` back into the secret of this server, then "
            "start it again.",
        )
    for place, master in enumerate(given):
        if master.name != by:
            continue
        found = read_box(master, locked)
        if place == 0:
            return Opened(key=found, by=master)
        try:
            lock_with(sessions, audit, found, given[0], "security.server_key_locked_again")
        except SecurityError as error:
            _log.warning("The new key does not lock this server yet: %s", error.detail)
            return Opened(key=found, by=master, not_changed=error.detail)
        return Opened(key=found, by=given[0])
    raise ServerKeyError(
        f"The key of this server is locked with “{by}”, and that is none of those in the secret of this "
        "server. They belong to another server, or a newer key took the place of this one.",
        next_step=f"Add the earlier key as well: as one more line at the end of `{NAME}`, or under `earlier` "
        "in `key-service.json`. Then start the server again.",
    )


def read_box(master: Master, locked: Mapping[str, str]) -> WorkspaceKey:
    key = WorkspaceKey.from_text(master.open(locked, locked["key_id"]).decode())
    if key is None or key.id.hex() != locked["key_id"]:
        raise ServerKeyError("What was locked is not the key of this server.")
    return key


def lock_with(
    sessions: Sessions, audit: AuditService, key: WorkspaceKey, master: Master, action: str
) -> None:
    """Lock the key of the server with this master. It counts only when the same master opens it again."""
    locked = {
        **master.lock(key.to_text().encode(), key.id.hex()),
        "key_id": key.id.hex(),
        "by": master.name,
    }
    if read_box(master, locked) != key:
        raise ServerKeyError("What was locked did not open again, so nothing was changed.")
    with sessions.session() as session:
        audit.record(
            action, "server", "server", {"key_id": key.id.hex(), "opened_by": master.name},
            category=AuditCategory.SECURITY, session=session,
        )  # fmt: skip
        session.merge(SettingRow(name=_SETTING, value=json.dumps(locked)))
        known = session.get(SettingRow, _HISTORY)
        before = json.loads(known.value) if known else []
        history = json.dumps([*before, {"by": master.name, "from": utc_now().isoformat()}])
        session.merge(SettingRow(name=_HISTORY, value=history))


def saved_box(sessions: Sessions) -> Mapping[str, str]:
    """The locked key, as it lies in the database."""
    found = _saved(sessions)
    assert found is not None, "a server that is open has a locked key"
    return found


def _saved(sessions: Sessions) -> dict[str, str] | None:
    with sessions.read_session() as session:
        row = session.get(SettingRow, _SETTING)
        return json.loads(row.value) if row else None


@dataclass(frozen=True, slots=True)
class Lock:
    """What locked the key of the server, and from when on. A backup from that time needs it."""

    by: str
    since: datetime


def history(sessions: Sessions) -> Sequence[Lock]:
    """The newest first."""
    with sessions.read_session() as session:
        row = session.get(SettingRow, _HISTORY)
        found = json.loads(row.value) if row else []
    return [Lock(it["by"], datetime.fromisoformat(it["from"])) for it in reversed(found)]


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
