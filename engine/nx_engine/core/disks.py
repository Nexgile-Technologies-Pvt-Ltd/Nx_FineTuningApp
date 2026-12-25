"""Questions about the disk: is there space, is the folder safe for a database, and is a file locked."""

from __future__ import annotations

import ctypes
import errno
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PurePath
from typing import BinaryIO

import psutil

from .errors import StorageError

NEEDED_FREE = 200 * 1024 * 1024
"""Free space below which the app asks the user to make room (proposed)."""

# File systems whose files live on another computer. SQLite's WAL mode needs shared memory between all users of
# the database, and that only works on one computer: https://www.sqlite.org/wal.html
_NETWORK = re.compile(
    r"^(nfs\d?|cifs|smb\w*|afpfs|webdav|davfs2?|9p|drvfs|ceph|glusterfs|lustre|gpfs|beegfs|ncpfs|afs"
    r"|fuse\.(sshfs|rclone|gvfsd-fuse|s3fs|glusterfs|davfs2?|ceph|onedriver|google-drive-ocamlfuse))$",
    re.IGNORECASE,
)

# Folders that a sync program copies while the database writes to them.
_SYNCED = re.compile(
    r"^(OneDrive( - .+)?|Dropbox( \(.+\))?|Google Drive|GoogleDrive-.+|iCloudDrive|iCloud Drive|Mobile Documents"
    r"|CloudStorage|Nextcloud|ownCloud|Box Sync|pCloud Drive|Syncthing)$",
    re.IGNORECASE,
)
_LOCKED_BY_WINDOWS = {5, 32, 33}  # access denied, sharing violation, lock violation
_DRIVE_REMOTE = 4


class DiskFullError(StorageError):
    """There is no room left."""

    code = "core.disk_full"
    title = "The disk is full"

    def __init__(self, folder: Path, needed: int = NEEDED_FREE) -> None:
        free = free_bytes(folder)
        super().__init__(
            f"The disk that holds {folder} is full: {size_text(free)} are free, and {size_text(needed)} are needed. "
            "Nothing was lost, but this step was not saved.",
            next_step=f"Free at least {size_text(max(needed - free, 0) or needed)}, then try again.",
        )
        self.needed = needed
        self.free = free


class UnsafeFolderError(StorageError):
    """A database would be damaged in this folder."""

    code = "core.unsafe_folder"
    status = 409
    title = "This folder cannot hold a workspace"

    def __init__(self, folder: Path, reason: str) -> None:
        super().__init__(
            f"{folder} is {reason}. A workspace there can be damaged while the app writes to it.",
            next_step="Move the workspace to a folder on this computer's own disk.",
        )


def free_bytes(folder: Path) -> int:
    """Return the free space on the disk of a folder, which does not have to exist yet."""
    return psutil.disk_usage(str(_existing(folder))).free


def need_space(folder: Path, needed: int) -> None:
    """Raise `DiskFullError` when this many bytes do not fit."""
    if free_bytes(folder) < needed:
        raise DiskFullError(folder, needed)


def is_full(error: BaseException) -> bool:
    """Say whether an error of the operating system means that the disk, or the user's share of it, is full."""
    if not isinstance(error, OSError):
        return False
    windows = getattr(error, "winerror", None) in (39, 112)
    return windows or error.errno in (errno.ENOSPC, errno.EDQUOT)


def size_text(size: float) -> str:
    """Return a size as people read it, such as `1.4 GB`."""
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1000:
            return f"{size:.0f} {unit}" if unit in ("bytes", "KB", "MB") else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} TB"


def check_folder(folder: Path) -> None:
    """Raise `UnsafeFolderError` when a sync program or another computer looks after this folder."""
    if reason := why_unsafe(folder):
        raise UnsafeFolderError(folder, reason)


