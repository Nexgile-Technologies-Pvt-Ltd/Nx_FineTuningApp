"""The folder with the models of this computer. All its workspaces share it.

    <app data>/models/<model id>/<revision, 12 characters>/
      model.json     where the files come from, with the digest of each one
      files/         what the training software and the model server read

A model that is still being loaded is beside it, in a folder that ends in `.part`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from nx_engine.contracts.catalogue import LocalModel, ModelGap
from nx_engine.contracts.registry import weights_digest
from nx_engine.core import disks
from nx_engine.core.errors import ConflictError
from nx_engine.modules.catalogue.weights.problems import ChangedFileError, StoppedError

log = logging.getLogger(__name__)

FORMAT = 1
BLOCK = 4 * 1024 * 1024
AT_ONCE = 4
"""Files that are read or loaded at the same time (proposed)."""

_FROM_THE_SYSTEM = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
"""Windows and macOS write these when somebody opens the folder."""

_SAFE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")


class ModelInUseError(ConflictError):
    code = "catalogue.model_in_use"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"The files of {name} cannot be deleted, because a program has them open.",
            next_step="Stop the model server and the runs that use this model, then try again.",
        )


@dataclass(frozen=True, slots=True)
class KeptFile:
    size: int
    sha256: str
    changed_ns: int
    """The time of the last change that the disk showed when the content was checked."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Kept:
    """What `model.json` says about a model on this computer."""

    model_id: str
    name: str
    revision: str
    came_from: str
    """In words, for example “huggingface.co/ibm-granite/granite-4.2-3b”."""

    kept_at: datetime
    checked_at: datetime
    files: Mapping[str, KeptFile]
    added: tuple[str, ...] = ()
    """Files that the user added later, such as a chat template."""

    unproven: tuple[str, ...] = ()
    """Files for which the source named no digest. They are compared from then on."""

    gaps: tuple[ModelGap, ...] = ()
    workspaces: tuple[str, ...] = ()

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files.values())

    @property
    def weights_digest(self) -> str:
        return weights_digest(
            {n: file.sha256 for n, file in self.files.items() if n.endswith(".safetensors")}
        )


