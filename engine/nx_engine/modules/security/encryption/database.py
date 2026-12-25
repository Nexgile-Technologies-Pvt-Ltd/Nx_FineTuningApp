"""Opens the workspace database with SQLCipher, and encrypts one that is not encrypted yet.

SQLCipher encrypts each page with AES-256 and adds check bytes (HMAC-SHA512), also in the
WAL file. Its temporary tables stay in memory, because the library is built that way.
`check_library` makes sure of both.

https://www.zetetic.net/sqlcipher/sqlcipher-api describes the statements used here.
"""

from __future__ import annotations

import importlib
import itertools
import logging
from collections.abc import Iterator
from contextlib import closing
from enum import Enum
from pathlib import Path
from typing import Any

from nx_engine.contracts.security import EncryptionMissingError, WorkspaceDamagedError
from nx_engine.modules.security.encryption import disk
from nx_engine.modules.security.encryption.keys import ID_BYTES, WorkspaceKey

_log = logging.getLogger(__name__)

_PLAIN = b"SQLite format 3\x00"
WAIT_SECONDS = 15.0
_DRAFT = ".being-encrypted"


class Kind(Enum):
    MISSING = "missing"
    PLAIN = "plain"
    ENCRYPTED = "encrypted"


def look_at(path: Path) -> tuple[Kind, bytes]:
    """What lies there, and for an encrypted database the ID of the key it needs.

    SQLCipher keeps a random salt in the first 16 bytes. The app sets it to the ID of the
    key, so that a workspace can say which key it needs, even without its key file.
    """
    try:
        with path.open("rb") as file:
            start = file.read(ID_BYTES)
    except FileNotFoundError:
        return Kind.MISSING, b""
    if not start:  # SQLite makes an empty file before it writes the first page
        return Kind.MISSING, b""
    if start == _PLAIN:
        return Kind.PLAIN, b""
    if len(start) < ID_BYTES:
        raise WorkspaceDamagedError("The database of this workspace was cut off.")
    return Kind.ENCRYPTED, start


def driver() -> Any:
    """The `sqlite3` look-alike with SQLCipher inside. Never the plain one instead."""
    try:
        return importlib.import_module("sqlcipher3.dbapi2")
    except ImportError as error:
        raise EncryptionMissingError(
            "The part of the app that encrypts the workspace is missing or does not fit this system."
        ) from error


def check_library() -> str:
    """Return the version, or raise. The build of the installer runs this on each system."""
    with closing(driver().connect(":memory:")) as connection:
        version = connection.execute("PRAGMA cipher_version").fetchone()
        options = {row[0] for row in connection.execute("PRAGMA compile_options")}
    if not version or not version[0]:
        raise EncryptionMissingError("The database library of the app cannot encrypt.")
    if not options & {"TEMP_STORE=2", "TEMP_STORE=3"}:
        raise EncryptionMissingError(
            "The database library of the app would write temporary files that are not encrypted."
        )
    return str(version[0])


def connect(path: Path, key: WorkspaceKey | None, *, timeout: float | None = None) -> Any:
    """A connection as `core.db` needs it. No key means a database that is not encrypted,
    and only `encrypt` and tests ask for that."""
    connection = driver().connect(
        str(path),
        timeout=WAIT_SECONDS if timeout is None else timeout,
        check_same_thread=False,
        isolation_level=None,
    )
    try:
        # The app reports a wrong key itself. SQLCipher would write to the error output.
        connection.execute("PRAGMA cipher_log_level = NONE")
        if key is not None:
            connection.execute(f'PRAGMA key = "{_raw(key)}"')
    except BaseException:
        connection.close()
        raise
    return connection


def fits(path: Path, key: WorkspaceKey) -> bool:
    """Whether the key opens this database. Looks only at the first page, so a database that is
    damaged further on still counts, and the core then says so and offers the latest copy."""
    with closing(connect(path, key)) as connection:
        try:
            connection.execute("PRAGMA schema_version").fetchone()
        except driver().DatabaseError as error:
            if "not a database" in str(error):
                return False
            raise
    return True


def encrypt(path: Path, key: WorkspaceKey) -> None:
    """Put an encrypted copy in the place of the database, once the copy was checked.

    A stop at any moment leaves either the old database or the finished new one.
    """
    draft = path.with_name(path.name + _DRAFT)
    remove_draft(path)
    _put_away_the_wal(path)
    with closing(connect(path, None)) as connection:
        connection.execute("ATTACH DATABASE ? AS encrypted KEY ?", (str(draft), _raw(key)))
        connection.execute("SELECT sqlcipher_export('encrypted')").fetchall()
        for name in ("user_version", "application_id"):
            number = int(connection.execute(f"PRAGMA main.{name}").fetchone()[0])
            connection.execute(f"PRAGMA encrypted.{name} = {number}")
        connection.execute("DETACH DATABASE encrypted")
    disk.sync_file(draft)
    _check_copy(path, draft, key)
    disk.replace(draft, path)
    _log.info("The workspace database is encrypted now.")


def remove_draft(path: Path) -> None:
    """An earlier start may have stopped in the middle."""
    for ending in ("", "-journal", "-wal", "-shm"):
        path.with_name(path.name + _DRAFT + ending).unlink(missing_ok=True)


def _put_away_the_wal(path: Path) -> None:
    """Bring everything into the one file, and make sure that nobody else has it open."""
    with closing(connect(path, None)) as connection:
        try:
            busy = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
            state = connection.execute("PRAGMA integrity_check").fetchone()[0]
        except driver().OperationalError as error:
            if "locked" not in str(error):
                raise
            busy, mode, state = 1, "", ""
        except driver().DatabaseError as error:
            raise WorkspaceDamagedError("The database of this workspace is damaged.") from error
    if busy or mode != "delete":
        raise WorkspaceDamagedError(
            "Another program has the workspace open, so the app could not encrypt it.",
            next_step="Close other windows of this app and other programs that read its folder. "
            "Then start the app again. The app has not changed any file.",
        )
    if state != "ok":
        raise WorkspaceDamagedError("The database of this workspace is damaged.")


def _check_copy(original: Path, copy: Path, key: WorkspaceKey) -> None:
    with closing(connect(original, None)) as old, closing(connect(copy, key)) as new:
        problems = [
            *new.execute("PRAGMA cipher_integrity_check").fetchall(),
            *(row for row in new.execute("PRAGMA integrity_check") if row[0] != "ok"),
        ]
        same = not problems and all(
            left == right
            for left, right in itertools.zip_longest(_everything(old), _everything(new))
        )
    if not same:
        remove_draft(original)
        raise WorkspaceDamagedError(
            "The encrypted copy of the workspace was not the same as the original.",
            next_step="Start the app again. The original is still there, not encrypted.",
        )


def _everything(connection: Any) -> Iterator[tuple[Any, ...]]:
    """Each table, index and trigger, and each row of each table."""
    parts = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    yield from parts
    for kind, name, _table, sql in parts:
        if kind == "table" and not sql.upper().startswith("CREATE VIRTUAL"):
            quoted = name.replace('"', '""')
            yield from connection.execute(f'SELECT * FROM "{quoted}" NOT INDEXED')  # noqa: S608


def _raw(key: WorkspaceKey) -> str:
    """The key as it is, without a slow password function, and the salt after it."""
    return f"x'{key.derive('database').hex()}{key.id.hex()}'"
