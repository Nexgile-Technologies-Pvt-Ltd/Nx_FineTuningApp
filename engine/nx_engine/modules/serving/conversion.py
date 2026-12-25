"""Makes GGUF files for the llama.cpp server from safetensors.

A GGUF file from outside is never used (NFR-10). The app makes its own, from files whose
digests it has just checked, and notes the digest of the result. Before a file is loaded,
it is compared with that note.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.compute import Compute, ComputeError, InstalledPack, PackKind
from nx_engine.contracts.security import SecurityError
from nx_engine.contracts.serving import NotSupportedError, NotTrustedError, ServingError
from nx_engine.modules.serving import from_mlx
from nx_engine.modules.serving.models import ModelFileRow
from nx_engine.modules.serving.readable import Readable
from nx_engine.modules.serving.tools import convert as tool

log = logging.getLogger(__name__)

Sessions = Callable[[], AbstractContextManager[Session]]

READ_BY_THE_CONVERTER = {".safetensors", ".json", ".model", ".txt", ".jinja"}
NEVER = {".py", ".bin", ".pt", ".pth", ".pkl", ".gguf"}
"""Code, and weights in formats that can hold code."""

OURS = 2
"""Goes up when `tools/convert.py` changes what is in a GGUF file. All of them are made again."""
LOG_BYTES = 256 * 1024
FREE_SPACE_LEFT = 1_000_000_000


class Precision(StrEnum):
    """How exact the weights are. Fewer bits need less memory and can change answers."""

    FULL = "16 bit"
    Q8 = "8 bit"
    Q4 = "4 bit"


_ENDING = {Precision.FULL: "auto", Precision.Q8: "q8_0", Precision.Q4: "q4_k_m"}
BYTES_PER_WEIGHT = {Precision.FULL: 2.0, Precision.Q8: 8.5 / 8, Precision.Q4: 4.9 / 8}
"""q8_0 keeps blocks of 32 weights in 34 bytes. q4_k_m mixes types and needs about 4.9 bits,
see the table for Llama 3.1 8B in llama.cpp's tools/quantize/README.md."""


