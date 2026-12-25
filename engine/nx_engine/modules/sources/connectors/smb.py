r"""A file share of the company, such as ``\\files\claims``, without mounting it first.

This file knows how to walk through a share, what an error of the server means, and how to go on
when the connection breaks. ``smb_share.py`` speaks with the server.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import ClassVar, Protocol

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.archives import is_system_folder, is_system_name
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    ItemChangedError,
    ItemProblemError,
    Place,
    PlaceKind,
    ReadStream,
    Scan,
    SourceItem,
    StoppedError,
    search_key,
)
from nx_engine.modules.sources.connectors.web import TRIES, pause_after
from nx_engine.modules.sources.problems import Problem, ProblemCode

_BLOCK_BYTES = 1024 * 1024
_TRIED_FILES = 3
"""Of the first folder, the check opens so many files until it can read one."""
_INTERRUPTED_FILES = 5
"""When so many files after each other break off, it is not because of the files."""

# https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-fscc/ca28ec38-f155-4768-81d6-4bfeb8586fc9
_OFFLINE = 0x1000
_RECALL_ON_OPEN = 0x40000
_RECALL_ON_DATA_ACCESS = 0x400000
_IN_AN_ARCHIVE = _OFFLINE | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS

# https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-fscc/c8e77b37-3909-4fe6-a4ea-2b9d423b1ee4
_STANDS_FOR_ANOTHER = 0x20000000
"""This bit is set in the tag of a symbolic link and of a mount point. A file that the server
stores in a special way, such as without duplicates, has a tag without it."""
_OTHER_LINKS = frozenset({0x8000000A, 0x80000012, 0x80000014})
"""DFS, DFSR, and the special files of NFS, which can be links."""


class Status(IntEnum):
    """What a server answers. See “NTSTATUS Values” in MS-ERREF:
    https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-erref/596a1078-e883-4972-9bbc-49e60bebca55
    """

    STOPPED_ON_SYMLINK = 0x8000002D
    NO_SUCH_FILE = 0xC000000F
    ACCESS_DENIED = 0xC0000022
    OBJECT_NAME_INVALID = 0xC0000033
    OBJECT_NAME_NOT_FOUND = 0xC0000034
    OBJECT_PATH_NOT_FOUND = 0xC000003A
    SHARING_VIOLATION = 0xC0000043
    FILE_LOCK_CONFLICT = 0xC0000054
    DELETE_PENDING = 0xC0000056
    NO_LOGON_SERVERS = 0xC000005E
    PRIVILEGE_NOT_HELD = 0xC0000061
    WRONG_PASSWORD = 0xC000006A
    LOGON_FAILURE = 0xC000006D
    ACCOUNT_RESTRICTION = 0xC000006E
    INVALID_LOGON_HOURS = 0xC000006F
    INVALID_WORKSTATION = 0xC0000070
    PASSWORD_EXPIRED = 0xC0000071
    ACCOUNT_DISABLED = 0xC0000072
    INSUFFICIENT_RESOURCES = 0xC000009A
    IO_TIMEOUT = 0xC00000B5
    FILE_IS_A_DIRECTORY = 0xC00000BA
    NETWORK_BUSY = 0xC00000BF
    NETWORK_NAME_DELETED = 0xC00000C9
    BAD_NETWORK_NAME = 0xC00000CC
    TOO_MANY_SESSIONS = 0xC00000CE
    REQUEST_NOT_ACCEPTED = 0xC00000D0
    NOT_A_DIRECTORY = 0xC0000103
    FILE_CLOSED = 0xC0000128
    LOGON_TYPE_NOT_GRANTED = 0xC000015B
    ACCOUNT_EXPIRED = 0xC0000193
    USER_SESSION_DELETED = 0xC0000203
    INSUFF_SERVER_RESOURCES = 0xC0000205
    CONNECTION_DISCONNECTED = 0xC000020C
    CONNECTION_RESET = 0xC000020D
    PASSWORD_MUST_CHANGE = 0xC0000224
    NOT_FOUND = 0xC0000225
    ACCOUNT_LOCKED_OUT = 0xC0000234
    PATH_NOT_COVERED = 0xC0000257
    FILE_IS_OFFLINE = 0xC0000267
    NETWORK_SESSION_EXPIRED = 0xC000035C
    NTLM_BLOCKED = 0xC0000418
    SERVER_UNAVAILABLE = 0xC0000466
    FILE_NOT_AVAILABLE = 0xC0000467
    SHARE_UNAVAILABLE = 0xC0000480
    VIRUS_INFECTED = 0xC0000906
    VIRUS_DELETED = 0xC0000907


_CONNECT_AGAIN = frozenset(
    {
        Status.NO_LOGON_SERVERS,
        Status.INSUFFICIENT_RESOURCES,
        Status.IO_TIMEOUT,
        Status.NETWORK_BUSY,
        Status.NETWORK_NAME_DELETED,
        Status.TOO_MANY_SESSIONS,
        Status.REQUEST_NOT_ACCEPTED,
        Status.FILE_CLOSED,
        Status.USER_SESSION_DELETED,
        Status.INSUFF_SERVER_RESOURCES,
        Status.CONNECTION_DISCONNECTED,
        Status.CONNECTION_RESET,
        Status.NETWORK_SESSION_EXPIRED,
        Status.SERVER_UNAVAILABLE,
        Status.FILE_NOT_AVAILABLE,
        Status.SHARE_UNAVAILABLE,
    }
)
"""The server is busy, starts again, or has forgotten the app. A new connection can help."""
_GONE = frozenset(
    {
        Status.NO_SUCH_FILE,
        Status.OBJECT_NAME_NOT_FOUND,
        Status.OBJECT_PATH_NOT_FOUND,
        Status.DELETE_PENDING,
        Status.FILE_IS_A_DIRECTORY,
        Status.NOT_A_DIRECTORY,
        Status.NOT_FOUND,
    }
)
_NOT_ALLOWED = frozenset({Status.ACCESS_DENIED, Status.PRIVILEGE_NOT_HELD})
_LEADS_AWAY = frozenset({Status.STOPPED_ON_SYMLINK, Status.PATH_NOT_COVERED})

_WRONG_KEYS = (
    "The file server does not accept the user or the password.",
    "Open this source, choose Change, and enter both again. Write the user as COMPANY\\name or "
    "as name@company.example.",
)
_NOT_FROM_HERE = (
    "The file server does not let this user sign in from this computer, or not at this time.",
    "Ask your administrator to allow it, or use another user.",
)
_OLD_PASSWORD = (
    "The password of this user is not valid any more.",
    "Set a new password in your company, then open this source, choose Change, and enter it.",
)
_SWITCHED_OFF = (
    "This user is switched off at the file server.",
    "Ask your administrator to switch the user on again, or use another user.",
)
_SIGN_IN: dict[int, tuple[str, str]] = {
    Status.WRONG_PASSWORD: _WRONG_KEYS,
    Status.LOGON_FAILURE: _WRONG_KEYS,
    Status.PASSWORD_EXPIRED: _OLD_PASSWORD,
    Status.PASSWORD_MUST_CHANGE: _OLD_PASSWORD,
    Status.ACCOUNT_DISABLED: _SWITCHED_OFF,
    Status.ACCOUNT_EXPIRED: _SWITCHED_OFF,
    Status.ACCOUNT_RESTRICTION: _NOT_FROM_HERE,
    Status.INVALID_LOGON_HOURS: _NOT_FROM_HERE,
    Status.INVALID_WORKSTATION: _NOT_FROM_HERE,
    Status.LOGON_TYPE_NOT_GRANTED: _NOT_FROM_HERE,
    Status.ACCOUNT_LOCKED_OUT: (
        "The file server has locked this user, because of too many wrong passwords.",
        "Ask your administrator to unlock the user. Check the password here before you sync.",
    ),
}


class RefusedError(Exception):
    """The server answered, and the answer is no."""

    def __init__(self, status: int) -> None:
        super().__init__(f"0x{status:08X}")
        self.status = status


class LineBrokenError(Exception):
    """The connection broke, or the server does not answer any more."""


class NeverSpokeError(LineBrokenError):
    """The server let the app connect, and then ended the connection without a word."""


@dataclass(frozen=True, slots=True)
class Entry:
    """A file or a folder, as the server describes it."""

    name: str
    is_folder: bool
    size: int
    written_at: datetime | None
    created_at: datetime | None = None
    attributes: int = 0
    tag: int = 0
    """Set for links, and for files that the server stores in a special way."""
    number: int = 0
    """The server's own number of this file, or 0 when it has none."""


