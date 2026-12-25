"""Brings files into the `.part` folder of a model: goes on after a break, and checks each one."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from nx_engine.contracts.catalogue import ModelGap
from nx_engine.core import disks
from nx_engine.modules.catalogue.weights.choice import (
    CONFIG,
    INDEX,
    TOKENIZER_SETTINGS,
    SourceFile,
)
from nx_engine.modules.catalogue.weights.content import check_file, read_json, read_text
from nx_engine.modules.catalogue.weights.problems import (
    AddressError,
    ChangedFileError,
    ModelFilesError,
    StoppedError,
)
from nx_engine.modules.catalogue.weights.safetensors import WHOLE_NUMBERS, Header
from nx_engine.modules.catalogue.weights.settings import Shape, check_settings, gaps
from nx_engine.modules.catalogue.weights.shelf import KeptFile, side_by_side
from nx_engine.modules.catalogue.weights.source import (
    BusyError,
    Source,
    Stream,
    address_error,
    has_bad_certificate,
    in_words,
)

log = logging.getLogger(__name__)

PAUSES = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)
"""Seconds to wait after each failure in a row (proposed). New bytes start the count again."""

LONGEST_WAIT = 600.0
"""Hugging Face counts requests in windows of 5 minutes, and says when the next one begins."""


class Work:
    """How far a load is, and whether it should go on."""

    def __init__(self, stop: threading.Event | None = None) -> None:
        self.stop = stop or threading.Event()
        self.done = 0
        self.total = 0
        self.received = 0
        """Bytes that came from the source this time. The rest was on the disk already."""

        self.is_cut_off = False
        """The connection broke, and nothing has come since then. The app tries again by itself."""

        self._lock = threading.Lock()

    def add(self, size: int, *, received: bool = True) -> None:
        with self._lock:
            self.done += size
            self.received += size if received else 0
            if received:
                self.is_cut_off = False

    def go_on(self) -> None:
        if self.stop.is_set():
            raise StoppedError("The download was stopped. What was loaded is kept.")

    def pause(self, seconds: float) -> None:
        self.stop.wait(seconds)
        self.go_on()


@dataclass(frozen=True, slots=True, kw_only=True)
class Loaded:
    """A complete and checked model in its `.part` folder."""

    files: Mapping[str, KeptFile]
    unproven: tuple[str, ...]
    shape: Shape
    gaps: tuple[ModelGap, ...]
    parameters: int | None
    """None for packed weights, where one stored number is not one parameter."""


@dataclass
class Loading:
    source: Source
    files: Sequence[SourceFile]
    part: Path
    work: Work = field(default_factory=Work)
    wait: Callable[[float], None] | None = None
    """For tests. Otherwise a pause ends at once when the user stops the work."""

    def __post_init__(self) -> None:
        self._records = _Records(self.part / "done.json")
        self._headers: dict[str, Header] = {}
        self._lock = threading.Lock()

    def run(self) -> Loaded:
        """Load what is missing. What was loaded stays when this raises."""
        (self.part / "files").mkdir(parents=True, exist_ok=True)
        self.work.total = sum(file.size or 0 for file in self.files)
        disks.need_space(self.part, missing_bytes(self.part, self.files) + disks.NEEDED_FREE)
        # The small ones first. A model that cannot be used is then found before its weights come.
        settings = [file for file in self.files if not file.name.endswith(".safetensors")]
        weights = [file for file in self.files if file.name.endswith(".safetensors")]
        done = dict(side_by_side(self._one, settings, self.work.stop.set)) if settings else {}
        self._read_settings(done)
        done |= dict(side_by_side(self._one, weights, self.work.stop.set))
        return self._look_at_all(done)

    # --- one file ----------------------------------------------------------

    def _one(self, file: SourceFile) -> tuple[str, KeptFile]:
        target = self.part / "files" / file.name
        known = self._records.get(file.name, target)
        if known is not None:
            self._accept(target, file)
            self.work.add(known.size, received=False)
            return file.name, known
        try:
            if target.exists():  # from a model that is being repaired
                disks.replace(target, target.with_name(f"{target.name}.part"))
            kept = self._fetch(file, target)
        except OSError as error:
            if disks.is_full(error):
                missing = missing_bytes(self.part, self.files)
                raise disks.DiskFullError(self.part, missing + disks.NEEDED_FREE) from error
            raise ModelFilesError(
                f"“{file.name}” cannot be written to the disk ({error.strerror or 'unknown'}).",
                next_step="Check that the app may write to its data folder, then try again.",
            ) from error
        self._records.add(file.name, kept)
        return file.name, kept

    def _fetch(self, file: SourceFile, target: Path) -> KeptFile:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.part")
        for attempt in (1, 2):
            digests = self._fill(file, partial)
            if digests.fit(file):
                self._accept(partial, file)
                disks.sync_file(partial)
                disks.replace(partial, target)
                now = target.stat()
                return KeptFile(now.st_size, digests.sha256, now.st_mtime_ns)
            self.work.add(-partial.stat().st_size, received=False)
            disks.remove(partial)
            log.warning("A model file did not match its digest, try %d", attempt)
        raise ChangedFileError(
            f"“{file.name}” is not the file that the source describes. It was deleted."
        )

    def _fill(self, file: SourceFile, partial: Path) -> _Digests:
        """Load until the file is complete. After a break it goes on with the next byte."""
        digests = _Digests(file.size)
        if partial.exists():
            if file.size is not None and partial.stat().st_size > file.size:
                disks.remove(partial)
            else:
                self._read_again(partial, digests)
        failures = 0
        while file.size is None or digests.size < file.size:
            self.work.go_on()
            before = digests.size
            pause: float | None = None
            try:
                with self.source.open(file.name, digests.size) as stream:
                    self._append(stream, partial, digests, file.size)
                if file.size is None or digests.size >= file.size:
                    break
                reason = "the connection broke off"
            except httpx.TransportError as error:
                reason = in_words(error)
                if has_bad_certificate(error):
                    raise address_error(f"“{file.name}”: {reason}.", error) from error
            except BusyError as error:
                reason, pause = error.detail, error.wait
            failures = 1 if digests.size > before else failures + 1
            if failures > len(PAUSES) or (pause or 0) > LONGEST_WAIT:
                raise AddressError(
                    f"The download of “{file.name}” stopped: {reason.rstrip('.')}.",
                    next_step="Continue it later. It goes on where it stopped.",
                )
            self.work.is_cut_off = True
            (self.wait or self.work.pause)(max(pause or 0, PAUSES[failures - 1]))
        if not partial.exists():  # an empty file
            partial.touch()
        return digests

    def _read_again(self, partial: Path, digests: _Digests) -> None:
        with partial.open("rb") as file:
            while block := file.read(4 * 1024 * 1024):
                self.work.go_on()
                digests.add(block)
                self.work.add(len(block), received=False)

    def _append(self, stream: Stream, partial: Path, digests: _Digests, size: int | None) -> None:
        if stream.begins_at != digests.size:  # this server always starts at the beginning
            self.work.add(-digests.size, received=False)
            digests.clear()
        with partial.open("ab" if digests.size else "wb") as file:
            for piece in stream.pieces:
                self.work.go_on()
                file.write(piece)
                digests.add(piece)
                self.work.add(len(piece))
                if size is not None and digests.size > size:
                    break

    def _accept(self, path: Path, file: SourceFile) -> None:
        """Look at the content. A file that is something else goes away at once."""
        try:
            header = check_file(path, file.name)
        except ModelFilesError:
            disks.remove(path)
            raise
        if header is not None:
            with self._lock:
                self._headers[file.name] = header

    # --- the model as a whole ------------------------------------------------

    def _json(self, name: str, done: Mapping[str, KeptFile]) -> dict[str, Any]:
        if name not in done:
            return {}
        return read_json(read_text(self.part / "files" / name, name), name)

    def _read_settings(self, done: Mapping[str, KeptFile]) -> Shape:
        return check_settings(self._json(CONFIG, done), embedding="modules.json" in done)

    def _look_at_all(self, done: Mapping[str, KeptFile]) -> Loaded:
        index = self._json(INDEX, done).get("weight_map") or {}
        for tensor, name in index.items():
            header = self._headers.get(str(name))
            if header is None or tensor not in header.names:
                raise ModelFilesError(f"The weights are not complete: “{tensor[:80]}” is missing.")
        headers = list(self._headers.values())
        whole = all(header.types <= WHOLE_NUMBERS for header in headers)
        return Loaded(
            files=done,
            unproven=tuple(f.name for f in self.files if f.sha256 is None and f.git_id is None),
            shape=self._read_settings(done),
            gaps=gaps(frozenset(done), self._json(TOKENIZER_SETTINGS, done)),
            parameters=sum(header.numbers for header in headers) if whole else None,
        )


class _Digests:
    """The digests of what was written so far."""

    def __init__(self, size: int | None) -> None:
        self._whole_size = size
        self.clear()

    def clear(self) -> None:
        self.size = 0
        self._sha256 = hashlib.sha256()
        start = f"blob {self._whole_size}\0".encode()
        self._git = {40: hashlib.sha1(start, usedforsecurity=False), 64: hashlib.sha256(start)}

    def add(self, block: bytes) -> None:
        self.size += len(block)
        self._sha256.update(block)
        if self._whole_size is not None and self._whole_size <= _SMALL:
            for digest in self._git.values():
                digest.update(block)

    @property
    def sha256(self) -> str:
        return self._sha256.hexdigest()

    def fit(self, file: SourceFile) -> bool:
        if file.size is not None and self.size != file.size:
            return False
        if file.sha256 is not None:
            return self.sha256 == file.sha256
        if file.git_id is not None and (file.size or 0) <= _SMALL:
            return self._git[len(file.git_id)].hexdigest() == file.git_id
        return True


_SMALL = 100 * 1024 * 1024
"""Git keeps larger files elsewhere and names their SHA-256, so a second digest is not needed."""


class _Records:
    """`done.json`: the finished files of a load, so that nothing is read twice after a break."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._found: dict[str, KeptFile] = {}
        try:
            for name, entry in json.loads(path.read_text("utf-8")).items():
                self._found[name] = KeptFile(*entry)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            log.warning("The list of finished files cannot be read, so they are loaded again")

    def get(self, name: str, target: Path) -> KeptFile | None:
        kept = self._found.get(name)
        try:
            now = target.stat()
        except OSError:
            return None
        same = kept and (now.st_size, now.st_mtime_ns) == (kept.size, kept.changed_ns)
        return kept if same else None

    def add(self, name: str, kept: KeptFile) -> None:
        with self._lock:
            self._found[name] = kept
            data = {n: [k.size, k.sha256, k.changed_ns] for n, k in self._found.items()}
            disks.write_safely(self._path, json.dumps(data).encode())


def missing_bytes(part: Path, files: Sequence[SourceFile]) -> int:
    """What still has to be loaded."""
    missing = 0
    for file in files:
        target = part / "files" / file.name
        for path in (target, target.with_name(f"{target.name}.part")):
            try:
                there = path.stat().st_size
                break
            except OSError:
                there = 0
        missing += max((file.size or 0) - there, 0)
    return missing