class CancelledError(Exception):
    """The user does not need the model any more."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Reads:
    """A short chat, and the tokens that the model saw for it in training."""

    text: str
    tokens: tuple[int, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelFile:
    """A GGUF file that may be loaded."""

    path: Path
    sha256: str
    size_bytes: int
    precision: Precision
    converter: str
    """The pack with the tools, and its version."""
    reads: Reads | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AdapterSource:
    """An adapter that `registry.check_load` has allowed."""

    digest: str
    """SHA-256 of the file with its weights."""
    open_weights: Callable[[], BinaryIO]
    config: Mapping[str, object]
    """The settings as PEFT writes them, also for an adapter from a Mac."""
    is_from_mlx: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainedModel(LocalModel):
    """Merged weights of a version. A base model can be loaded again by everybody, these cannot."""


MODEL = "model.gguf"
TRAINED = "trained"
"""The folder for what holds weights of the user, so that it can go at once. Each file has a folder
of its own there, which is locked while no model server uses it."""


class Converter:
    def __init__(
        self,
        compute: Callable[[], Compute],
        session: Sessions,
        read_session: Sessions,
        folder: Path,
        readable: Readable,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        look_every: float = 0.1,
    ) -> None:
        self._compute = compute
        self._session = session
        self._read_session = read_session
        self.folder = folder
        self._readable = readable
        self._clock = clock
        self._look_every = look_every
        self._lock = threading.Lock()

    # --- what other parts of the module call ---

    def model(
        self,
        source: LocalModel,
        precision: Precision = Precision.FULL,
        *,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> ModelFile:
        """The GGUF file of a base model or of merged weights. Makes it when it is missing.
        Call `let_go` with its path when no server uses it any more."""
        pack = self._pack()
        key = _key("model", source.weights_digest, None, precision, pack)

        def make(work: Path, result: Path) -> None:
            weights = sum((source.folder / n).stat().st_size for n in _weights(source.files))
            # 4 bits are made from the 16-bit file, so both are on the disk for a while.
            self._need_space(weights * (2 if precision is Precision.Q4 else 1))
            check_source(source, is_cancelled)
            direct = precision is not Precision.Q4
            first = result if direct else work / "full.gguf"
            self._run(
                pack,
                "python",
                [
                    *_tool(pack, "convert"),
                    str(source.folder),
                    *("--outfile", str(first)),
                    *("--outtype", _ENDING[precision] if direct else "auto"),
                ],
                work,
                is_cancelled,
            )
            if not direct:
                arguments = [str(first), str(result), _ENDING[precision]]
                self._run(pack, "llama-quantize", arguments, work, is_cancelled)

        weights = [source.files[name] for name in _weights(source.files)]
        return self._file(
            ModelFileRow(
                id=key,
                kind="model",
                source_digest=source.weights_digest,
                base_digest=None,
                trained=weights if isinstance(source, TrainedModel) else [],
                precision=precision.value,
                converter=_converter(pack),
            ),
            make,
            is_cancelled,
        )

    def known_model(
        self,
        weights_digest: str,
        precision: Precision,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> ModelFile | None:
        """The file from before, without a look at the safetensors files."""
        key = _key("model", weights_digest, None, precision, self._pack())
        return self._known(key, is_cancelled)

    def adapter(
        self,
        source: AdapterSource,
        base: LocalModel,
        *,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> ModelFile:
        """The GGUF file of an adapter for this base model."""
        pack = self._pack()
        config = settings_for_llama_cpp(source.config)
        key = _key("adapter", source.digest, base.weights_digest, Precision.FULL, pack, config)

        def make(work: Path, result: Path) -> None:
            # Only the settings of the base are read here. Its weights are checked on their own.
            check_source(base, is_cancelled, also_weights=False)
            folder = work / "adapter"
            write_adapter(source, config, folder)
            self._run(
                pack,
                "python",
                [
                    *_tool(pack, "convert-adapter"),
                    str(folder),
                    *("--base", str(base.folder)),
                    *("--outfile", str(result)),
                ],
                work,
                is_cancelled,
            )

        return self._file(
            ModelFileRow(
                id=key,
                kind="adapter",
                source_digest=source.digest,
                base_digest=base.weights_digest,
                trained=[source.digest],
                precision=Precision.FULL.value,
                converter=_converter(pack),
            ),
            make,
            is_cancelled,
        )

    def let_go(self, path: Path) -> None:
        """A server that needed this file has ended. Call it once for each time that a method
        above gave the file."""
        if path.is_relative_to(self.folder / TRAINED):
            self._readable.close(path.parent)

    def lock_unused(self) -> None:
        """At the start, after the model servers from before have ended."""
        self._readable.lock_unused(self.folder / TRAINED)

    def clean_up(self, exists: Callable[[str], bool] = lambda digest: True) -> None:
        """At the start: remove what a conversion left behind when it was cut off, and what was
        made from files that are not there any more."""
        for place in self.folder.glob("work-*"):
            shutil.rmtree(place, ignore_errors=True)
        with self._read_session() as session:
            digests = {
                digest for row in session.scalars(select(ModelFileRow)) for digest in row.trained
            }
        self.forget({digest for digest in digests if not exists(digest)})
        with self._read_session() as session:
            known = {self._place(row) for row in session.scalars(select(ModelFileRow))}
        for file in self.folder.glob("*.gguf"):
            if file not in known:
                _remove(file)
        for place in (self.folder / TRAINED).glob("*"):
            if place / MODEL not in known:
                _remove(place)

    def forget(self, digests: Collection[str]) -> None:
        """The files with these weights were deleted, so what was made from them goes as well."""
        if not digests:
            return
        with self._lock:
            with self._read_session() as session:
                rows = session.scalars(select(ModelFileRow)).all()
            rows = [row for row in rows if not set(digests).isdisjoint(row.trained)]
            # A file that a program still holds open on Windows goes at the next start.
            gone = [row.id for row in rows if self._delete(row)]
            if gone:
                with self._session() as session:
                    session.execute(delete(ModelFileRow).where(ModelFileRow.id.in_(gone)))

    def forget_trained(self) -> None:
        """Nothing with weights of the user stays on the disk in a readable form. This also works
        when the database is closed. Each file is made again when somebody needs it."""
        for place in (self.folder / TRAINED).glob("*"):
            self._readable.delete(place)

    # --- files ---

    def _file(
        self,
        row: ModelFileRow,
        make: Callable[[Path, Path], None],
        is_cancelled: Callable[[], bool],
    ) -> ModelFile:
        while not self._lock.acquire(timeout=self._look_every):
            if is_cancelled():
                raise CancelledError
        try:
            if found := self._known(row.id, is_cancelled):
                return found
            self.folder.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix="work-", dir=self.folder))
            try:
                result = work / "result.gguf"
                make(work, result)
                row.reads = _read_check(work / tool.CHECK_FILE)
                target = self._place(row)
                if row.trained:
                    self._readable.clear(target.parent)
                _patiently(lambda: result.replace(target))
                if row.trained:
                    self._readable.open(target.parent)
            except OSError as error:
                raise disk_error(error) from None
            finally:
                shutil.rmtree(work, ignore_errors=True)
            try:
                row.sha256, row.size_bytes = _sha256(target), target.stat().st_size
                row.created_at = self._clock()
                with self._session() as session:
                    session.merge(row)
                    self._remove_older(session, row)
            except BaseException:
                self.let_go(target)
                raise
            return self._as_file(row)
        finally:
            self._lock.release()

    def _remove_older(self, session: Session, new: ModelFileRow) -> None:
        """The same file from an earlier converter. Nobody asks for it again."""
        same = select(ModelFileRow).where(
            ModelFileRow.id != new.id,
            ModelFileRow.kind == new.kind,
            ModelFileRow.source_digest == new.source_digest,
            ModelFileRow.base_digest.is_not_distinct_from(new.base_digest),
            ModelFileRow.precision == new.precision,
            ModelFileRow.converter != new.converter,
        )
        for old in session.scalars(same).all():
            if self._delete(old):
                session.delete(old)

    def _known(self, key: str, is_cancelled: Callable[[], bool]) -> ModelFile | None:
        """The file from before, when it is still the one that the app made. All of it is read
        each time, because the date of a file proves nothing. The server then finds it in the
        memory, so little time is lost."""
        with self._read_session() as session:
            row = session.get(ModelFileRow, key)
        if row is None:
            return None
        place, is_ours = self._place(row), False
        try:
            if row.trained:
                self._readable.open(place.parent)
        except (OSError, SecurityError):
            return None  # Changed or cut off. It is made again.
        try:
            same_size = place.stat().st_size == row.size_bytes
            is_ours = same_size and _sha256(place, is_cancelled) == row.sha256
        except OSError:
            pass
        finally:
            if not is_ours:
                self.let_go(place)
        return self._as_file(row) if is_ours else None

    def _as_file(self, row: ModelFileRow) -> ModelFile:
        return ModelFile(
            path=self._place(row),
            sha256=row.sha256,
            size_bytes=row.size_bytes,
            precision=Precision(row.precision),
            converter=row.converter,
            reads=Reads(text=row.reads["text"], tokens=tuple(row.reads["tokens"]))
            if row.reads
            else None,
        )

    def _place(self, row: ModelFileRow) -> Path:
        name = row.id[:32]
        return self.folder / TRAINED / name / MODEL if row.trained else self.folder / f"{name}.gguf"

    def _delete(self, row: ModelFileRow) -> bool:
        place = self._place(row)
        return self._readable.delete(place.parent) if row.trained else _remove(place)

    def _need_space(self, needed: int) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.folder).free
        if free < needed + FREE_SPACE_LEFT:
            missing = (needed + FREE_SPACE_LEFT - free) / 1e9
            raise ServingError(
                "There is not enough space on the disk to prepare this model.",
                next_step=f"Free at least {missing:.1f} GB, then try again.",
            )

    # --- programs ---

    def _pack(self) -> InstalledPack:
        try:
            return self._compute().require_pack(PackKind.MODEL_SERVER)
        except ComputeError as error:
            raise ServingError(error.detail, next_step=error.next_step) from None

    def _run(
        self,
        pack: InstalledPack,
        program: str,
        arguments: Sequence[str],
        work: Path,
        is_cancelled: Callable[[], bool],
    ) -> None:
        output = work / "log.txt"
        output.unlink(missing_ok=True)
        try:
            running = self._compute().start_program(
                pack.kind,
                program,
                arguments,
                folder=work,
                log=output,
                used_by="the preparation of a model",
                environment={"HF_HOME": str(work), "HF_HUB_OFFLINE": "1"},
            )
        except ComputeError as error:
            raise ServingError(error.detail, next_step=error.next_step) from None
        while running.is_running():
            if is_cancelled():
                running.end()
                raise CancelledError
            time.sleep(self._look_every)
        if running.exit_code != 0:
            raise explain(running.exit_code, tail(output))


def check_source(
    source: LocalModel,
    is_cancelled: Callable[[], bool] = lambda: False,
    *,
    also_weights: bool = True,
) -> None:
    """Read each file again, and compare it with the digest from the download."""
    for path in source.folder.iterdir():
        ending = path.suffix.lower()
        if ending in NEVER and path.is_file():
            raise NotTrustedError(
                f"The folder of this model holds “{path.name}”. The app reads weights only as "
                "safetensors, and never runs code from a model.",
                next_step="Load the model again in the model catalogue.",
            )
        if ending in READ_BY_THE_CONVERTER and path.is_file() and path.name not in source.files:
            raise NotTrustedError(
                f"“{path.name}” was added to this model after its download.",
                next_step="Load the model again in the model catalogue.",
            )
    if not _weights(source.files):
        raise NotTrustedError("This model has no weights as safetensors.")
    for name, digest in source.files.items():
        if is_cancelled():
            raise CancelledError
        path = source.folder / name
        ending = path.suffix.lower()
        if ending not in READ_BY_THE_CONVERTER:
            continue
        if ending == ".safetensors" and not also_weights:
            continue
        if not path.is_file() or _sha256(path, is_cancelled) != digest:
            raise NotTrustedError(
                f"“{name}” of this model is missing or was changed.",
                next_step="Load the model again in the model catalogue.",
            )


def write_adapter(source: AdapterSource, config: Mapping[str, object], folder: Path) -> int:
    """Put the checked files of an adapter side by side. Returns the size of its weights."""
    folder.mkdir()
    digest = hashlib.sha256()
    weights = folder / "adapter_model.safetensors"
    with source.open_weights() as stream, weights.open("wb") as target:
        while block := stream.read(1 << 20):
            digest.update(block)
            target.write(block)
    if digest.hexdigest() != source.digest:
        raise NotTrustedError("The file of this adapter was changed after its training.")
    if source.is_from_mlx:
        from_mlx.rewrite(weights)
    (folder / "adapter_config.json").write_text(json.dumps(config), encoding="utf-8")
    return weights.stat().st_size


def _refused(what: str) -> NotSupportedError:
    return NotSupportedError(
        f"The model server cannot load this adapter, because it {what}.",
        next_step="Merge the adapter into its base model, and serve the merged weights.",
    )


def rank_and_alpha(config: Mapping[str, object]) -> tuple[int, float]:
    """The size and strength of an adapter. Refuses what neither llama.cpp nor vLLM can load."""
    if config.get("peft_type") != "LORA":
        raise _refused("is not a LoRA adapter")
    if config.get("use_dora"):
        raise _refused("uses DoRA")
    if config.get("modules_to_save"):
        raise _refused("replaces whole layers of the model")
    if config.get("bias") not in (None, "none"):
        raise _refused("also changes the bias values")
    rank, alpha = config.get("r"), config.get("lora_alpha")
    if not isinstance(rank, int) or not isinstance(alpha, int | float) or rank < 1:
        raise NotSupportedError(
            "The settings of this adapter are not complete.",
            next_step="Train the version again.",
        )
    return rank, alpha


def settings_for_llama_cpp(config: Mapping[str, object]) -> dict[str, object]:
    """The settings of an adapter as llama.cpp reads them. What it would silently ignore is
    refused, because the model would then answer differently from the one that was tested."""
    rank, alpha = rank_and_alpha(config)
    if config.get("rank_pattern") or config.get("alpha_pattern"):
        raise _refused("uses another rank for some layers")
    if config.get("use_rslora"):
        # PEFT scales by alpha ÷ √rank here, and llama.cpp always by alpha ÷ rank.
        alpha = alpha * math.sqrt(rank)
    return {**config, "lora_alpha": alpha, "base_model_name_or_path": None}


_SENTENCES = (
    (
        re.compile(rb"not supported!|pre-tokenizer was not recognized|Can not map tensor", re.I),
        "The model server does not know this type of model.",
    ),
    (
        re.compile(rb"Quant (method|format)|can't handle", re.I),
        "The model server cannot read weights that were already made smaller this way.",
    ),
)


_MEMORY = re.compile(
    rb"MemoryError|bad_alloc|not enough memory|out of (device )?memory|OutOfDeviceMemory"
    rb"|(failed|unable) to allocate",
    re.I,
)


def has_no_memory(exit_code: int | None, log: bytes) -> bool:
    """Linux ends the largest program with signal 9 when the memory is used up."""
    return exit_code in (-9, 137) or _MEMORY.search(log) is not None


def explain(exit_code: int | None, log: bytes) -> ServingError:
    """Known patterns only. The log is never copied, because it names files of the user."""
    if tool.REFUSED.encode() in log:
        return NotTrustedError(
            "This model asks to run its own code. The app never allows that.",
            next_step="Choose a model that needs no code of its own.",
        )
    for pattern, sentence in _SENTENCES:
        if pattern.search(log):
            return NotSupportedError(sentence)
    if b"No space left on device" in log or b"not enough space on the disk" in log:
        return _full_disk()
    if has_no_memory(exit_code, log):
        return ServingError(
            "The memory was not enough to prepare this model.",
            next_step="Close other programs, then try again.",
        )
    if re.search(rb"ModuleNotFoundError|ImportError|cannot open shared object", log):
        return ServingError(
            "The software for running models is not complete.",
            next_step="Open Compute, choose Add-on packs, then Repair.",
        )
    return ServingError(
        f"The model could not be prepared for the model server (code {exit_code}).",
        next_step="Try again. If it happens again, send the diagnostics file to support.",
    )


def _tool(pack: InstalledPack, script: str) -> list[str]:
    return ["-I", "-X", "utf8", str(Path(tool.__file__).resolve()), str(pack.programs[script])]


def _converter(pack: InstalledPack) -> str:
    return f"{pack.kind.value} {pack.version}, {OURS}"


def _read_check(file: Path) -> dict[str, object] | None:
    try:
        found = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # The converter does not know the tokenizer of this model.
    return found if isinstance(found, dict) else None


def _key(
    kind: str,
    source: str,
    base: str | None,
    precision: Precision,
    pack: InstalledPack,
    config: Mapping[str, object] | None = None,
) -> str:
    parts = [kind, source, base, precision.value, _converter(pack), config]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _weights(files: Mapping[str, str]) -> list[str]:
    return [name for name in files if name.lower().endswith(".safetensors")]


def _sha256(path: Path, is_cancelled: Callable[[], bool] = lambda: False) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1 << 22):
            if is_cancelled():
                raise CancelledError
            digest.update(block)
    return digest.hexdigest()


def tail(log: Path) -> bytes:
    """The end of a log. A program that crashes writes the reason last."""
    try:
        with log.open("rb") as file:
            file.seek(max(0, file.seek(0, os.SEEK_END) - LOG_BYTES))
            return file.read()
    except OSError:
        return b""


def _remove(place: Path) -> bool:
    """A file, or a folder with all that is in it."""
    try:
        if place.is_dir():
            shutil.rmtree(place)
        else:
            place.unlink(missing_ok=True)
    except OSError:
        log.warning("A file of a model that was deleted is still in use.")
        return False
    return True


def _patiently(action: Callable[[], object]) -> None:
    """Antivirus programs hold a new file for a moment on Windows."""
    for wait in (0.2, 0.4, 0.8, 1.6):
        try:
            action()
            return
        except PermissionError:
            time.sleep(wait)
    action()


def _full_disk() -> ServingError:
    return ServingError(
        "The disk is full.", next_step="Free some space, then start the model again."
    )


def disk_error(error: OSError) -> ServingError:
    if error.errno == 28 or getattr(error, "winerror", None) in (39, 112):
        return _full_disk()
    return ServingError(
        f"A file of the model cannot be read or written ({error.strerror or 'unknown reason'}).",
        next_step="Check that the drive is connected, then try again.",
    )