class OpenFile(Protocol):
    @property
    def entry(self) -> Entry: ...

    def read(self, offset: int, size: int) -> bytes:
        """Can give less than ``size``, and nothing only at the end of the file."""
        ...

    def close(self) -> Entry:
        """The file as it is now."""
        ...


class Share(Protocol):
    """One connection to a share. Each call can raise ``RefusedError`` or ``LineBrokenError``.

    A path has ``/`` between its parts, and the share itself is ``""``.
    """

    def entries(self, folder: str) -> Sequence[Entry]: ...

    def open(self, path: str, *, to_read: bool) -> OpenFile:
        """Without ``to_read`` only to ask how the file is now."""
        ...

    def close(self) -> None: ...


class SmbConnector:
    """Lists and reads a share, or one folder of it. It asks for reading and nothing else."""

    kind: ClassVar[str] = "smb"

    def __init__(
        self, access: Access, connect: Callable[[], Share], *, name: str, folder: str = ""
    ) -> None:
        r"""``name`` is the share as people write it, such as ``\\files\claims``."""
        self._access = access
        self._line = Line(access, connect, name)
        self._name = name
        self._folder = folder
        self._interrupted = 0

    def check(self) -> None:
        """Lists the first folder, and opens a few files of it. Windows can give the right to see
        the names without the right to read, and it is better to hear that once than each time."""
        first = [
            item
            for entry in _names(self._first_folder())
            if (item := _describe(entry, "")) is not None
        ]
        files = [item for item in first if item.problem is None]
        tried = sorted({0, len(files) // 2, len(files) - 1})[:_TRIED_FILES] if files else []
        refused = 0
        for number in tried:
            try:
                with self.open_item(files[number]):
                    return
            except ItemProblemError as error:
                refused += error.problem.code is ProblemCode.NO_PERMISSION
            except ItemChangedError:
                return
        if refused and refused == len(tried):
            raise ConnectionProblemError(
                f"This user may see the names of the files in {self._where()}, but not read them.",
                "Ask your administrator to let this user read the files.",
                code="not_allowed",
            )

    def list_items(self) -> Iterator[SourceItem]:
        # A link is never followed. Some servers follow links themselves and show the folder that
        # a link leads to as a real one. So a folder that is inside itself is not opened again.
        found = 0
        waiting: list[tuple[str, frozenset[object]]] = [("", frozenset())]
        while waiting:
            folder, above = waiting.pop()
            entries = self._first_folder() if not folder else self._entries(folder)
            if isinstance(entries, Problem):
                yield SourceItem(id=folder, path=folder, problem=entries)
                continue
            above |= {_identity(entry) for entry in entries if entry.name == "."}
            folders: list[tuple[str, frozenset[object]]] = []
            for entry in _names(entries):
                item = _describe(entry, folder)
                if item is not None:
                    found += 1
                    yield item
                    continue
                path = _join(folder, entry.name)
                if entry.number and _identity(entry) in above:
                    yield SourceItem(id=path, path=path, problem=problems.link_inside(entry.name))
                else:
                    folders.append((path, above | {_identity(entry)}))
            self._access.found(found)
            waiting.extend(reversed(folders))

    def list_changes(self, marker: str | None) -> Scan:
        """Looking at names, sizes and dates is quick, so this always lists everything."""
        return Scan(self.list_items(), full=True)

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        def ask(share: Share) -> Entry:
            file = share.open(self._path(item), to_read=False)
            try:
                return file.entry
            finally:
                file.close()

        try:
            entry = self._line.do(ask)
        except RefusedError as error:
            if error.status in _GONE:
                return None
            raise ItemProblemError(_problem_for(error.status)) from error
        except WorkBreaksError as error:
            raise ItemProblemError(problems.interrupted()) from error
        folder = item.path.rpartition("/")[0]
        return _describe(entry, folder)

    @contextmanager
    def open_item(self, item: SourceItem) -> Iterator[ReadStream]:
        content = _Content(self._line, self._path(item), item)
        try:
            content.start()
            yield content
            content.finish()
            self._interrupted = 0
        except RefusedError as error:
            raise ItemProblemError(_problem_for(error.status)) from error
        except WorkBreaksError as error:
            self._interrupted += 1
            if self._interrupted >= _INTERRUPTED_FILES:
                raise self._line.no_answer() from error
            raise ItemProblemError(problems.interrupted()) from error
        finally:
            content.leave()

    def list_places(self, inside: str | None, search: str = "") -> Sequence[Place]:
        """The share, and then the folders in it."""
        if inside is None:
            return [self._start()]
        folder = inside.strip("/")
        try:
            entries = self._list(folder)
        except RefusedError as error:
            raise self._cannot_open(folder, error.status) from error
        wanted = search_key(search)
        return [
            Place(
                id=_join(folder, entry.name),
                kind=PlaceKind.FOLDER,
                name=entry.name,
                settings={"folder": _join(folder, entry.name)},
            )
            for entry in _names(entries)
            if _describe(entry, folder) is None and wanted in search_key(entry.name)
        ]

    def close(self) -> None:
        self._line.close()

    # Inside

    def _start(self) -> Place:
        """The whole share, or the folder that is already chosen when the user may only see
        that one."""
        folder = ""
        try:
            self._list("")
        except RefusedError as error:
            if not self._folder or error.status not in _NOT_ALLOWED:
                raise self._cannot_open("", error.status) from error
            folder = self._folder
        return Place(
            id=f"{folder}/",
            kind=PlaceKind.FOLDER if folder else PlaceKind.SHARE,
            name=folder or self._name.rpartition("\\")[2],
            settings={"folder": folder},
        )

    def _path(self, item: SourceItem) -> str:
        return _join(self._folder, item.id)

    def _where(self, folder: str = "") -> str:
        return "“" + "\\".join([self._name, *folder.split("/")]).rstrip("\\") + "”"

    def _first_folder(self) -> Sequence[Entry]:
        try:
            return self._list(self._folder)
        except RefusedError as error:
            raise self._cannot_open(self._folder, error.status) from error

    def _entries(self, folder: str) -> Sequence[Entry] | Problem:
        """What is in a folder below the first one, or why the app cannot know."""
        path = _join(self._folder, folder)
        try:
            return self._list(path)
        except RefusedError as error:
            if error.status in _GONE:
                return ()
            if error.status in _NOT_ALLOWED:
                return problems.no_permission("open this folder")
            if error.status in _LEADS_AWAY:
                return problems.link_not_followed()
            # Without this folder, all files in it would look deleted.
            raise self._cannot_open(path, error.status) from error

    def _list(self, folder: str) -> list[Entry]:
        """In the order of their names. With “.”, which is the folder itself."""
        try:
            found = self._line.do(lambda share: share.entries(folder))
        except WorkBreaksError as error:
            raise self._line.no_answer() from error
        return sorted(found, key=lambda entry: entry.name)

    def _cannot_open(self, folder: str, status: int) -> ConnectionProblemError:
        where = self._where(folder)
        if status in _GONE:
            return ConnectionProblemError(
                f"The folder {where} does not exist.",
                "Open the source and choose the folder again.",
                code="place_not_found",
            )
        if status in _NOT_ALLOWED:
            return ConnectionProblemError(
                f"This user may not open {where}.",
                "Ask your administrator to let this user read the folder.",
                code="not_allowed",
            )
        if status in _LEADS_AWAY:
            return ConnectionProblemError(
                f"{where} is a link to another place, and the app does not follow it.",
                "Enter the address of the place that it leads to.",
                code="place_not_found",
            )
        return ConnectionProblemError(
            f"The file server cannot list {where}. It reports the error 0x{status:08X}.",
            "Ask your administrator to look at this folder. Files that were already read are kept.",
            code="answer_not_understood",
        )


class WorkBreaksError(Exception):
    """The server answers again each time, and breaks off again at the same piece of work."""


class Line:
    """The connection to a share. When it breaks, a new one takes its place."""

    def __init__(self, access: Access, connect: Callable[[], Share], name: str) -> None:
        self._access = access
        self._connect = connect
        self._name = name
        self._share: Share | None = None

    def do[T](self, work: Callable[[Share], T]) -> T:
        """Repeats the whole ``work`` with a new connection when the old one breaks, and waits
        1, 2, 4 … seconds before."""
        failures = 0
        while True:
            self._access.stop_if_asked()
            is_connected = False
            try:
                share = self._open()
                is_connected = True
                return work(share)
            except RefusedError as error:
                if error.status not in _CONNECT_AGAIN:
                    raise
                broken: Exception = error
            except LineBrokenError as error:
                broken = error
            self.close()
            failures += 1
            if failures >= TRIES:
                if is_connected:
                    raise WorkBreaksError from broken
                raise self.no_answer(broken) from broken
            self._access.wait(pause_after(failures))

    def close(self) -> None:
        share, self._share = self._share, None
        if share is not None:
            share.close()

    def no_answer(self, broken: Exception | None = None) -> ConnectionProblemError:
        if isinstance(broken, NeverSpokeError):
            return ConnectionProblemError(
                f"The computer of {self._name} ends the connection before the sign-in.",
                "Ask your administrator whether it is a file server with SMB 2 or newer. The app "
                "does not use the old SMB 1, because it is not secure.",
                code="no_answer",
            )
        return ConnectionProblemError(
            f"The file server of {self._name} does not answer.",
            "Check the address, and whether this computer is in the network of your company. "
            "Files that were already read are kept.",
            code="no_answer",
        )

    def _open(self) -> Share:
        if self._share is None:
            try:
                self._share = self._connect()
            except RefusedError as error:
                if error.status in _CONNECT_AGAIN:
                    raise
                # Never tried again by itself. Many companies lock a user after a few tries.
                raise self._not_connected(error.status) from error
        return self._share

    def _not_connected(self, status: int) -> ConnectionProblemError:
        if status in _SIGN_IN:
            return ConnectionProblemError(*_SIGN_IN[Status(status)], code="keys_not_valid")
        if status == Status.NTLM_BLOCKED:
            return no_common_sign_in()
        if status in {Status.BAD_NETWORK_NAME, *_GONE}:
            return ConnectionProblemError(
                f"The file server has no share {self._name}.",
                "Check the address. It has the form \\\\server\\share.",
                code="place_not_found",
            )
        if status in _NOT_ALLOWED:
            return ConnectionProblemError(
                f"This user may not open the share {self._name}.",
                "Ask your administrator to let this user read the share.",
                code="not_allowed",
            )
        return ConnectionProblemError(
            f"The file server refused the connection to {self._name}. It reports the error "
            f"0x{status:08X}.",
            "Ask your administrator what this error means there.",
        )


def no_common_sign_in() -> ConnectionProblemError:
    return ConnectionProblemError(
        "The file server and this app have no way to sign in that both know. It may only accept "
        "Kerberos.",
        "Open the share in the file manager of this computer. Then add it here as “Folder on this "
        "computer”.",
        code="sign_in_not_possible",
    )


class _Content:
    """The content of one file. After a break it goes on where it was, if the file is the same."""

    def __init__(self, line: Line, path: str, item: SourceItem) -> None:
        self._line = line
        self._path = path
        self._item = item
        self._version = item.version
        self._share: Share | None = None
        self._file: OpenFile | None = None
        self._offset = 0
        self._left = b""

    def start(self) -> None:
        self._line.do(self._open)

    def read(self, size: int = -1, /) -> bytes:
        parts = [self._left]
        have = len(self._left)
        while size < 0 or have < size:
            block = self._line.do(self._next)
            if not block:
                break
            self._offset += len(block)
            parts.append(block)
            have += len(block)
        whole = b"".join(parts)
        if size < 0:
            self._left = b""
            return whole
        self._left = whole[size:]
        return whole[:size]

    def finish(self) -> None:
        def ask(share: Share) -> Entry:
            file, self._file = self._open(share), None
            return file.close()

        self._compare(self._line.do(ask))

    def leave(self) -> None:
        """After an error the file can still be open. The end of the connection closes it too."""
        file, self._file = self._file, None
        if file is not None:
            with suppress(RefusedError, LineBrokenError, StoppedError):
                file.close()

    def _next(self, share: Share) -> bytes:
        file = self._open(share)
        if self._offset >= file.entry.size:
            return b""
        return file.read(self._offset, _BLOCK_BYTES)

    def _open(self, share: Share) -> OpenFile:
        if self._file is None or self._share is not share:
            self._file = None  # Its connection is gone, and with it the open file.
            file = share.open(self._path, to_read=True)
            self._share, self._file = share, file
            self._compare(file.entry)
        return self._file

    def _compare(self, entry: Entry) -> None:
        version = _version(entry)
        if self._version is None:
            self._version = version
        if version != self._version:
            raise ItemChangedError(self._item.path)


def _names(entries: Sequence[Entry]) -> Iterator[Entry]:
    return (entry for entry in entries if entry.name not in ("", ".", ".."))


def _identity(entry: Entry) -> object:
    """Two disks behind one share can use the same number, and hardly the same time too."""
    return entry.number, entry.created_at


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _version(entry: Entry) -> str | None:
    if entry.written_at is None:
        return None
    return f"{entry.size}-{entry.written_at.isoformat()}"


def _describe(entry: Entry, folder: str) -> SourceItem | None:
    """``None`` for a folder that has to be opened."""
    path = _join(folder, entry.name)
    problem = _problem_of(entry)
    if problem is None and entry.is_folder:
        return None
    if entry.is_folder or (problem and problem.code is ProblemCode.LINK_OUTSIDE):
        return SourceItem(id=_storable(path), path=_storable(path), problem=problem)
    return SourceItem(
        id=_storable(path),
        path=_storable(path),
        size=entry.size,
        version=_version(entry),
        created_at=entry.created_at,
        modified_at=entry.written_at,
        problem=problem,
    )


def _problem_of(entry: Entry) -> Problem | None:
    if entry.tag & _STANDS_FOR_ANOTHER or entry.tag in _OTHER_LINKS:
        return problems.link_not_followed()
    if _storable(entry.name) != entry.name or "/" in entry.name or "\\" in entry.name:
        return problems.unusable_name()
    if entry.is_folder:
        return problems.system_file() if is_system_folder(entry.name) else None
    if is_system_name(entry.name):
        return problems.system_file()
    if entry.attributes & _IN_AN_ARCHIVE:
        return problems.archived()
    return problems.empty() if entry.size == 0 else None


def _storable(path: str) -> str:
    """Windows allows names that are not valid text. No database can store those."""
    return path.encode("utf-8", "replace").decode("utf-8")


def _problem_for(status: int) -> Problem:
    if status in _GONE:
        return problems.gone()
    if status in _NOT_ALLOWED:
        return problems.no_permission()
    if status in {Status.SHARING_VIOLATION, Status.FILE_LOCK_CONFLICT}:
        return problems.locked()
    if status in _LEADS_AWAY:
        return problems.link_not_followed()
    if status in {Status.VIRUS_INFECTED, Status.VIRUS_DELETED}:
        return problems.infected()
    if status == Status.FILE_IS_OFFLINE:
        return problems.archived()
    if status == Status.OBJECT_NAME_INVALID:
        return problems.unusable_name()
    return problems.refused_by_source(f"the file server reports the error 0x{status:08X}")
