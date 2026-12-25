"""The place where a team server keeps its backups: a bucket of its own, with keys of its own (E02.3).

Everything in it is cut into pieces of a few megabytes. Each piece is compressed, sealed with the backup key, and
stored once under a name that only the holder of the key can work out. So a backup that finds most pieces there
already is small and quick. A backup itself is a short list: which tables and files, and which pieces they are
made of. It appears only when all of its pieces are there.

    <prefix>/pieces/    the sealed content
    <prefix>/lists/     one small file for each backup
    <prefix>/holds/     one for each backup that nobody may remove
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import zlib
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import TYPE_CHECKING, Any, Self

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import disks
from .errors import ConflictError, NotAvailableError, NotFoundError, StorageError
from .ids import new_id
from .settings import ServerSettings
from .types import utc_now

if TYPE_CHECKING:
    from .object_storage import RemoteStore

log = logging.getLogger(__name__)

MARK = b"NXBACK1\n"
_KEY_ID = 8
_NONCE = 12
_HEADER = len(MARK) + _KEY_ID + _NONCE
AT_ONCE = 6
"""How many pieces travel at the same time (proposed)."""
_RAW, _PACKED = b"r", b"z"
_SAMPLE = 64 * 1024


class BackupKeyMissingError(NotAvailableError):
    """The key of a backup is not among the keys of this server."""

    code = "core.backup_key_missing"
    title = "The key of this backup is missing"

    def __init__(self, needed: str, there: Iterable[str]) -> None:
        known = ", ".join(there) or "none"
        super().__init__(
            f"This backup was sealed with the backup key {needed}. The keys of this server are: {known}.",
            next_step="Add the older key as another line to `backup-key` in the secret of the installation.",
        )
        self.needed = needed


class BackupDamagedError(StorageError):
    """A part of a backup is gone, or was changed."""

    code = "core.backup_damaged"
    status = 409
    title = "The backup is damaged"

    def __init__(self, what: str, pieces: Iterable[str] = ()) -> None:
        super().__init__(
            f"The backup is damaged: {what}",
            next_step="Use an older backup. The next one writes the damaged parts again.",
        )
        self.pieces = tuple(pieces)


class BackupPlaceFullError(StorageError):
    """There is no room for another backup, and nothing that may be removed."""

    code = "core.backup_place_full"
    status = 507
    title = "The place for backups is full"

    def __init__(self) -> None:
        super().__init__(
            "The place for backups is full, and no backup in it has expired. Nothing was removed.",
            next_step="Give the bucket more room, or keep backups for a shorter time in the Helm chart.",
        )


class BackupNotFoundError(NotFoundError):
    """There is no such backup."""

    code = "core.backup_not_found"
    title = "This backup does not exist"

    def __init__(self, detail: str = "There is no backup with this ID.") -> None:
        super().__init__(detail, next_step="Look at the list of backups, and at the prefix.")


class BackupsOffError(ConflictError):
    """The admin has not set up backups."""

    code = "core.backups_off"
    title = "This server makes no backups"

    def __init__(self) -> None:
        super().__init__(
            "This server makes no backups yet.",
            next_step="Set `backup.enabled` and a bucket in the Helm chart, then run `helm upgrade`.",
        )


class Key:
    """One line of `backup-key`. Its ID may be shown, and says nothing about the key."""

    def __init__(self, text: str) -> None:
        secret = text.strip().encode()
        self.id = _derived(secret, b"nx backup id", _KEY_ID).hex()
        self._names = _derived(secret, b"nx backup names", 32)
        self._cipher = AESGCM(_derived(secret, b"nx backup seal", 32))

    def name_of(self, content: bytes) -> str:
        """The same content gets the same name, and the name tells nobody else what the content is."""
        return hmac.new(self._names, content, hashlib.sha256).hexdigest()

    def seal(self, name: str, content: bytes) -> bytes:
        header = MARK + bytes.fromhex(self.id) + os.urandom(_NONCE)
        return header + self._cipher.encrypt(header[-_NONCE:], _pack(content), _bound(header, name))

    def open(self, name: str, sealed: bytes) -> bytes:
        """Raises `InvalidTag` when a single byte is not what it was, or when it belongs to another name."""
        header, body = sealed[:_HEADER], sealed[_HEADER:]
        return _unpack(self._cipher.decrypt(header[-_NONCE:], body, _bound(header, name)))


def _derived(secret: bytes, what_for: bytes, length: int) -> bytes:
    return HKDF(algorithm=SHA256(), length=length, salt=None, info=what_for).derive(secret)


def _bound(header: bytes, name: str) -> bytes:
    return header[:-_NONCE] + name.encode()


def _pack(content: bytes) -> bytes:
    """Compress what gets smaller. Weights and pictures do not, so a part of them is tried first."""
    sample = content[:_SAMPLE]
    if len(zlib.compress(sample, 1)) > 0.9 * len(sample):
        return _RAW + content
    return _PACKED + zlib.compress(content, 1)


def _unpack(packed: bytes) -> bytes:
    return zlib.decompress(packed[1:]) if packed[:1] == _PACKED else packed[1:]


@dataclass(frozen=True, slots=True, kw_only=True)
class Head:
    """What can be said about a backup without its key."""

    id: str
    key_id: str
    snapshot_at: datetime
    """Everything in the backup is as it was at this moment."""
    finished_at: datetime
    expires_at: datetime
    installation: str
    app_version: str
    is_complete: bool
    """False when a file that the database names could not be copied."""
    rows: int
    files: int
    size: int
    """How much it holds, before it is compressed."""

    def as_json(self) -> dict[str, Any]:
        found = asdict(self)
        return {
            name: value.isoformat() if isinstance(value, datetime) else value
            for name, value in found.items()
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Self:
        times = ("snapshot_at", "finished_at", "expires_at")
        return cls(**{**data, **{name: datetime.fromisoformat(data[name]) for name in times}})


@dataclass(frozen=True, slots=True, kw_only=True)
class Hold:
    """Why nobody may remove a backup, for example because of a lawsuit."""

    backup_id: str
    reason: str
    since: datetime


@dataclass(frozen=True, slots=True)
class CleanUp:
    """What was removed."""

    backups: int = 0
    pieces: int = 0


class Place:
    """Reads and writes the backups of one installation. Only one program may write at a time."""

    def __init__(self, server: ServerSettings, scratch: Path, prefix: str | None = None) -> None:
        """`prefix` is where another installation has its backups, to restore one of them."""
        from .object_storage import open_bucket  # slow to load, and not in the desktop app

        if server.backup is None:
            raise BackupsOffError
        settings = server.backup
        bucket = replace(settings.bucket, prefix=prefix or settings.bucket.prefix)

        def part(name: str) -> RemoteStore:
            there = replace(bucket, prefix=f"{bucket.prefix.strip('/')}/{name}")
            return open_bucket(replace(server, bucket=there))

        self.settings = settings
        self.keys = {key.id: key for key in map(Key, settings.keys)}
        self.key = Key(settings.keys[0])
        """What seals new backups. The older ones only open what they sealed."""
        self._pieces, self._lists, self._holds = part("pieces"), part("lists"), part("holds")
        self._scratch = scratch
        self._known: set[str] | None = None
        self._making_room = Lock()
        self.mine: set[str] = set()
        """The pieces of the backup that is being made. A clean-up leaves them alone."""

    def check(self) -> None:
        """Raise when the place does not answer, or refuses."""
        self._lists.check()

    def try_out(self) -> None:
        """Write a small file, find it, read it and delete it."""
        self._pieces.try_out()

    # --- Pieces ---

    def known(self) -> set[str]:
        """Return the names of all pieces that are there."""
        if self._known is None:
            with self._pieces.explained():
                self._known = {name for name, _ in self._pieces.listed()}
        return self._known

    def distrust(self, names: Iterable[str]) -> None:
        """Write these pieces again when they are needed, because a test found them damaged."""
        self.known().difference_update(names)

    def put(self, content: bytes) -> str:
        """Store a piece, unless it is there, and return its name."""
        name = self.key.name_of(content)
        self.mine.add(name)
        if name not in self.known():
            self._write(self._pieces, name, content)
            self.known().add(name)
        return name

    def keep(self, names: Iterable[str]) -> None:
        """Use pieces that are there already for the backup that is being made."""
        self.mine.update(names)

    def _write(self, store: RemoteStore, name: str, content: bytes) -> None:
        from .object_storage import StorageFullError

        sealed = self.key.seal(name, content)
        while True:
            try:
                self._add(store, name, sealed)
                return
            except StorageFullError:
                self.make_room()

    def get(self, name: str) -> bytes:
        """Return the content of a piece. Raises `BackupDamagedError` or `BackupKeyMissingError`."""
        return self._read(self._pieces, name)

    def _read(self, store: RemoteStore, name: str) -> bytes:
        try:
            with store.explained():
                sealed = store.read(name)
        except FileNotFoundError:
            raise BackupDamagedError("a part of it is gone.", [name]) from None
        if sealed[: len(MARK)] != MARK or len(sealed) < _HEADER:
            raise BackupDamagedError("a part of it was changed.", [name])
        key_id = sealed[len(MARK) : len(MARK) + _KEY_ID].hex()
        key = self.keys.get(key_id)
        if key is None:
            raise BackupKeyMissingError(key_id, self.keys)
        try:
            return key.open(name, sealed)
        except (InvalidTag, zlib.error):
            raise BackupDamagedError("a part of it was changed.", [name]) from None

    # --- Lists ---

    def save(self, head: Head, index: dict[str, Any]) -> None:
        """Make a backup visible. All of its pieces have to be there."""
        piece = self.put(json.dumps(index).encode())
        outside = head.as_json()
        # The part that anybody can read is bound to the sealed one, so nobody can change it unnoticed.
        sealed = self.key.seal(_canonical(outside), json.dumps({"index": piece}).encode())
        text = json.dumps({"head": outside, "sealed": base64.b64encode(sealed).decode()})
        self._add(self._lists, head.id, text.encode())

    def _add(self, store: RemoteStore, name: str, content: bytes) -> None:
        file = self._scratch / f"{new_id()}.sealed"
        try:
            try:
                file.write_bytes(content)
            except OSError as error:
                if disks.is_full(error):
                    raise disks.DiskFullError(self._scratch, len(content)) from error
                raise
            with store.explained():
                store.add(file, name)
        finally:
            disks.remove(file)

    def heads(self) -> list[Head]:
        """Return every backup, the newest first. One whose list cannot be read is left out, and logged."""
        with self._lists.explained():
            names = [name for name, _ in self._lists.listed()]
        found = []
        for name in names:
            with suppress(BackupNotFoundError):  # removed in this moment
                try:
                    found.append(self._list(name)[0])
                except BackupDamagedError:
                    log.error("The list of the backup %s cannot be read", name)
        return sorted(found, key=lambda head: head.snapshot_at, reverse=True)

    def find(self, backup_id: str) -> Head:
        """Return one backup. `latest` stands for the newest complete one."""
        if backup_id != "latest":
            return self._list(backup_id)[0]
        for head in self.heads():
            if head.is_complete:
                return head
        raise BackupNotFoundError("There is no complete backup in this place.")

    def index(self, head: Head) -> dict[str, Any]:
        """Return what a backup is made of."""
        if head.key_id not in self.keys:
            raise BackupKeyMissingError(head.key_id, self.keys)
        read, sealed = self._list(head.id)
        try:
            inside = json.loads(self.keys[head.key_id].open(_canonical(read.as_json()), sealed))
        except (InvalidTag, zlib.error):
            raise BackupDamagedError("its list was changed.") from None
        found: dict[str, Any] = json.loads(self.get(inside["index"]))
        return {**found, "piece": inside["index"]}

    def _list(self, name: str) -> tuple[Head, bytes]:
        try:
            with self._lists.explained():
                text = self._lists.read(name)
            data = json.loads(text)
            return Head.from_json(data["head"]), base64.b64decode(data["sealed"])
        except FileNotFoundError:
            raise BackupNotFoundError from None
        except (ValueError, KeyError, TypeError):
            raise BackupDamagedError("its list cannot be read.") from None

    # --- Holds ---

    def hold(self, backup_id: str, reason: str) -> Hold:
        """Keep a backup until somebody lets go of it, whatever its age."""
        self.find(backup_id)
        hold = Hold(backup_id=backup_id, reason=reason, since=utc_now())
        content = {"reason": reason, "since": hold.since.isoformat()}
        self._add(self._holds, backup_id, self.key.seal(backup_id, json.dumps(content).encode()))
        return hold

    def let_go(self, backup_id: str) -> None:
        """Take back `hold`. It is fine when there is none."""
        with self._holds.explained():
            self._holds.delete(backup_id)

    def holds(self) -> dict[str, Hold]:
        """Return the holds by backup. One that cannot be read still counts."""
        with self._holds.explained():
            found = dict(self._holds.listed())
        holds = {}
        for backup_id, since in found.items():
            hold = Hold(backup_id=backup_id, reason="The reason cannot be read.", since=since)
            with suppress(BackupDamagedError, BackupKeyMissingError):
                data = json.loads(self._read(self._holds, backup_id))
                hold = replace(hold, reason=data["reason"])
            holds[backup_id] = hold
        return holds

    # --- Removing ---

    def expired(self, now: datetime | None = None) -> list[Head]:
        """Return the backups that may go, the oldest first. Never one on hold, and never the newest complete one."""
        heads, holds = self.heads(), self.holds()
        newest = next((head.id for head in heads if head.is_complete), None)
        return [
            head
            for head in reversed(heads)
            if head.expires_at <= (now or utc_now()) and head.id not in holds and head.id != newest
        ]

    def make_room(self) -> None:
        """Remove the oldest backup that has expired. Raises `BackupPlaceFullError` when there is none."""
        with self._making_room:
            old = self.expired()
            if not old:
                raise BackupPlaceFullError
            log.warning("The place for backups is full. Removing that of %s", old[0].snapshot_at)
            self.remove(old[:1])

    def clean_up(self, now: datetime | None = None) -> CleanUp:
        """Remove what has expired."""
        return self.remove(self.expired(now))

    def remove(self, backups: Iterable[Head]) -> CleanUp:
        """Remove backups, and the pieces that no other one needs."""
        gone = list(backups)
        with self._lists.explained():
            for head in gone:
                self._lists.delete(head.id)
        try:
            needed = self._needed()
        except (BackupDamagedError, BackupKeyMissingError) as error:
            # Better too much than too little: a piece could belong to the backup that cannot be read.
            log.warning("No piece is removed, because a backup cannot be read: %s", error.detail)
            return CleanUp(len(gone))
        unused = self.known() - needed - self.mine
        with self._pieces.explained():
            for name in unused:
                self._pieces.delete(name)
        self.known().difference_update(unused)
        return CleanUp(len(gone), len(unused))

    def _needed(self) -> set[str]:
        with self._lists.explained():
            names = [name for name, _ in self._lists.listed()]
        needed: set[str] = set()
        read: dict[str, set[str]] = {}
        """Most lists share most of their pieces with the one before."""
        for name in names:
            index = self.index(self._list(name)[0])
            needed.add(index["piece"])
            for table in index["tables"]:
                needed.update(table["pieces"])
            for piece in index["files"]["pieces"]:
                if piece not in read:
                    lines = self.get(piece).splitlines()
                    read[piece] = {part for line in lines for part in json.loads(line)["pieces"]}
                needed.add(piece)
                needed |= read[piece]
        return needed


def _canonical(head: dict[str, Any]) -> str:
    return json.dumps(head, sort_keys=True)


class Conveyor:
    """Does work on a few pieces at once, and never holds more than those in memory."""

    def __init__(self, at_once: int = AT_ONCE) -> None:
        self._pool = ThreadPoolExecutor(at_once, thread_name_prefix="backup")
        self._room = BoundedSemaphore(at_once + 2)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._pool.shutdown(cancel_futures=True)

    def add[Result](self, work: Callable[..., Result], *args: Any) -> Future[Result]:
        """Wait for room, then do it in another thread."""
        self._room.acquire()
        try:
            future = self._pool.submit(work, *args)
        except BaseException:
            self._room.release()
            raise
        future.add_done_callback(lambda _: self._room.release())
        return future

    def in_order[Item, Result](
        self, work: Callable[[Item], Result], items: Iterable[Item]
    ) -> Iterator[Result]:
        """Yield the results in the order of the items, and stay a few steps ahead."""
        waiting: list[Future[Result]] = []
        for item in items:
            waiting.append(self.add(work, item))
            if len(waiting) > AT_ONCE:
                yield waiting.pop(0).result()
        for future in waiting:
            yield future.result()
