"""Brings adapters and weights from outside into the registry.

Nothing from outside is trusted. The files are checked before they are stored, and the
version cannot be loaded until its signature is known or the user accepts it.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from nx_engine.contracts.registry import (
    BaseModel,
    DatasetRef,
    FileRole,
    InvalidVersionError,
    Method,
    NewVersion,
    RegistryError,
    TeacherRef,
    Version,
    VersionFile,
    VersionOrigin,
)
from nx_engine.modules.registry.ports import FileStore
from nx_engine.modules.registry.runs import file_role
from nx_engine.modules.registry.service import RegistryService, check_new_version
from nx_engine.modules.registry.signing import SignedStatement, check_received_files

MAX_HEADER_BYTES = 100_000_000
"""The limit that the safetensors format sets for its header."""
MAX_CONFIG_BYTES = 5_000_000


class UnsafeFileError(RegistryError):
    code = "registry.unsafe_file"
    status = 422
    next_step = "Ask the sender for a safetensors file, and do not open this one with other tools."


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportRequest:
    line_id: str
    base: BaseModel
    files: Mapping[str, Path]
    """The file name in the version, and where the file is now."""
    owner_name: str
    note: str
    """Where it came from."""
    method: Method = Method.OTHER
    datasets: Sequence[DatasetRef] = ()
    teachers: Sequence[TeacherRef] = ()
    settings: Mapping[str, str | int | float | bool | None] | None = None
    precision: str | None = None
    trained_at: datetime | None = None
    signed: SignedStatement | None = None


class Importer:
    def __init__(self, *, registry: RegistryService, files: FileStore) -> None:
        self._registry = registry
        self._files = files

    def check(self, request: ImportRequest) -> NewVersion:
        """Everything that can be refused is refused here, before anything is stored."""
        if not request.note.strip():
            raise InvalidVersionError("The field “note” is empty. Say where the files came from.")
        described = []
        for name, path in request.files.items():
            check_file(name, path)
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            described.append(
                VersionFile(
                    name=name,
                    digest=digest,
                    size_bytes=path.stat().st_size,
                    role=file_role(name),
                )
            )
        new = NewVersion(
            line_id=request.line_id,
            run_id="import-" + _import_key(request, described),
            base=request.base,
            method=request.method,
            datasets=request.datasets,
            files=described,
            owner_name=request.owner_name,
            origin=VersionOrigin.IMPORT,
            teachers=request.teachers,
            settings=request.settings or {},
            precision=request.precision,
            trained_at=request.trained_at,
            note=request.note,
        )
        check_new_version(new)
        if request.signed is not None:
            check_received_files(new.base, described, request.signed)
        return new

    def run(self, request: ImportRequest) -> Version:
        """Checks and stores the files, and registers one candidate, marked as an import.

        It gets a signature only when it came with one of a trusted key. Otherwise the user
        confirms the key, or accepts the version with a reason."""
        new = self.check(request)
        project_id = self._registry.project_of(request.line_id)
        for file in new.files:
            with request.files[file.name].open("rb") as stream:
                stored = self._files.put(
                    stream,
                    "weights" if _is_weights(file) else "model_config",
                    size=file.size_bytes,
                    project_id=project_id,
                )
            if stored != file.digest:
                raise UnsafeFileError(
                    f"The file “{file.name}” changed while it was read.",
                    next_step="Close the program that writes to it, then import it again.",
                )
        version = self._registry.register(new)
        if request.signed is not None and not self._registry.signer.is_received(version.id):
            self._registry.signer.receive(version.id, request.signed)
        return version


def check_file(name: str, path: Path) -> None:
    """Refuses a file that is not what its name says, or that could make a library import
    code. Raises UnsafeFileError."""
    role = file_role(name)
    if name.lower().endswith(".safetensors"):
        with path.open("rb") as stream:
            _check_safetensors(name, stream, path.stat().st_size)
    elif role in (FileRole.ADAPTER, FileRole.WEIGHTS):
        raise UnsafeFileError(f"The weights “{name}” are not a safetensors file.")
    elif name.lower().endswith(".json"):
        config = _read_json(name, path)
        if role in (FileRole.ADAPTER_CONFIG, FileRole.CONFIG) and isinstance(config, dict):
            _check_config(name, config)


def _check_safetensors(name: str, stream: BinaryIO, size: int) -> None:
    """https://github.com/huggingface/safetensors#format: eight bytes with the length of the
    header, a header in JSON, then the numbers."""
    first = stream.read(8)
    length = struct.unpack("<Q", first)[0] if len(first) == 8 else 0
    if not 2 <= length <= min(MAX_HEADER_BYTES, size - 8):
        raise UnsafeFileError(f"The file “{name}” is not a safetensors file, or it is cut off.")
    try:
        header = json.loads(stream.read(length))
        ends = [entry["data_offsets"][1] for key, entry in header.items() if key != "__metadata__"]
        fits = bool(ends) and max(ends) == size - 8 - length
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        fits = False
    if not fits:
        raise UnsafeFileError(f"The header of “{name}” does not fit its content.")


def _read_json(name: str, path: Path) -> object:
    if path.stat().st_size > MAX_CONFIG_BYTES and file_role(name) is not FileRole.TOKENIZER:
        raise UnsafeFileError(f"The file “{name}” is far too large for settings.")
    try:
        return json.loads(path.read_bytes())
    except (ValueError, RecursionError) as error:
        raise UnsafeFileError(f"The file “{name}” is not valid JSON.") from error


def _check_config(name: str, config: Mapping[str, object]) -> None:
    """PEFT and Transformers can import a Python package that these fields name. See
    docs/decisions/E17.5.md for the places in their source."""
    if config.get("auto_map"):
        raise UnsafeFileError(f"The file “{name}” asks to run code that came with the model.")
    mapping = config.get("auto_mapping")
    if mapping:
        library = mapping.get("parent_library") if isinstance(mapping, dict) else None
        if not (isinstance(library, str) and (library + ".").startswith("transformers.")):
            raise UnsafeFileError(f"The file “{name}” asks to load the library “{library}”.")
    if config.get("megatron_config") or config.get("megatron_core") not in (
        None,
        "megatron.core",
    ):
        raise UnsafeFileError(f"The file “{name}” asks to load a library for Megatron.")


def _is_weights(file: VersionFile) -> bool:
    return file.role in (FileRole.ADAPTER, FileRole.WEIGHTS)


def _import_key(request: ImportRequest, files: Sequence[VersionFile]) -> str:
    """The same files for the same line are the same import."""
    parts = [request.line_id, request.base.digest]
    parts += [f"{f.name}:{f.digest}" for f in sorted(files, key=lambda f: f.name)]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:40]