def why_unsafe(folder: Path) -> str | None:
    """Return why a database is not safe in this folder, or None."""
    place = _existing(folder).resolve()
    if _on_network(place):
        return "on a network drive"
    if name := synced_part(PurePath(place, *folder.parts[len(_existing(folder).parts) :])):
        return f"inside “{name}”, which is kept in sync with other computers"
    return None


def synced_part(folder: PurePath) -> str | None:
    """Return the part of a path that belongs to a sync program, by its usual name."""
    if found := next((part for part in folder.parts if _SYNCED.match(part)), None):
        return found
    # OneDrive can have any name. Windows programs find it through these variables.
    for name in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        root = os.environ.get(name)
        if root and folder.is_relative_to(root):
            return PurePath(root).name
    return None


def check_writable(folder: Path) -> None:
    """Raise a `StorageError` when the app may not write to this folder, or to its parent when it does not exist."""
    place = _existing(folder)
    try:
        with tempfile.TemporaryFile(dir=place):
            pass
    except OSError as error:
        if is_full(error):
            raise DiskFullError(folder) from error
        raise StorageError(
            f"The app may not write to {place}.",
            next_step="Choose another folder, or ask your administrator for access.",
            code="core.folder_read_only",
        ) from error


def _on_network(folder: Path) -> bool:
    if sys.platform == "win32":
        text = str(folder)
        if text.startswith("\\\\") and not text.startswith(("\\\\?\\", "\\\\.\\")):
            return True
        if text.upper().startswith("\\\\?\\UNC\\"):
            return True
        return bool(ctypes.windll.kernel32.GetDriveTypeW(folder.anchor) == _DRIVE_REMOTE)
    return _NETWORK.match(file_system(folder)) is not None


def file_system(folder: Path) -> str:
    """Return the type of the file system that holds a folder, such as `ext4` or `apfs`."""
    best, found = -1, ""
    for part in psutil.disk_partitions(all=True):
        root = Path(part.mountpoint)
        # The last of two mounts on one place hides the first.
        if folder.is_relative_to(root) and len(root.parts) >= best:
            best, found = len(root.parts), part.fstype
    return found


def _existing(folder: Path) -> Path:
    folder = folder.absolute()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return folder


def patiently[Result](action: Callable[[], Result], *, seconds: float = 10) -> Result:
    """Do something with a file, and try again while another program holds it.

    Antivirus and search programs on Windows open new files for a moment. A rename or delete in that moment fails.
    """
    deadline = time.monotonic() + seconds
    pause = 0.02
    while True:
        try:
            return action()
        except OSError as error:
            if getattr(error, "winerror", None) not in _LOCKED_BY_WINDOWS:
                raise
            if time.monotonic() > deadline:
                raise
        time.sleep(pause)
        pause = min(pause * 2, 0.5)


def replace(source: Path, target: Path) -> None:
    """Rename a file over another one, so that readers see the old or the new one and never a part."""
    patiently(lambda: os.replace(source, target))
    sync_folder(target.parent)


def remove(file: Path) -> None:
    """Delete a file. It is fine when it is already gone."""
    patiently(lambda: file.unlink(missing_ok=True))


def sync(opened: BinaryIO) -> None:
    """Wait until what was written to an open file is on the disk itself."""
    os.fsync(opened.fileno())


def sync_file(file: Path) -> None:
    """Wait until the content of a file is on the disk itself."""
    with file.open("rb+") as opened:
        sync(opened)


def sync_folder(folder: Path) -> None:
    """Wait until new names in a folder are on the disk itself. Windows does this without being asked."""
    if sys.platform == "win32":
        return
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def write_safely(file: Path, content: bytes) -> None:
    """Replace a small file in one step. After a power cut it holds the old or the new content."""
    new = file.with_name(f"{file.name}.{os.getpid()}.new")
    try:
        with new.open("wb") as opened:
            opened.write(content)
            opened.flush()
            os.fsync(opened.fileno())
        replace(new, file)
    except OSError as error:
        new.unlink(missing_ok=True)
        if is_full(error):
            raise DiskFullError(file.parent) from error
        raise
