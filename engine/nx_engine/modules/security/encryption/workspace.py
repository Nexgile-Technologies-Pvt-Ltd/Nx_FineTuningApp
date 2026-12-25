"""Decides whether a workspace can be opened, and with which key.

The rule above all others: when the key is missing, nothing is written. No new key, and no
new empty workspace in the place of the old one.
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Self

from nx_engine.contracts.security import (
    BackupKey,
    EncryptionMissingError,
    FileDamagedError,
    KeyFileDamagedError,
    Secret,
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreUnavailableError,
    SecurityError,
    WorkspaceDamagedError,
    WorkspaceLock,
    WorkspaceLockedError,
    WrongRecoveryKeyError,
)
from nx_engine.core.db import WorkspaceTooNewError
from nx_engine.modules.security.encryption import database, disk, private_folder
from nx_engine.modules.security.encryption.database import Kind
from nx_engine.modules.security.encryption.files import EncryptedWriter, open_file
from nx_engine.modules.security.encryption.keys import (
    LockedKey,
    WorkspaceKey,
    for_project,
    last_group,
    new_recovery_key,
    tidy,
)
from nx_engine.modules.security.secret_store.base import OsStore
from nx_engine.modules.security.secret_store.masking import Masker

_log = logging.getLogger(__name__)

DATABASE = "workspace.db"
KEY_FILE = "workspace-key.json"
FILES = "artifacts"
PRIVATE = Path("temp") / "private"
"""The core empties `temp` as well when it opens the workspace."""
LOCKED_AWAY = ".locked"
_DRAFT = ".new"
_FORMAT = 1


class Files:
    """Implements `nx_engine.contracts.security.WorkspaceFiles`."""

    def __init__(self, key: bytes | Callable[[], bytes], private: Path) -> None:
        """On a team server `key` is a question, because the customer can take the key back at any time."""
        self._key = key
        self._private = private

    def _now(self) -> tuple[bytes, Callable[[], object] | None]:
        return (self._key, None) if isinstance(self._key, bytes) else (self._key(), self._key)

    def __reduce__(self) -> tuple[object, ...]:
        """A job is a process of its own, and gets the key as it is now. When the customer takes the key
        back, `key_service/keeper.py` ends the jobs."""
        return Files, (self._now()[0], self._private)

    def writer(self, target: BinaryIO) -> EncryptedWriter:
        key, still = self._now()
        return EncryptedWriter(target, key=key, still=still)

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        key, still = self._now()
        return open_file(source, key=key, name=name, still=still)

    def private_folder(self) -> private_folder.Folder:
        return private_folder.Folder(self._private)

    def for_project(self, project_id: str) -> Files:
        name = str(uuid.UUID(project_id))  # it becomes the name of a folder
        key, still = self._now()
        ours = (lambda: for_project(self._now()[0], name)) if still else for_project(key, name)
        return Files(ours, self._private / name)

    def lock_away(self, file: Path) -> None:
        """Encrypt a file in its place. Its new name ends with ".locked"."""
        locked = file.with_name(file.name + LOCKED_AWAY)
        draft = file.with_name(locked.name + _DRAFT)
        self._encrypt(file, draft)
        disk.replace(draft, locked)
        file.unlink()

    def lock_folder(self, folder: Path) -> None:
        # A readable file beside its locked one is what a stop in the middle left, so both have
        # the same content, or a worker wrote it afterwards. In both cases the readable one counts.
        for file in _files_in(folder):
            if file.name.endswith(LOCKED_AWAY + _DRAFT):
                file.unlink(missing_ok=True)
            elif not file.name.endswith(LOCKED_AWAY):
                self.lock_away(file)

    def unlock_folder(self, folder: Path) -> None:
        for locked in _files_in(folder):
            if not locked.name.endswith(LOCKED_AWAY):
                continue
            file = locked.with_name(locked.name.removesuffix(LOCKED_AWAY))
            draft = locked.with_name(locked.name + _DRAFT)
            try:
                with self.reader(locked.open("rb"), file.name) as source, draft.open("wb") as plain:
                    shutil.copyfileobj(source, plain, 1024 * 1024)
            except BaseException:
                draft.unlink(missing_ok=True)
                raise
            disk.sync_file(draft)
            disk.replace(draft, file)
            locked.unlink()

    def encrypt_stored(self, file: Path) -> None:
        """Encrypt a stored file that is still readable. Its name is its digest."""
        try:
            self.reader(file.open("rb"), file.name).close()
        except FileDamagedError:
            draft = file.with_name(file.name + _DRAFT)
            self._encrypt(file, draft)
            disk.replace(draft, file)

    def _encrypt(self, file: Path, target: Path) -> None:
        with file.open("rb") as source, target.open("wb") as encrypted:
            writer = self.writer(encrypted)
            while piece := source.read(1024 * 1024):
                writer.write(piece)
            writer.finish(file.name)
        disk.sync_file(target)


def _files_in(folder: Path) -> list[Path]:
    """Without links, because what they lead to may lie anywhere."""
    return [path for path in folder.rglob("*") if path.is_file() and not path.is_symlink()]


@dataclass(frozen=True, slots=True, kw_only=True)
class Unlocked:
    """A workspace whose key is known. The core opens each database file through it."""

    folder: Path
    driver: Any
    """The database driver, for `sqlalchemy.create_engine(module=...)`."""
    key: WorkspaceKey
    files: Files
    key_is_saved: bool = True
    """False when this computer has no secret store: the user enters the recovery key at each start."""

    def connect(self, file: Path, *, timeout: float = database.WAIT_SECONDS) -> Any:
        """A new connection to the database of the workspace, or to a copy of it."""
        return database.connect(file, self.key, timeout=timeout)


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyFile:
    """The file beside the database. It holds nothing secret, and backups need it."""

    key_id: bytes
    recovery: LockedKey | None = None
    recovery_made_at: datetime | None = None

    @classmethod
    def read(cls, folder: Path) -> Self | None:
        try:
            data = json.loads((folder / KEY_FILE).read_text(encoding="utf-8"))
            if data["format"] > _FORMAT:
                raise WorkspaceTooNewError("key file")
            recovery = data["recovery"]
            return cls(
                key_id=bytes.fromhex(data["key_id"]),
                recovery=LockedKey.from_json(recovery) if recovery else None,
                recovery_made_at=datetime.fromisoformat(recovery["made_at"]) if recovery else None,
            )
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError) as error:
            raise KeyFileDamagedError(
                f"The file “{KEY_FILE}” in the folder of the workspace is damaged."
            ) from error

    def write(self, folder: Path) -> None:
        disk.save_json(folder / KEY_FILE, self.to_json())

    def to_json(self) -> dict[str, Any]:
        made_at = self.recovery_made_at.isoformat() if self.recovery_made_at else None
        recovery = {**self.recovery.to_json(), "made_at": made_at} if self.recovery else None
        return {
            "about": "Belongs to workspace.db. Copy both together. It holds no readable key.",
            "format": _FORMAT,
            "key_id": self.key_id.hex(),
            "recovery": recovery,
        }


class WorkspaceKeeper:
    """Holds the key of one workspace folder, from the first try to open it to its end."""

    def __init__(
        self,
        folder: Path,
        store: OsStore,
        masker: Masker,
        known: dict[bytes, WorkspaceKey] | None = None,
    ) -> None:
        """`known` are the keys that were used since the engine started. Without a secret store
        the user enters the recovery key once at each start, and not again to move the workspace."""
        self.folder = folder
        self.store = store
        self.problem: SecurityError | None = None
        """Why the last try to open the workspace failed."""
        self.news: list[str] = []
        """What the activity log has to hear as soon as the workspace is open."""
        self._masker = masker
        self._known = {} if known is None else known
        self._lock = threading.RLock()
        self._unlocked: Unlocked | None = None
        self._offered: tuple[WorkspaceKey, Secret] | None = None

    @property
    def unlocked(self) -> Unlocked | None:
        return self._unlocked

    @property
    def recovery_made_at(self) -> datetime | None:
        try:
            note = KeyFile.read(self.folder)
        except KeyFileDamagedError:
            return None
        return note.recovery_made_at if note else None

    def unlock(self, *, damaged: bool = False) -> Unlocked:
        """Raises WorkspaceLockedError when the user has to do something first.

        `damaged` is for going back to a copy: it wants the key, and does not look at the database."""
        with self._lock:
            if self._unlocked:
                return self._unlocked
            try:
                database.check_library()
                kind, note, key_ids = self._look(damaged=damaged)
                key = self._fetch(key_ids, note) if key_ids else self._make_and_save()
                return self._accept(kind, key)
            except SecurityError as error:
                self.problem = error
                raise

    def unlock_store(self) -> Unlocked:
        """May show a window of the operating system and wait for the user."""
        self.store.unlock()
        return self.unlock()

    def recover(self, recovery_key: str) -> Unlocked:
        """Open the workspace with the recovery key, and save the key on this computer."""
        with self._lock:
            if self._unlocked:
                return self._unlocked
            self._masker.add(recovery_key)
            database.check_library()
            kind, note, _key_ids = self._look()
            if note is None or note.recovery is None:
                raise WrongRecoveryKeyError(
                    "This workspace has no recovery key that the app could compare with.",
                    next_step=f"Look for the file “{KEY_FILE}” in a backup of the workspace, "
                    "and put it beside the database.",
                )
            key = note.recovery.unlock(recovery_key)
            opened = self._accept(kind, key, save=True)
            self.news.append("security.workspace_recovered")
            return opened

    def offer_recovery_key(self) -> Secret:
        """Make one and show it. It counts only after `confirm_recovery_key`, so that nobody
        relies on a key that was never written down. An older one works until then."""
        with self._lock:
            if self._unlocked:
                key = self._unlocked.key
            else:
                _kind, _note, key_ids = self._look()
                if key_ids:
                    raise WorkspaceLockedError(
                        WorkspaceLock.NEEDS_RECOVERY_KEY,
                        "The workspace has to be open before it can get a new recovery key.",
                    )
                key = WorkspaceKey.new()
            recovery_key = new_recovery_key()
            self._masker.add(recovery_key.reveal())
            self._offered = (key, recovery_key)
            return recovery_key

    def confirm_recovery_key(self, end: str) -> Unlocked:
        """The user types the last group, which shows that a copy exists somewhere."""
        with self._lock:
            if self._offered is None:
                raise WrongRecoveryKeyError(
                    "There is no new recovery key to confirm.",
                    next_step="Make a new recovery key, save it, then confirm it.",
                )
            key, recovery_key = self._offered
            if tidy(end) != last_group(recovery_key):
                raise WrongRecoveryKeyError("This is not the last group of the new recovery key.")
            KeyFile(
                key_id=key.id,
                recovery=LockedKey.lock(key, recovery_key),
                recovery_made_at=datetime.now(UTC),
            ).write(self.folder)
            self._offered = None
            if self._unlocked:
                return self._unlocked
            kind, _note, _key_ids = self._look()
            opened = self._accept(kind, key, save=True)
            self.news.append("security.recovery_key_made")
            return opened

    def key_for_backup(self) -> BackupKey:
        """A recovery key for one backup file. Nothing in the folder changes."""
        with self._lock:
            if self._unlocked is None:
                raise self.problem or EncryptionMissingError("No workspace is open.")
            key = self._unlocked.key
            recovery_key = new_recovery_key()
            self._masker.add(recovery_key.reveal())
            for_backup = KeyFile(
                key_id=key.id,
                recovery=LockedKey.lock(key, recovery_key),
                recovery_made_at=datetime.now(UTC),
            )
            own = KeyFile.read(self.folder) or KeyFile(key_id=key.id)
            return BackupKey(
                recovery_key=recovery_key,
                key_file=json.dumps(for_backup.to_json(), indent=2),
                own_key_file=json.dumps(own.to_json(), indent=2),
            )

    # --- Steps ---------------------------------------------------------------------------------------

    def _look(self, *, damaged: bool = False) -> tuple[Kind, KeyFile | None, list[bytes]]:
        """What lies in the folder, and the keys that it may need, the likely one first."""
        unreadable: KeyFileDamagedError | None = None
        try:
            note = KeyFile.read(self.folder)
        except KeyFileDamagedError as error:
            note, unreadable = None, error
        needed = [note.key_id] if note else []
        if damaged and not unreadable:
            return Kind.MISSING, note, needed
        kind, key_id = database.look_at(self.folder / DATABASE)
        if unreadable and self._read(key_id) is None:  # else the key is here, and all is well
            raise unreadable
        if kind is Kind.MISSING and _has_files(self.folder / FILES):
            raise WorkspaceDamagedError("This workspace has files, but its database is missing.")
        if key_id and key_id not in needed:
            needed.insert(0, key_id)
        return kind, note, needed

    def _accept(self, kind: Kind, key: WorkspaceKey, *, save: bool = False) -> Unlocked:
        path = self.folder / DATABASE
        if kind is Kind.ENCRYPTED and not database.fits(path, key):
            raise WorkspaceDamagedError(
                "The start of the workspace database is damaged, or another file took its place."
            )
        files = Files(key.derive("files"), self.folder / PRIVATE)
        if kind is Kind.PLAIN:
            self._change_over(key, files)
        else:
            database.remove_draft(path)
        private_folder.empty(self.folder / PRIVATE)
        if not (self.folder / KEY_FILE).exists():
            KeyFile(key_id=key.id).write(self.folder)
        if save:
            self._save(key)
        if kind is Kind.PLAIN:
            self.news.append("security.workspace_encrypted")
        self._known[key.id] = key
        self.problem = None
        self._unlocked = Unlocked(
            folder=self.folder,
            driver=database.driver(),
            key=key,
            files=files,
            key_is_saved=self._is_saved(key),
        )
        return self._unlocked

    def _change_over(self, key: WorkspaceKey, files: Files) -> None:
        """Encrypt the database last: as long as it is plain, the next start does all of this again."""
        for copy in (self.folder / "backups").glob("*.db"):
            if database.look_at(copy)[0] is Kind.PLAIN:
                try:
                    database.encrypt(copy, key)
                except WorkspaceDamagedError:
                    _log.warning("The copy %s cannot be read. It is locked as it is.", copy.name)
                    files.lock_away(copy)
        for file in (self.folder / "damaged").rglob("*"):
            if file.is_file() and file.suffix != LOCKED_AWAY:
                files.lock_away(file)
        for file in (self.folder / FILES).glob("??/*"):
            if len(file.name) == 64:  # a digest, and not a draft of an earlier try
                files.encrypt_stored(file)
        database.encrypt(self.folder / DATABASE, key)

    def _fetch(self, key_ids: list[bytes], note: KeyFile | None) -> WorkspaceKey:
        why = "The key is not on this computer."
        for key_id in key_ids:
            if key := self._known.get(key_id):
                return key
            try:
                key = self._read(key_id)
            except SecretStoreLockedError as error:
                raise WorkspaceLockedError(
                    WorkspaceLock.STORE_LOCKED, error.detail, next_step=error.next_step
                ) from error
            except SecretStoreUnavailableError as error:
                why = error.detail
                break
            if key:
                return key
        if note is None or note.recovery is None:
            raise WorkspaceLockedError(
                WorkspaceLock.KEY_LOST,
                f"{why} The workspace has no recovery key either, so the app cannot read it.",
                next_step="Open it on the computer and with the user account that made it, "
                "or put back a backup that has a recovery key. The app has not changed any file.",
            )
        raise WorkspaceLockedError(
            WorkspaceLock.NEEDS_RECOVERY_KEY, f"{why} The workspace is still there, and unchanged."
        )

    def _make_and_save(self) -> WorkspaceKey:
        status = self.store.status()
        if status.state is SecretStoreState.LOCKED:
            raise WorkspaceLockedError(
                WorkspaceLock.STORE_LOCKED,
                status.reason or f"{status.name} is locked.",
                next_step=status.next_step or SecretStoreLockedError.next_step,
            )
        key = WorkspaceKey.new()
        if status.state is SecretStoreState.UNAVAILABLE or not self._save(key):
            raise WorkspaceLockedError(
                WorkspaceLock.NO_STORE,
                f"{status.reason or 'This computer has no safe place for the key.'} "
                "The workspace is encrypted, so its key needs one.",
                next_step="Set up a secret store and start the app again, or make a recovery key "
                "and enter it at each start.",
            )
        KeyFile(key_id=key.id).write(self.folder)
        return key

    def _save(self, key: WorkspaceKey) -> bool:
        """Save the key, and read it back: nothing is encrypted with a key that is not safe."""
        try:
            self.store.write(_name(key.id), key.to_text())
            return self._read(key.id) == key
        except (SecretStoreLockedError, SecretStoreUnavailableError) as error:
            _log.warning("The key of the workspace could not be saved: %s", error.detail)
            return False

    def _is_saved(self, key: WorkspaceKey) -> bool:
        try:
            return self._read(key.id) == key
        except (SecretStoreLockedError, SecretStoreUnavailableError):
            return False

    def _read(self, key_id: bytes) -> WorkspaceKey | None:
        text = self.store.read(_name(key_id))
        key = WorkspaceKey.from_text(text) if text else None
        return key if key and key.id == key_id else None


def _name(key_id: bytes) -> str:
    return f"workspace-key/{key_id.hex()}"


def _has_files(folder: Path) -> bool:
    return folder.is_dir() and any(path.is_file() for path in folder.rglob("*"))
