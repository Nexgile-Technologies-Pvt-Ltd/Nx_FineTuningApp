"""Large files of the workspace, each stored once under its SHA-256 digest.

    from nx_engine.core import artifacts

    digest = artifacts.put(stream, "documents")
    artifacts.use(digest, "sources.document", document_id, label="Handbook.pdf", file_name="Handbook.pdf")

    with artifacts.open(digest) as file:
        ...

A file stays as long as an object uses it. Say so with `use()` in the same `db.session()` block that saves the
object, and with `release()` when the object is deleted. A file that nothing uses goes away after 7 days.

All calls work in the engine and in jobs.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO, Protocol, cast

import sqlalchemy as sa

from . import db, disks
from .bridge import in_engine
from .errors import ConflictError, InvalidError, NotFoundError, StorageError
from .ids import new_id
from .models import FileRow, FileUseRow
from .types import utc_now

log = logging.getLogger(__name__)

KEEP_UNUSED = timedelta(days=7)
"""How long a file stays after the last object let go of it (proposed)."""
BLOCK = 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_KIND = re.compile(r"[a-z][a-z_]{1,39}")


class FileState(StrEnum):
    """What is on the disk for a stored file."""

    OK = "ok"
    MISSING = "missing"
    CHANGED = "changed"


@dataclass(frozen=True, slots=True)
class FileUse:
    """An object that needs a file."""

    object_type: str
    """The module and the kind of object, for example `datasets.version`."""
    object_id: str
    label: str
    """The object in the words of the user, for example `Claims, version 3`."""
    file_name: str | None = None


@dataclass(frozen=True, slots=True)
class StoredFile:
    """What the store knows about a file."""

    digest: str
    kind: str
    size: int
    stored_at: datetime
    state: FileState
    uses: tuple[FileUse, ...] = ()


@dataclass(frozen=True, slots=True)
class Space:
    """How much the files of one kind take."""

    kind: str
    files: int
    size: int
    unused_size: int
    """The part that the next clean-ups free, because nothing uses it."""


@dataclass(frozen=True, slots=True)
class CleanUp:
    """What a clean-up removed."""

    files: int = 0
    size: int = 0
    kept_open: int = 0
    """Files that something was reading. The next clean-up tries again."""


class FileMissingError(NotFoundError):
    """The store does not have this file, or not any more."""

    code = "core.file_missing"
    title = "A file is missing"

    def __init__(self, digest: str, uses: tuple[FileUse, ...] = ()) -> None:
        super().__init__(
            f"The file {_short(digest)} is not in this workspace any more.{_needed_by(uses)}",
            next_step="Import it again, or put the workspace folder back from a backup.",
        )
        self.digest = digest
        self.uses = uses


class FileChangedError(StorageError):
    """The content on the disk does not match the digest."""

    code = "core.file_changed"
    status = 409
    title = "A file was changed outside the app"

    def __init__(self, digest: str, uses: tuple[FileUse, ...] = ()) -> None:
        super().__init__(
            f"The file {_short(digest)} was changed or damaged on the disk.{_needed_by(uses)}",
            next_step="Do not use it. Import it again, or put the workspace folder back from a backup.",
        )
        self.digest = digest
        self.uses = uses


class FileInUseError(ConflictError):
    """An object still needs the file."""

    code = "core.file_in_use"
    title = "This file is still in use"

    def __init__(self, digest: str, uses: tuple[FileUse, ...]) -> None:
        super().__init__(
            f"The file {_short(digest)} cannot be deleted.{_needed_by(uses)}",
            next_step="Delete what uses it first.",
        )
        self.uses = uses


def _short(digest: str) -> str:
    return f"{digest[:12]}…"


def _needed_by(uses: tuple[FileUse, ...]) -> str:
    if not uses:
        return ""
    names = [use.label for use in uses[:5]]
    more = f" and {len(uses) - 5} more" if len(uses) > 5 else ""
    return f" It is used by: {', '.join(names)}{more}."


# --- Where the content is --------------------------------------------------------------------------------------


class Store(Protocol):
    """Keeps content by digest. A folder on the desktop, and object storage on the team server (R2)."""

    def add(self, file: Path, digest: str) -> None:
        """Take over a finished file on this computer. When the digest is there already, replace it."""
        ...

    def open(self, digest: str) -> BinaryIO:
        """Return a file that can be read from any place. Raises `FileNotFoundError`."""
        ...

    def size(self, digest: str) -> int | None:
        """Return the size as it is stored, or None when the content is not there."""
        ...

    def delete(self, digest: str) -> None:
        """Remove the content. It is fine when it is not there."""
        ...

    def listed(self) -> Iterator[tuple[str, datetime]]:
        """Yield every digest that is there, and when it was added."""
        ...


class FolderStore:
    """Files in the workspace folder: `artifacts/<first two characters>/<digest>`.

    Digests are written in lower case with the characters 0-9 and a-f only, so no system forbids a name and no
    two names differ only in upper and lower case.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def path(self, digest: str) -> Path:
        return self.folder / digest[:2] / digest

    def add(self, file: Path, digest: str) -> None:
        target = self.path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        disks.replace(file, target)

    def open(self, digest: str) -> BinaryIO:
        return disks.patiently(lambda: self.path(digest).open("rb"))

    def size(self, digest: str) -> int | None:
        try:
            return self.path(digest).stat().st_size
        except FileNotFoundError:
            return None

    def delete(self, digest: str) -> None:
        disks.patiently(lambda: self.path(digest).unlink(missing_ok=True), seconds=1)

    def listed(self) -> Iterator[tuple[str, datetime]]:
        for file in self.folder.glob("??/*"):
            if _DIGEST.fullmatch(file.name):
                changed = datetime.fromtimestamp(file.stat().st_mtime, tz=utc_now().tzinfo)
                yield file.name, changed