class Shelf:
    def __init__(self, folder: Callable[[], Path]) -> None:
        self._folder = folder
        self._lock = threading.Lock()

    @property
    def folder(self) -> Path:
        return self._folder()

    # --- places ------------------------------------------------------------

    def place(self, model_id: str, revision: str) -> Path:
        if not _SAFE_ID.fullmatch(model_id) or model_id.endswith("."):
            raise ValueError(f"“{model_id}” cannot be the name of a folder")
        return self.folder / model_id / revision[:12]

    def unfinished(self, model_id: str, key: str) -> Path:
        """`key` is the revision. For a folder of the user, which has none yet, it is another
        text that stays the same until the end."""
        place = self.place(model_id, key)
        return place.with_name(f"{place.name}.part")

    # --- reading -----------------------------------------------------------

    def get(self, model_id: str, revision: str) -> Kept | None:
        place = self.place(model_id, revision)
        kept = _read(place / "model.json")
        return kept if kept and kept.revision == revision and (place / "files").is_dir() else None

    def all(self) -> list[Kept]:
        if not self.folder.is_dir():
            return []
        found = [_read(file) for file in sorted(self.folder.glob("*/*/model.json"))]
        return [kept for kept in found if kept and not self._is_leftover(kept)]

    def _is_leftover(self, kept: Kept) -> bool:
        return not (self.place(kept.model_id, kept.revision) / "files").is_dir()

    def local(self, kept: Kept) -> LocalModel:
        return LocalModel(
            model_id=kept.model_id,
            folder=self.place(kept.model_id, kept.revision) / "files",
            revision=kept.revision,
            files={name: file.sha256 for name, file in kept.files.items()},
            weights_digest=kept.weights_digest,
            gaps=kept.gaps,
        )

    # --- checking ----------------------------------------------------------

    def look(self, kept: Kept) -> Kept:
        """A quick look: is each file there, with the size and the time of its last check? The
        content of a file with another time is read again. Raises `ChangedFileError`."""
        folder = self.place(kept.model_id, kept.revision) / "files"
        for path in folder.rglob("*"):
            name = path.relative_to(folder).as_posix()
            if path.is_file() and name not in kept.files and path.name not in _FROM_THE_SYSTEM:
                raise ChangedFileError(
                    f"“{name}” was put into the folder of {kept.name}. It does not belong there.",
                    next_step=f"Delete this file: {path}",
                )
        suspicious = [name for name, file in kept.files.items() if not self._same(kept, name, file)]
        return self.read_all(kept, suspicious) if suspicious else kept

    def _same(self, kept: Kept, name: str, file: KeptFile) -> bool:
        try:
            now = (self.place(kept.model_id, kept.revision) / "files" / name).stat()
        except OSError:
            return False
        return (now.st_size, now.st_mtime_ns) == (file.size, file.changed_ns)

    def read_all(
        self,
        kept: Kept,
        names: Sequence[str] | None = None,
        *,
        now: datetime | None = None,
        report: Callable[[int], None] = lambda size: None,
        is_stopped: Callable[[], bool] = lambda: False,
    ) -> Kept:
        """Read every byte and compare it with the digest. Raises `ChangedFileError`."""
        folder = self.place(kept.model_id, kept.revision) / "files"
        broken = threading.Event()

        def read(name: str) -> tuple[str, KeptFile]:
            path, expected = folder / name, kept.files[name]
            try:
                before = path.stat()
                if before.st_size != expected.size:
                    raise _changed(kept, name)
                if digest_of(path, report, must_end) != expected.sha256:
                    raise _changed(kept, name)
            except FileNotFoundError:
                raise ChangedFileError(f"“{name}” of {kept.name} is missing.") from None
            return name, replace(expected, changed_ns=before.st_mtime_ns)

        def must_end() -> bool:
            return broken.is_set() or is_stopped()

        names = list(kept.files if names is None else names)
        try:
            found = side_by_side(read, names, broken.set)
        except ChangedFileError:
            # So that the next quick look finds it too, also when the file kept its old time.
            forgotten = {name: replace(file, changed_ns=0) for name, file in kept.files.items()}
            self.write(replace(kept, files=forgotten))
            raise
        checked = replace(
            kept, files={**kept.files, **dict(found)}, checked_at=now or kept.checked_at
        )
        self.write(checked)
        return checked

    # --- changing ----------------------------------------------------------

    def write(self, kept: Kept) -> None:
        file = self.place(kept.model_id, kept.revision) / "model.json"
        disks.write_safely(file, _to_json(kept))

    def finish(self, kept: Kept, part: Path) -> None:
        """Turn the finished `.part` folder into the model. It appears complete or not at all."""
        disks.write_safely(part / "model.json", _to_json(kept))
        wanted = {part / "model.json", *(part / "files" / name for name in kept.files)}
        for extra in [path for path in part.rglob("*") if path.is_file()]:
            if extra not in wanted:
                disks.remove(extra)
        place = self.place(kept.model_id, kept.revision)
        with self._lock:
            if place.exists():  # left over from a model that was damaged, and is replaced now
                self._throw_away(place, kept.name)
            disks.patiently(lambda: part.replace(place))
            disks.sync_folder(place.parent)

    def claim(self, kept: Kept, workspace_id: str) -> Kept:
        """Note that a workspace uses these files."""
        if workspace_id in kept.workspaces:
            return kept
        with self._lock:
            claimed = replace(kept, workspaces=(*kept.workspaces, workspace_id))
            self.write(claimed)
        return claimed

    def let_go(self, kept: Kept, workspace_id: str) -> bool:
        """Remove the files. When another workspace needs them, only this one lets go of them.
        Returns whether the files are gone."""
        others = tuple(other for other in kept.workspaces if other != workspace_id)
        with self._lock:
            if others:
                self.write(replace(kept, workspaces=others))
                return False
            self._throw_away(self.place(kept.model_id, kept.revision), kept.name)
        self._tidy(kept.model_id)
        return True

    def take_back(self, model_id: str, key: str, name: str) -> None:
        """Turn a model that has to be repaired into an unfinished one."""
        place, part = self.place(model_id, key), self.unfinished(model_id, key)
        if place.is_dir() and not part.exists():
            try:
                disks.patiently(lambda: place.replace(part), seconds=2)
            except OSError as error:
                raise ModelInUseError(name) from error

    def drop_unfinished(self, model_id: str, key: str) -> None:
        shutil.rmtree(self.unfinished(model_id, key), ignore_errors=True)
        self._tidy(model_id)

    def _throw_away(self, place: Path, name: str) -> None:
        """Rename first: then the model is gone at once, also when deleting is slow or breaks off.
        On Windows the renaming fails while a program has one of the files open."""
        bin_ = place.with_name(f"{place.name}.old")
        shutil.rmtree(bin_, ignore_errors=True)
        try:
            disks.patiently(lambda: place.replace(bin_), seconds=2)
        except OSError as error:
            raise ModelInUseError(name) from error
        shutil.rmtree(bin_, ignore_errors=True)

    def _tidy(self, model_id: str) -> None:
        folder = self.folder / model_id
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()

    def clean_up(self) -> None:
        """Remove what a crash left behind while a model was being deleted."""
        for old in self.folder.glob("*/*.old"):
            shutil.rmtree(old, ignore_errors=True)


