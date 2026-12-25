"""The rows, checkpoints and adapters of a run that has ended are locked (DSK-12).

`files.lock_folder` of `security` encrypts each file in its place and adds ".locked" to its name
(#14, dev200; `docs/decisions/E20.2.md`). A run locks them when it ends, and the engine locks
those of every run that has ended when it starts, in case the power went off in between. While a
run is going on, waiting or paused, its files stay readable for the worker.

The events, the run file and the record stay readable, like the logs of the app. They hold
numbers, ids, settings and the words of the worker, never the text of a row or of an answer.

Other runs read locked files through `files.reader`, which notices any change, and copy them as
plain files into their own folder. Only a run that failed and is resumed unlocks its own folders
in place, because its worker goes on there.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

from pydantic import ValidationError

from nx_engine.contracts.security import WorkspaceFiles
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    SCRIPT_WORK,
    CheckpointState,
    CheckpointVersionError,
    RunFolder,
    file_digest,
    read_checkpoint,
)

LOCKED = ".locked"
START = "start"
"""The copy of the adapter of an earlier run, that this one goes on from."""
TEACHER = "teacher"
"""The copies of the adapters of teachers, one folder for each stage."""
CHECKPOINT_SCHEMA = "nx.checkpoint/v1"


def parts_of(folder: RunFolder) -> tuple[Path, ...]:
    """What a worker leaves that holds the customer's documents or was trained on them."""
    copies = (folder.path / START, folder.path / TEACHER)
    # What a custom script wrote: its checkpoints and its output.
    work = folder.path / SCRIPT_WORK
    # Reinforcement tuning: the answers of the model and the questions they answer.
    rewards = folder.rewards
    return folder.data, folder.checkpoints, folder.adapter, *copies, work, rewards


def lock_run(files: WorkspaceFiles, folder: RunFolder) -> None:
    """Twice is fine."""
    for part in parts_of(folder):
        if part.is_dir():
            files.lock_folder(part)


def unlock_run(files: WorkspaceFiles, folder: RunFolder) -> None:
    for part in parts_of(folder):
        if part.is_dir():
            files.unlock_folder(part)


def is_locked(folder: RunFolder) -> bool:
    return any(next(part.rglob(f"*{LOCKED}"), None) for part in parts_of(folder) if part.is_dir())


def find_file(path: Path) -> Path | None:
    """The file, or else its locked form."""
    if path.is_file():
        return path
    locked = path.with_name(path.name + LOCKED)
    return locked if locked.is_file() else None


def find_all(folder: Path, pattern: str) -> list[Path]:
    """The plain names of the files that match, locked or not."""
    plain = {path for path in folder.glob(pattern) if path.is_file()}
    plain |= {
        path.with_name(path.name.removesuffix(LOCKED))
        for path in folder.glob(pattern + LOCKED)
        if path.is_file()
    }
    return sorted(plain)


def read_file(files: WorkspaceFiles, path: Path) -> bytes:
    """Raises FileNotFoundError, and FileDamagedError when a locked file was changed."""
    found = find_file(path)
    if found is None:
        raise FileNotFoundError(path)
    if found == path:
        return path.read_bytes()
    with files.reader(found.open("rb"), path.name) as source:
        return source.read()


def copy_file(files: WorkspaceFiles, path: Path, target: Path) -> None:
    """A plain copy of the file at its plain name `path`. Raises FileNotFoundError, and
    FileDamagedError when a locked file was changed."""
    found = find_file(path)
    if found is None:
        raise FileNotFoundError(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if found == path:
        shutil.copyfile(path, target)
        return
    with files.reader(found.open("rb"), path.name) as source, target.open("wb") as out:
        shutil.copyfileobj(source, out, 1024 * 1024)


def files_in(folder: Path) -> Iterator[Path]:
    """Their plain names."""
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            yield path.with_name(path.name.removesuffix(LOCKED))


def copy_folder(files: WorkspaceFiles, source: Path, target: Path) -> None:
    for path in files_in(source):
        copy_file(files, path, target / path.relative_to(source))


def digest_of(files: WorkspaceFiles, path: Path) -> str:
    """Of the plain content, as `file_digest` gives it. Raises FileNotFoundError, and
    FileDamagedError when a locked file was changed."""
    found = find_file(path)
    if found is None:
        raise FileNotFoundError(path)
    if found == path:
        return file_digest(path)
    digest = hashlib.sha256()
    with files.reader(found.open("rb"), path.name) as source:
        while part := source.read(1024 * 1024):
            digest.update(part)
    return "sha256:" + digest.hexdigest()


def checkpoint_state(files: WorkspaceFiles, folder: Path) -> CheckpointState | None:
    """Like `read_checkpoint`, for a checkpoint that may be locked: compares every file with
    its digest. None when a file is missing or damaged."""
    seal = find_file(folder / CHECKPOINT_FILE)
    if seal is None or seal == folder / CHECKPOINT_FILE:
        return read_checkpoint(folder)
    try:
        data = json.loads(read_file(files, folder / CHECKPOINT_FILE))
        written_as = data["schema"]
    except (OSError, ValueError, KeyError, TypeError):  # FileDamagedError is a ValueError
        return None
    if written_as != CHECKPOINT_SCHEMA:
        raise CheckpointVersionError(
            f"{folder.name} was written by another version of the app, as {written_as}, and "
            "this version cannot read it."
        )
    try:
        state = CheckpointState.model_validate(data)
    except ValidationError:
        return None
    try:
        if any(digest_of(files, folder / name) != digest for name, digest in state.files.items()):
            return None
    except (OSError, ValueError):
        return None
    return state