class SealedFile(Protocol):
    """A file that is being encrypted."""

    def write(self, data: bytes, /) -> int:
        """Encrypt the next piece."""
        ...

    def finish(self, name: str) -> None:
        """Write the end. Only a reader that gives the same name can open the file."""
        ...


class Cipher(Protocol):
    """Encrypts content on its way to the disk. `security` provides one (E20.2).

    A digest is always that of the readable content. It is also the name that ties the content to its place, so
    that a file in the place of another one is refused when it is opened.

    Job processes read and write files too, so a cipher has to be an object that `pickle` can copy.
    """

    def writer(self, target: BinaryIO) -> SealedFile:
        """Encrypt what is written, into `target`."""
        ...

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        """Return a file that can be read from any place. Closing it closes `source`."""
        ...


_cipher: Cipher | None = None


def use_cipher(cipher: Cipher | None) -> None:
    """Encrypt every file from now on. `security` calls this when it starts."""
    global _cipher
    _cipher = cipher


def cipher() -> Cipher | None:
    """Return what encrypts the files, for a job process."""
    return _cipher


# --- The store of the open workspace ------------------------------------------------------------------------


@dataclass
class _State:
    store: Store
    incoming: Path
    lock: threading.Lock = field(default_factory=threading.Lock)
    readers: Counter[str] = field(default_factory=Counter)

    def hold(self, digest: str) -> None:
        """Keep the clean-up away from a file."""
        with self.lock:
            self.readers[digest] += 1

    def let_go(self, digest: str) -> None:
        with self.lock:
            self.readers[digest] -= 1
            if self.readers[digest] <= 0:
                del self.readers[digest]


_state: _State | None = None


def open_store(store: Store, incoming: Path) -> None:
    """Use this store. The host calls it when a workspace opens. `incoming` is for files that are not finished."""
    global _state, _cipher
    _cipher = None  # It belongs to a workspace. `security` brings the one of this workspace.
    incoming.mkdir(parents=True, exist_ok=True)
    _state = _State(store, incoming)


def close_store() -> None:
    """Forget the store. The host calls this when a workspace closes."""
    global _state
    _state = None


def _here() -> _State:
    if _state is None:
        db.current()  # says why no workspace is open
        raise AssertionError("a workspace is open without a file store")
    return _state


def put(stream: BinaryIO, kind: str, *, size: int | None = None) -> str:
    """Store the rest of a stream and return its digest. The same content is stored once.

    `kind` groups files in the space report: `documents`, `datasets`, `checkpoints`, `weights`, or another word.
    Give the `size` when you know it, and a file that does not fit is refused before anything is written.
    """
    if not _KIND.fullmatch(kind):
        raise ValueError(f"`{kind}` is not a kind: use lower-case letters, such as `documents`")
    here = _here()
    part = here.incoming / f"{new_id()}.part"
    if size is not None:
        disks.need_space(here.incoming, size + disks.NEEDED_FREE)
    written = 0
    try:
        digest = hashlib.sha256()
        with part.open("xb") as raw:
            sealed = _cipher.writer(raw) if _cipher else None
            target = sealed or raw
            while block := stream.read(BLOCK):
                digest.update(block)
                target.write(block)
                written += len(block)
            if sealed:
                sealed.finish(digest.hexdigest())
            raw.flush()
            disks.sync(raw)
        return _finish(part, digest.hexdigest(), kind, written)
    except OSError as error:
        if disks.is_full(error):
            disks.remove(part)
            raise disks.DiskFullError(here.incoming, size or written + disks.NEEDED_FREE) from error
        raise
    finally:
        disks.remove(part)


def put_file(file: Path, kind: str) -> str:
    """Store a copy of a file on this computer, and return its digest."""
    with file.open("rb") as stream:
        return put(stream, kind, size=file.stat().st_size)


