"""Finds the files of a model, and refuses those that must not be loaded.

Every load goes through `Sources.find`: the licence gate of the catalogue, then
`registry.check_load` with the signature, the digests, the base model and the release.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import BinaryIO, Protocol

from nx_engine.contracts import catalogue as models
from nx_engine.contracts import registry as versions
from nx_engine.contracts.catalogue import Catalogue, LocalModel
from nx_engine.contracts.registry import FileRole, LoadPurpose, Registry, weights_digest
from nx_engine.contracts.serving import (
    LicenceRefusedError,
    ModelNotFoundError,
    ModelRef,
    NotReleasedError,
    NotTrustedError,
    Purpose,
    ServingError,
)
from nx_engine.core.errors import AppError
from nx_engine.modules.serving import from_mlx
from nx_engine.modules.serving.conversion import (
    READ_BY_THE_CONVERTER,
    AdapterSource,
    TrainedModel,
)
from nx_engine.modules.serving.engines import Weights
from nx_engine.modules.serving.forms import Form
from nx_engine.modules.serving.sizes import Shape, count_parameters, read_shape
from nx_engine.modules.serving.tensor_files import open_binary


class OpenFile(Protocol):
    """`artifacts.open`. On a team server each project has files of its own (NFR-4)."""

    def __call__(self, digest: str, *, project_id: str | None = None) -> BinaryIO: ...


type FormOf = Callable[[versions.Version], Form | None]

_PURPOSES = {
    Purpose.PRODUCTION: LoadPurpose.PRODUCTION,
    Purpose.EVALUATION: LoadPurpose.EVALUATION,
    Purpose.TEST_CHAT: LoadPurpose.CHAT,
    Purpose.GUARDRAIL: LoadPurpose.EVALUATION,
}
_SMALL_FILE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class Source:
    """A model that may be loaded now, for one purpose."""

    ref: ModelRef
    name: str
    line_id: str | None = None
    weights_digest: str
    """Of the base model, or of the merged weights. Endpoints that share it share a server."""
    shape: Shape
    weights: Weights
    """The folder with the safetensors files. It may be there only inside the `with` block."""
    adapter: AdapterSource | None = None
    adapter_bytes: int = 0
    form: Form | None = None
    """Set when this version has a form already. Then it runs in this one or not at all."""


@dataclass(frozen=True, slots=True, kw_only=True)
class NamedFile:
    """One file, under the name that a model server expects."""

    name: str
    sha256: str
    size: int
    open: Callable[[], BinaryIO] = field(repr=False)


class Sources:
    def __init__(
        self,
        catalogue: Callable[[], Catalogue],
        registry: Callable[[], Registry],
        open_file: OpenFile,
        folder: Path,
        form_of: FormOf = lambda version: None,
    ) -> None:
        self._catalogue = catalogue
        self._registry = registry
        self._open_file = open_file
        self._folder = folder
        self._form_of = form_of

    def find(self, ref: ModelRef, purpose: Purpose) -> Source:
        """Raises NotReleasedError, NotTrustedError, LicenceRefusedError and
        ModelNotFoundError, before anything is loaded."""
        if ref.version_id is not None:
            return self._version(ref, ref.version_id, purpose)
        assert ref.base_model_id is not None
        if purpose is Purpose.PRODUCTION:
            raise NotReleasedError(
                "Only a version from the registry can answer real users, not a base model.",
                next_step="Train a version, evaluate it and release it.",
            )
        self._ask_licence(ref.base_model_id)
        base = self._local(ref.base_model_id)
        return Source(
            ref=ref,
            name=ref.base_model_id,
            weights_digest=base.weights_digest,
            shape=_shape_of(base),
            weights=lambda: nullcontext(base),
        )

    def _version(self, ref: ModelRef, version_id: str, purpose: Purpose) -> Source:
        registry = self._registry()
        try:
            version = registry.get(version_id)
        except versions.VersionNotFoundError as error:
            raise ModelNotFoundError(error.detail, next_step=error.next_step) from None
        self._ask_licence(version_id, project_id=version.project_id, line_id=version.line_id)
        base = self._local(version.base.model_id) if version.is_adapter else None
        try:
            permit = registry.check_load(
                version_id,
                _PURPOSES[purpose],
                base_digest=base.weights_digest if base else None,
            )
        except versions.NotReleasedError as error:
            raise NotReleasedError(error.detail, next_step=error.next_step) from None
        except (versions.LoadRefusedError, versions.VersionDamagedError) as error:
            raise NotTrustedError(error.detail, next_step=error.next_step) from None
        except versions.RegistryError as error:
            raise ServingError(error.detail, next_step=error.next_step) from None
        by_role = {file.role: file for file in permit.files}
        if base is None:
            files = [
                file
                for file in permit.files
                if file.role in (FileRole.WEIGHTS, FileRole.CONFIG, FileRole.TOKENIZER)
            ]
            return self._merged(ref, version, files)
        adapter = by_role.get(FileRole.ADAPTER)
        config = by_role.get(FileRole.ADAPTER_CONFIG)
        if adapter is None or config is None:
            raise NotTrustedError("This version has no complete adapter.")
        settings = self._json(config.digest, version.project_id)
        is_from_mlx = from_mlx.is_from_mlx(settings)
        return Source(
            ref=ref,
            name=version.name,
            line_id=version.line_id,
            weights_digest=base.weights_digest,
            shape=_shape_of(base),
            weights=lambda: nullcontext(base),
            adapter=AdapterSource(
                digest=adapter.digest,
                open_weights=lambda: self._open_file(adapter.digest, project_id=version.project_id),
                config=from_mlx.as_peft(settings) if is_from_mlx else settings,
                is_from_mlx=is_from_mlx,
            ),
            adapter_bytes=adapter.size_bytes,
            form=self._form_of(version),
        )

    def shape_of(self, version: versions.Version) -> Shape:
        """How large it is, for a plan. Loading it needs `find`."""
        if version.is_adapter:
            return _shape_of(self._local(version.base.model_id))
        weights = [file for file in version.files if file.role is FileRole.WEIGHTS]
        config = next((file for file in version.files if file.name == "config.json"), None)
        if not weights or config is None:
            raise NotTrustedError("This version has no complete weights.")
        try:
            return self._shape(version, weights, config)
        except AppError as error:
            raise NotTrustedError(
                "A file of this version is missing.",
                next_step="Restore it from a backup, or choose another version.",
            ) from error

    def adapter_settings(self, version: versions.Version) -> Mapping[str, object] | None:
        """As PEFT writes them, whichever program has trained it. None for merged weights."""
        config = next((it for it in version.files if it.role is FileRole.ADAPTER_CONFIG), None)
        if config is None:
            return None
        settings = self._json(config.digest, version.project_id)
        return from_mlx.as_peft(settings) if from_mlx.is_from_mlx(settings) else settings

    def files_of(self, version: versions.Version) -> tuple[NamedFile, ...]:
        """The files that a model server reads: of merged weights, or of the base model of an
        adapter. Nothing here is checked: `find` does that, and who reads a file compares its
        digest."""
        if version.is_adapter:
            base = self._local(version.base.model_id)
            try:
                return tuple(
                    NamedFile(
                        name=name,
                        sha256=digest,
                        size=(base.folder / name).stat().st_size,
                        open=partial(open_binary, base.folder / name),
                    )
                    for name, digest in base.files.items()
                    if Path(name).suffix.lower() in READ_BY_THE_CONVERTER
                )
            except OSError:
                raise NotTrustedError(
                    "A file of this model is missing.",
                    next_step="Load the model again in the model catalogue.",
                ) from None
        return tuple(
            NamedFile(
                name=file.name,
                sha256=file.digest,
                size=file.size_bytes,
                open=partial(self._open_file, file.digest, project_id=version.project_id),
            )
            for file in version.files
            if file.role in (FileRole.WEIGHTS, FileRole.CONFIG, FileRole.TOKENIZER)
            and Path(file.name).suffix.lower() in READ_BY_THE_CONVERTER
        )

    def _shape(
        self,
        version: versions.Version,
        weights: list[versions.VersionFile],
        config: versions.VersionFile,
    ) -> Shape:
        parameters = 0
        for file in weights:
            with self._open_file(file.digest, project_id=version.project_id) as stream:
                parameters += count_parameters(stream)
        return read_shape(self._json(config.digest, version.project_id), parameters)

    def _merged(
        self, ref: ModelRef, version: versions.Version, files: list[versions.VersionFile]
    ) -> Source:
        weights = [file for file in files if file.role is FileRole.WEIGHTS]
        config = next((file for file in files if file.name == "config.json"), None)
        if not weights or config is None:
            raise NotTrustedError("This version has no complete weights.")
        digest = weights_digest({file.name: file.digest for file in weights})

        @contextmanager
        def folder() -> Iterator[LocalModel]:
            """The converter needs the files side by side, under their own names."""
            self._folder.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix="work-", dir=self._folder))
            # The converter writes the name of the folder into the GGUF file. With the same name
            # each time, the same weights give the same file.
            place = work / "model"
            place.mkdir()
            try:
                for file in files:
                    if Path(file.name).name != file.name:
                        raise NotTrustedError("A file of this version has a name with a folder.")
                    with (
                        self._open_file(file.digest, project_id=version.project_id) as stream,
                        (place / file.name).open("wb") as t,
                    ):
                        shutil.copyfileobj(stream, t, 1 << 20)
                yield TrainedModel(
                    model_id=version.id,
                    folder=place,
                    revision=digest,
                    files={file.name: file.digest for file in files},
                    weights_digest=digest,
                )
            finally:
                shutil.rmtree(work, ignore_errors=True)

        return Source(
            ref=ref,
            name=version.name,
            line_id=version.line_id,
            weights_digest=digest,
            shape=self._shape(version, weights, config),
            weights=folder,
            form=self._form_of(version),
        )

    def _ask_licence(
        self, model_id: str, *, project_id: str | None = None, line_id: str | None = None
    ) -> None:
        answer = self._catalogue().licence_check(
            model_id, models.Purpose.BASE, project_id=project_id, line_id=line_id
        )
        if not answer.allowed:
            raise LicenceRefusedError(answer.reason, next_step=answer.next_step)

    def _local(self, model_id: str) -> LocalModel:
        try:
            return self._catalogue().local_files(model_id)
        except models.CatalogueError as error:
            raise ModelNotFoundError(error.detail, next_step=error.next_step) from None

    def _json(self, digest: str, project_id: str) -> Mapping[str, object]:
        with self._open_file(digest, project_id=project_id) as stream:
            return _parse(stream.read(_SMALL_FILE_BYTES))


def _shape_of(model: LocalModel) -> Shape:
    parameters = 0
    try:
        for name in model.files:
            if name.lower().endswith(".safetensors"):
                with (model.folder / name).open("rb") as stream:
                    parameters += count_parameters(stream)
        config = _parse((model.folder / "config.json").read_bytes())
    except OSError:
        raise NotTrustedError(
            "A file of this model is missing.",
            next_step="Load the model again in the model catalogue.",
        ) from None
    return read_shape(config, parameters)


def _parse(data: bytes) -> Mapping[str, object]:
    try:
        found = json.loads(data)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise NotTrustedError("The description of this model cannot be read.")
    return found
