"""Speaks SMB with a file server, through the library ``smbprotocol``.

It never asks for more than reading, so the server refuses everything else even if there was a
mistake in this file (SRC-7).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from datetime import datetime
from typing import Any

from smbprotocol.connection import Connection  # type: ignore[import-untyped]  # egress: only inside egress.connection()
from smbprotocol.exceptions import (  # type: ignore[import-untyped]
    EndOfFile,
    NoMoreFiles,
    NoSuchFile,
    SMBAuthenticationError,
    SMBException,
    SMBResponseException,
)
from smbprotocol.file_info import FileAttributes, FileInformationClass  # type: ignore[import-untyped]
from smbprotocol.header import Commands, NtStatus  # type: ignore[import-untyped]
from smbprotocol.open import (  # type: ignore[import-untyped]
    CreateDisposition,
    CreateOptions,
    DirectoryAccessMask,
    FilePipePrinterAccessMask,
    ImpersonationLevel,
    Open,
    ShareAccess,
)
from smbprotocol.session import Session  # type: ignore[import-untyped]
from smbprotocol.tree import TreeConnect  # type: ignore[import-untyped]

from nx_engine.contracts.security import EgressPurpose, EgressRefusedError, OpenConnection
from nx_engine.modules.sources.connectors.base import Access, ConnectionProblemError
from nx_engine.modules.sources.connectors.smb import (
    Entry,
    LineBrokenError,
    NeverSpokeError,
    RefusedError,
    no_common_sign_in,
)
from nx_engine.modules.sources.connectors.web import refused

_CONNECT_SECONDS = 20
_ANSWER_SECONDS = 60.0
"""A server that needs longer for one answer counts as gone (proposed)."""
_LOOK_EVERY_SECONDS = 0.5
_CREDIT_BYTES = 64 * 1024
"""A server gives out credits. Each allows so many bytes of one answer."""
_LIST_BYTES = 512 * 1024
_NO_TIME = {1601, 9999}
"""The first and the last year of Windows. Some servers use them for “not known”."""
_SHARE_WITH_ALL = (
    ShareAccess.FILE_SHARE_READ | ShareAccess.FILE_SHARE_WRITE | ShareAccess.FILE_SHARE_DELETE
)
"""Others can go on changing, moving and deleting the file while the app reads it."""

# Both write the names of files into the log, and spnego writes about the sign-in.
for _library in ("smbprotocol", "spnego"):
    logging.getLogger(_library).setLevel(logging.WARNING)


class _PatientConnection(Connection):  # type: ignore[misc]
    """Looks all the time whether somebody ended the work, and does not wait forever."""

    def __init__(self, access: Access, noted: OpenConnection, address: str, port: int) -> None:
        super().__init__(uuid.uuid4(), address, port, require_signing=True)
        self._access = access
        self._noted = noted

    def receive(
        self,
        request: Any,
        wait: bool = True,
        timeout: float | None = None,
        resolve_symlinks: bool = True,
    ) -> Any:
        """In place of the one of the library, which would also follow a link to another file."""
        self._noted.count(sent=len(request.message))
        while True:
            self._wait_for(request)
            with request.response_event_lock:
                self._check_worker_running()
                response = request.response
                status = response["status"].get_value()
                if status == NtStatus.STATUS_PENDING and wait:
                    request.response_event.clear()
                    continue
            self.outstanding_requests.pop(request.message["message_id"].get_value(), None)
            self._noted.count(received=len(response))
            if status not in (NtStatus.STATUS_SUCCESS, NtStatus.STATUS_PENDING):
                raise SMBResponseException(response)
            return response

    def verify_signature(self, header: Any, session_id: int, force: bool = False) -> None:
        """The library calls this for each answer that came without encryption. Before 1.18 it
        believed an answer that was neither signed nor encrypted, so somebody between the app and
        the server could have changed it."""
        session = self.session_table.get(session_id)
        is_early = header["status"].get_value() == NtStatus.STATUS_PENDING
        if session is not None and not force and not is_early:
            request = self.outstanding_requests.get(header["message_id"].get_value())
            asked = request.message["command"].get_value() if request is not None else None
            if session.encrypt_data or header["command"].get_value() != asked:
                raise SMBException("an answer without protection")
            force = asked != Commands.SMB2_SESSION_SETUP
        super().verify_signature(header, session_id, force=force)

    def _wait_for(self, request: Any) -> None:
        until = time.monotonic() + _ANSWER_SECONDS
        while not request.response_event.wait(_LOOK_EVERY_SECONDS):
            self._access.stop_if_asked()
            self._check_worker_running()
            if time.monotonic() > until:
                raise SMBException("no answer in time")


class SmbShare:
    def __init__(self, tree: TreeConnect, stack: ExitStack) -> None:
        """``stack`` closes everything that the connection needs."""
        self._tree = tree
        self._connection: Connection = tree.session.connection
        self._stack = stack

    def entries(self, folder: str) -> Sequence[Entry]:
        with _explained():
            opened = Open(self._tree, _windows(folder))
            opened.create(
                ImpersonationLevel.Impersonation,
                DirectoryAccessMask.FILE_LIST_DIRECTORY | DirectoryAccessMask.FILE_READ_ATTRIBUTES,
                FileAttributes.FILE_ATTRIBUTE_DIRECTORY,
                _SHARE_WITH_ALL,
                CreateDisposition.FILE_OPEN,
                CreateOptions.FILE_DIRECTORY_FILE,
            )
            found: list[Entry] = []
            try:
                while True:
                    try:
                        lines = opened.query_directory(
                            "*",
                            FileInformationClass.FILE_ID_FULL_DIRECTORY_INFORMATION,
                            max_output=self.allowed(
                                _LIST_BYTES, self._connection.max_transact_size
                            ),
                        )
                    except (NoMoreFiles, NoSuchFile):
                        return found
                    found.extend(map(_from_list, lines))
            finally:
                opened.close()

    def open(self, path: str, *, to_read: bool) -> SmbFile:
        access = FilePipePrinterAccessMask.FILE_READ_ATTRIBUTES
        options = 0
        if to_read:
            access |= FilePipePrinterAccessMask.FILE_READ_DATA
            options = CreateOptions.FILE_NON_DIRECTORY_FILE | CreateOptions.FILE_SEQUENTIAL_ONLY
        with _explained():
            opened = Open(self._tree, _windows(path))
            opened.create(
                ImpersonationLevel.Impersonation,
                access,
                FileAttributes.FILE_ATTRIBUTE_NORMAL,
                _SHARE_WITH_ALL,
                CreateDisposition.FILE_OPEN,
                options,
            )
        return SmbFile(self, opened, path.rpartition("/")[2])

    def allowed(self, wanted: int, most: int) -> int:
        """How many bytes one answer may have now."""
        if not self._connection.supports_multi_credit:
            return min(wanted, most, _CREDIT_BYTES)
        window = self._connection.sequence_window
        credits = max(window["high"] - window["low"], 1)
        return min(wanted, most, credits * _CREDIT_BYTES)

    def close(self) -> None:
        self._stack.close()


class SmbFile:
    def __init__(self, share: SmbShare, opened: Open, name: str) -> None:
        self._share = share
        self._opened = opened
        self._name = name

    @property
    def entry(self) -> Entry:
        opened = self._opened
        return Entry(
            name=self._name,
            is_folder=bool(opened.file_attributes & FileAttributes.FILE_ATTRIBUTE_DIRECTORY),
            size=opened.end_of_file,
            written_at=_time(opened.last_write_time),
            created_at=_time(opened.creation_time),
            attributes=opened.file_attributes,
        )

    def read(self, offset: int, size: int) -> bytes:
        with _explained():
            most = self._share.allowed(size, self._opened.connection.max_read_size)
            try:
                return bytes(self._opened.read(offset, most))
            except EndOfFile:
                return b""

    def close(self) -> Entry:
        with _explained():
            self._opened.close(get_attributes=True)
        return self.entry


def connect(
    access: Access,
    *,
    host: str,
    port: int,
    share: str,
    user: str,
    password: Callable[[], str],
    must_encrypt: bool,
) -> SmbShare:
    """Signs in to one share. Encrypts everything when the server can, and signs it otherwise."""
    secret = password()
    address = f"smb://[{host}]:{port}" if ":" in host else f"smb://{host}:{port}"
    with ExitStack() as stack:
        try:
            noted = stack.enter_context(
                access.security.egress.connection(address, EgressPurpose.SOURCE_SYNC)
            )
        except EgressRefusedError as error:
            raise refused(error) from None
        connection = _reach(access, noted, port, stack)
        if must_encrypt and not connection.supports_encryption:
            raise ConnectionProblemError(
                "The file server cannot encrypt the connection. A team server only connects with "
                "encryption."
                if access.is_server
                else "The file server cannot encrypt the connection, and it is on the internet.",
                "Ask your administrator to turn on SMB 3 with encryption."
                if access.is_server
                else "Ask your administrator to turn on SMB 3 with encryption, or to let you "
                "connect through the network of your company.",
                code="not_encrypted",
            )
        session = Session(
            connection,
            user,
            secret,
            require_encryption=bool(connection.supports_encryption),
            hostname_override=host,
        )
        with _explained():
            try:
                session.connect()
            except SMBAuthenticationError:
                raise no_common_sign_in() from None
            except SMBException:
                # The library forgets the number only when the server let the app in as a guest.
                if session.session_id is None:
                    raise _only_a_guest() from None
                raise
            tree = TreeConnect(session, f"\\\\{host}\\{share}")
            tree.connect()
            tree.is_dfs_share = False  # DFS would lead to another server.
        return SmbShare(tree, stack.pop_all())


def _reach(access: Access, noted: OpenConnection, port: int, stack: ExitStack) -> Connection:
    """Connects to the first address that answers, and agrees on the version of SMB."""
    broken: Exception | None = None
    for address in noted.permit.addresses:
        access.stop_if_asked()
        connection = _PatientConnection(access, noted, address, port)
        try:
            connection.connect(timeout=_CONNECT_SECONDS)
        except (SMBException, OSError, ValueError) as error:
            broken = error
            has_answered = connection.transport is not None and connection._t_worker is not None
            connection.disconnect(False)
            if has_answered:
                raise NeverSpokeError(type(error).__name__) from error
        else:
            # The server closes the files and the session itself when the connection ends.
            stack.callback(connection.disconnect, False)
            return connection
    raise LineBrokenError("no address answers") from broken


def _only_a_guest() -> ConnectionProblemError:
    return ConnectionProblemError(
        "The file server does not know this user, and only lets the app in as a guest. That is "
        "not secure, so the app did not go on.",
        "Open this source, choose Change, and enter a user that the file server knows.",
        code="keys_not_valid",
    )


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except SMBResponseException as error:
        raise RefusedError(error.status) from error
    except (SMBException, OSError, ValueError, KeyError) as error:
        raise LineBrokenError(type(error).__name__) from error


def _windows(path: str) -> str:
    return path.replace("/", "\\")


def _from_list(line: Any) -> Entry:
    attributes = line["file_attributes"].get_value()
    is_special = attributes & FileAttributes.FILE_ATTRIBUTE_REPARSE_POINT
    return Entry(
        name=line["file_name"].get_value().decode("utf-16-le", "surrogatepass"),
        is_folder=bool(attributes & FileAttributes.FILE_ATTRIBUTE_DIRECTORY),
        size=line["end_of_file"].get_value(),
        written_at=_time(line["last_write_time"].get_value()),
        created_at=_time(line["creation_time"].get_value()),
        attributes=attributes,
        tag=line["ea_size"].get_value() if is_special else 0,
        number=line["file_id"].get_value(),
    )


def _time(value: datetime) -> datetime | None:
    return None if value.year in _NO_TIME else value