@in_engine
def _finish(part: Path, digest: str, kind: str, size: int) -> str:
    """Move a finished file to its place, then write it down."""
    here = _here()
    stored = part.stat().st_size
    here.hold(digest)  # so that no clean-up removes it between the two steps
    try:
        with db.read_session() as session:
            row = session.get(FileRow, digest)
        damaged = row is not None and row.state != FileState.OK
        if damaged or here.store.size(digest) != stored:
            here.store.add(part, digest)
        now = utc_now()
        with db.session() as session:
            row = session.get(FileRow, digest)
            if row is None:
                row = FileRow(digest=digest, kind=kind, size=size, stored_at=now, unused_since=now)
                session.add(row)
            row.state = FileState.OK
            if row.unused_since is not None:
                row.unused_since = now  # the waiting period starts again
    finally:
        here.let_go(digest)
    return digest


def open(digest: str) -> BinaryIO:
    """Open a stored file for reading, from any place. A clean-up leaves it alone while it is open."""
    here = _here()
    _check_digest(digest)
    here.hold(digest)
    try:
        raw = here.store.open(digest)
        source = _cipher.reader(raw, digest) if _cipher else raw
    except BaseException as error:
        here.let_go(digest)
        if isinstance(error, FileNotFoundError):
            _note_state(digest, FileState.MISSING)
            raise FileMissingError(digest, users(digest)) from None
        raise
    watched = _Watched(source, lambda: here.let_go(digest))
    return cast(BinaryIO, io.BufferedReader(watched, BLOCK))


class _Watched(io.RawIOBase):
    """Passes everything on, and tells when it is closed."""

    def __init__(self, source: BinaryIO, on_close: Callable[[], None]) -> None:
        self._source = source
        self._on_close = on_close

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]
        block = self._source.read(len(buffer))
        buffer[: len(block)] = block
        return len(block)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._source.seek(offset, whence)

    def tell(self) -> int:
        return self._source.tell()

    def close(self) -> None:
        if not self.closed:
            super().close()
            self._source.close()
            self._on_close()


def exists(digest: str) -> bool:
    """Say whether the file is there. This does not read its content."""
    _check_digest(digest)
    return _here().store.size(digest) is not None


def check(digest: str) -> FileState:
    """Read the whole file and compare it with its digest."""
    _check_digest(digest)
    try:
        content = hashlib.sha256()
        with open(digest) as file:
            while block := file.read(BLOCK):
                content.update(block)
        same = content.hexdigest() == digest
    except FileMissingError:
        return FileState.MISSING
    except (OSError, ValueError):  # a disk error, or a cipher that refuses the content
        log.exception("The file %s could not be read", _short(digest))
        same = False
    found = FileState.OK if same else FileState.CHANGED
    _note_state(digest, found)
    return found


def verify(digest: str) -> None:
    """Raise when the content on the disk is gone or was changed. The error names every object that uses it."""
    found = check(digest)
    if found is FileState.MISSING:
        raise FileMissingError(digest, users(digest))
    if found is FileState.CHANGED:
        raise FileChangedError(digest, users(digest))


@in_engine
def _note_state(digest: str, found: FileState) -> None:
    with db.read_session() as session:
        row = session.get(FileRow, digest)
    if row is not None and row.state != found:
        with db.session() as session:
            session.execute(sa.update(FileRow).where(FileRow.digest == digest).values(state=found))


def _check_digest(digest: str) -> None:
    if not _DIGEST.fullmatch(digest):
        raise InvalidError(
            "This is not the digest of a file.",
            next_step="Use the digest exactly as the app shows it.",
            code="core.bad_digest",
        )


# --- Who uses a file --------------------------------------------------------------------------------------------


@in_engine
def use(
    digest: str, object_type: str, object_id: str, *, label: str, file_name: str | None = None
) -> None:
    """Keep a file for as long as this object needs it. Saying so twice changes the label only."""
    with db.session() as session:
        row = session.get(FileRow, digest)
        if row is None:
            raise FileMissingError(digest)
        row.unused_since = None
        session.merge(
            FileUseRow(
                digest=digest,
                object_type=object_type,
                object_id=object_id,
                label=label,
                file_name=file_name,
                since=utc_now(),
            )
        )


@in_engine
def release(object_type: str, object_id: str, digest: str | None = None) -> None:
    """Let go of one file, or of all files of this object."""
    mine = sa.and_(FileUseRow.object_type == object_type, FileUseRow.object_id == object_id)
    if digest is not None:
        mine = sa.and_(mine, FileUseRow.digest == digest)
    with db.session() as session:
        digests = list(session.scalars(sa.select(FileUseRow.digest).where(mine)))
        session.execute(sa.delete(FileUseRow).where(mine))
        still_used = sa.exists().where(FileUseRow.digest == FileRow.digest)
        for start in range(0, len(digests), 500):
            session.execute(
                sa.update(FileRow)
                .where(FileRow.digest.in_(digests[start : start + 500]), ~still_used)
                .values(unused_since=utc_now())
                .execution_options(synchronize_session=False)
            )