def _changed(kept: Kept, name: str) -> ChangedFileError:
    return ChangedFileError(
        f"“{name}” of {kept.name} was changed after the app had checked it. The app does not use "
        "this model any more."
    )


def digest_of(
    path: Path,
    report: Callable[[int], None] = lambda size: None,
    is_stopped: Callable[[], bool] = lambda: False,
) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(BLOCK):
            if is_stopped():
                raise StoppedError("The check was stopped.")
            digest.update(block)
            report(len(block))
    return digest.hexdigest()


def side_by_side[Item, Result](
    action: Callable[[Item], Result], items: Sequence[Item], stop: Callable[[], None]
) -> list[Result]:
    """Do this for every item, a few at the same time. The first error calls `stop`, which has to
    end the actions that still run."""
    if len(items) == 1:
        return [action(items[0])]
    with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="model-files") as pool:
        futures = [pool.submit(action, item) for item in items]
        if wait(futures, return_when=FIRST_EXCEPTION).not_done:
            stop()
        for future in futures:
            future.cancel()
        wait(futures)
        errors = [f.exception() for f in futures if not f.cancelled() and f.exception()]
        # `StoppedError` can be only the echo of the real reason.
        errors.sort(key=lambda error: isinstance(error, StoppedError))
        if errors and errors[0]:
            raise errors[0]
    return [future.result() for future in futures]


# --- model.json ------------------------------------------------------------------------------------


def _to_json(kept: Kept) -> bytes:
    data = {
        "format": FORMAT,
        "model_id": kept.model_id,
        "name": kept.name,
        "revision": kept.revision,
        "came_from": kept.came_from,
        "kept_at": kept.kept_at.isoformat(),
        "checked_at": kept.checked_at.isoformat(),
        "files": {
            name: {"size": file.size, "sha256": file.sha256, "changed_ns": file.changed_ns}
            for name, file in sorted(kept.files.items())
        },
        "added": list(kept.added),
        "unproven": list(kept.unproven),
        "gaps": [gap.value for gap in kept.gaps],
        "workspaces": list(kept.workspaces),
    }
    return json.dumps(data, ensure_ascii=False, indent=1).encode()


def _read(file: Path) -> Kept | None:
    try:
        data: dict[str, Any] = json.loads(disks.patiently(lambda: file.read_text("utf-8")))
        if data["format"] != FORMAT:
            return None
        return Kept(
            model_id=data["model_id"],
            name=data["name"],
            revision=data["revision"],
            came_from=data["came_from"],
            kept_at=datetime.fromisoformat(data["kept_at"]),
            checked_at=datetime.fromisoformat(data["checked_at"]),
            files={
                name: KeptFile(entry["size"], entry["sha256"], entry["changed_ns"])
                for name, entry in data["files"].items()
            },
            added=tuple(data["added"]),
            unproven=tuple(data["unproven"]),
            gaps=tuple(ModelGap(gap) for gap in data["gaps"]),
            workspaces=tuple(data["workspaces"]),
        )
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.warning("The record of a model cannot be read: %s", file.parent.name)
        return None