@in_engine
def users(digest: str) -> tuple[FileUse, ...]:
    """Return every object that uses a file."""
    query = sa.select(FileUseRow).where(FileUseRow.digest == digest).order_by(FileUseRow.since)
    with db.read_session() as session:
        return tuple(_to_use(row) for row in session.scalars(query))


@in_engine
def get(digest: str) -> StoredFile:
    """Return what the store knows about a file. Raises `FileMissingError`."""
    with db.read_session() as session:
        row = session.get(FileRow, digest)
    if row is None:
        raise FileMissingError(digest)
    return _to_file(row, users(digest))


def _to_use(row: FileUseRow) -> FileUse:
    return FileUse(row.object_type, row.object_id, row.label, row.file_name)


def _to_file(row: FileRow, uses: tuple[FileUse, ...]) -> StoredFile:
    return StoredFile(row.digest, row.kind, row.size, row.stored_at, FileState(row.state), uses)


# --- Looking after the store --------------------------------------------------------------------------------------


@in_engine
def delete(digest: str) -> None:
    """Remove a file at once. Raises `FileInUseError` while an object uses it."""
    here = _here()
    with db.session() as session:
        if uses := users(digest):
            raise FileInUseError(digest, uses)
        session.execute(sa.delete(FileRow).where(FileRow.digest == digest))
        here.store.delete(digest)


@in_engine
def clean_up(*, now: datetime | None = None) -> CleanUp:
    """Remove files that nothing has used for `KEEP_UNUSED`."""
    here = _here()
    before = (now or utc_now()) - KEEP_UNUSED
    with db.read_session() as session:
        old = list(session.scalars(sa.select(FileRow.digest).where(FileRow.unused_since < before)))
        known = set(session.scalars(sa.select(FileRow.digest)))
    # Content without a record is left over from a crash between the two steps of `put`.
    old += [
        digest for digest, added in here.store.listed() if digest not in known and added < before
    ]
    files = size = kept_open = 0
    for digest in old:
        freed = _remove_unused(here, digest, before)
        if freed is None:
            kept_open += 1
        else:
            files += 1
            size += freed
    if files:
        log.info("Removed %d unused files, %s", files, disks.size_text(size))
    return CleanUp(files, size, kept_open)


def _remove_unused(here: _State, digest: str, before: datetime) -> int | None:
    """Remove one file and return its size, or None when it has to stay."""
    # The order is always first the database, then the lock, so that two threads never wait for each other.
    with db.session() as session, here.lock:
        row = session.get(FileRow, digest)
        used_again = row is not None and (row.unused_since is None or row.unused_since >= before)
        if used_again or here.readers[digest] > 0:
            return None
        size = here.store.size(digest) or 0
        try:
            here.store.delete(digest)
        except OSError:  # Windows does not delete a file that another program reads
            log.info("The unused file %s is open elsewhere and stays for now", _short(digest))
            return None
        if row is not None:
            session.delete(row)
        return size


@in_engine
def look_for_missing() -> int:
    """Note which files are gone, for example because somebody deleted them by hand. Returns how many."""
    here = _here()
    with db.read_session() as session:
        found = session.execute(sa.select(FileRow.digest, FileRow.state))
        states = {digest: state for digest, state in found}
    present = {digest for digest, _ in here.store.listed()}
    missing = 0
    for digest, state in states.items():
        if digest not in present:
            missing += 1
            if state != FileState.MISSING:
                _note_state(digest, FileState.MISSING)
        elif state == FileState.MISSING:
            check(digest)  # it is back, so look whether it is the right one
    return missing


@in_engine
def problems(limit: int = 200) -> list[StoredFile]:
    """Return the files that are missing or changed and that something uses, with those objects."""
    used = sa.exists().where(FileUseRow.digest == FileRow.digest)
    query = sa.select(FileRow).where(FileRow.state != FileState.OK, used).limit(limit)
    with db.read_session() as session:
        rows = list(session.scalars(query))
    return [_to_file(row, users(row.digest)) for row in rows]


@in_engine
def space() -> list[Space]:
    """Return how much space each kind of file takes, the largest first."""
    unused = sa.case((FileRow.unused_since.is_not(None), FileRow.size), else_=0)
    query = (
        sa.select(FileRow.kind, sa.func.count(), sa.func.sum(FileRow.size), sa.func.sum(unused))
        .group_by(FileRow.kind)
        .order_by(sa.func.sum(FileRow.size).desc())
    )
    with db.read_session() as session:
        return [
            Space(kind, files, int(size), int(free))
            for kind, files, size, free in session.execute(query)
        ]
