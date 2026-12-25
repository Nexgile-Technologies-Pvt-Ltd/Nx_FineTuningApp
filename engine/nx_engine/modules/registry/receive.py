"""Reads an export back: the version, the datasets that it was trained on, and its test sets
(REG-9).

The ZIP file is kept for a short time, so that the user can look at it first and then decide. It
waits encrypted, like every other file of the workspace. While its files are looked at or taken in,
they lie readable in a folder that is removed at once afterwards, because the check of the weights
and the reading of the rows need files.
Every file is compared with the list before it is used.
"""

from __future__ import annotations

import heapq
import json
import logging
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import timedelta
from io import SEEK_END
from operator import itemgetter
from pathlib import Path
from typing import Any, BinaryIO, Protocol
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from nx_engine.contracts.datasets import (
    Datasets,
    DatasetsError,
    NewRow,
    Split,
    VersionState,
)
from nx_engine.contracts.evaluation import Evaluation, EvaluationError
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import (
    EXPORT_FORMAT,
    BaseModel,
    DatasetRef,
    ExportList,
    Imported,
    KeyState,
    ListedDataset,
    ListedFile,
    ListedTests,
    NewerExportError,
    NotAnExportError,
    ReceivedDataset,
    ReceivedExport,
    ReceivedTests,
    RegistryError,
    TeacherRef,
)
from nx_engine.core import artifacts, disks, host
from nx_engine.core import registry as modules
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.registry import crypto
from nx_engine.modules.registry.archive import Archive
from nx_engine.modules.registry.imports import Importer, ImportRequest
from nx_engine.modules.registry.ports import FileStore, is_plain_path
from nx_engine.modules.registry.service import RegistryService, for_workspace
from nx_engine.modules.registry.signing import SignedStatement

_log = logging.getLogger(__name__)

KEEP = timedelta(days=1)
"""How long a file waits for its decision (proposed)."""
_NO_LINE = "not-chosen-yet"
_NO_POSITION = 10**12
_NEW_ROW: TypeAdapter[NewRow] = TypeAdapter(NewRow)


class ImportGoneError(RegistryError):
    code = "registry.import_not_found"
    status = 404
    next_step = "Choose the file again."


class Receiver:
    def __init__(
        self,
        *,
        registry: RegistryService,
        files: FileStore,
        projects: Projects,
        datasets: Datasets,
        evaluation: Evaluation,
        folder: Path,
    ) -> None:
        """``folder``: where files are unpacked, one version at a time."""
        self._registry = registry
        self._importer = Importer(registry=registry, files=files)
        self._projects = projects
        self._datasets = datasets
        self._evaluation = evaluation
        self._folder = folder

    def read(self, file: Path | BinaryIO) -> ReceivedExport:
        """What the list of its content says. Quick, because no file in it is checked."""
        with Archive(file) as archive:
            content = _read_list(archive)
        signed = content.signature
        key_id = None if signed is None else crypto.key_id(signed.public_key)
        states = {key.id: key.state for key in self._registry.signer.list_keys()}
        return ReceivedExport(
            content=content,
            size_bytes=_size(file),
            key_fingerprint=None if key_id is None else crypto.fingerprint(key_id),
            key_state=None if key_id is None else states.get(key_id, KeyState.UNKNOWN),
        )

    def look(self, file: Path | BinaryIO) -> ReceivedExport:
        """Like ``read``, and every file of the version is checked too, so that nobody fills in
        a form for a file that ``take_in`` would refuse."""
        received = self.read(file)
        with self._open(file) as (content, extract):
            # The user chooses the line and writes the note later.
            self._importer.check(_request(content, _NO_LINE, "Not decided yet.", extract))
        return received

    def take_in(
        self,
        file: Path | BinaryIO,
        *,
        line_id: str,
        note: str,
        with_datasets: bool = True,
        with_tests: bool = True,
    ) -> Imported:
        """Registers the version as a candidate. The same export twice gives one version."""
        line = self._projects.require_writable(line_id)
        with self._open(file) as (content, extract):
            request = _request(content, line_id, note, extract)
            self._importer.check(request)  # before the datasets are stored
            datasets = []
            if with_datasets:
                datasets = [self._dataset(line, it, extract) for it in content.datasets]
                request = _with_datasets(request, content.datasets, datasets)
            version = self._importer.run(request)
            # Last, because a version that is refused must not leave test sets behind.
            # The newest version of a test set comes first, and the older ones are then left out.
            newest = sorted(content.tests, key=lambda it: -it.version) if with_tests else ()
            tests = [self._test_set(line, it, note, extract) for it in newest]
        return Imported(version=version, datasets=tuple(datasets), tests=tuple(tests))

    @contextmanager
    def _open(self, file: Path | BinaryIO) -> Iterator[tuple[ExportList, _Extract]]:
        """The content, and a way to take files out of it for as long as it is open."""
        self._folder.mkdir(parents=True, exist_ok=True)
        with Archive(file) as archive:
            content = _read_list(archive)
            needed = sum(it.size_bytes for it in content.files)
            disks.need_space(self._folder, 2 * needed + disks.NEEDED_FREE)
            with tempfile.TemporaryDirectory(dir=self._folder) as name:
                yield content, _Extract(archive, content.files, Path(name))

    def _dataset(
        self, line: ModelLine, listed: ListedDataset, extract: _Extract
    ) -> ReceivedDataset:
        name = f"{listed.name}, version {listed.number}"
        with suppress(DatasetsError, NotAvailableError):
            here = self._datasets.get_version(listed.version_id)
            if here.digest == listed.digest:
                return ReceivedDataset(name=name, version_id=here.id, has_same_digest=True)
        if listed.folder is None:
            return ReceivedDataset(
                name=name,
                version_id=None,
                has_same_digest=False,
                problem="Its rows are not in the export.",
            )
        draft_id = None
        try:
            draft = self._datasets.create_draft(
                project_id=line.project_id, name=listed.name, line_id=line.id
            )
            draft_id = draft.id
            self._datasets.add_rows(draft_id, _rows(listed, extract))
            found = self._datasets.freeze(draft_id)
        except (DatasetsError, NotAvailableError, NotAnExportError) as error:
            self._drop(draft_id)
            return ReceivedDataset(
                name=name, version_id=None, has_same_digest=False, problem=error.detail
            )
        if found.id != draft_id:  # the same rows are here already
            self._drop(draft_id)
        same = found.digest == listed.digest
        return ReceivedDataset(
            name=name,
            version_id=found.id,
            has_same_digest=same,
            problem=None if same else _why_different(listed),
        )

    def _test_set(
        self, line: ModelLine, listed: ListedTests, note: str, extract: _Extract
    ) -> ReceivedTests:
        name = f"{listed.name}, version {listed.version}"
        if listed.path is None:
            return ReceivedTests(
                name=name, test_set_id=None, problem="Its cases are not in the export."
            )
        try:
            for here in self._evaluation.list_test_sets(line.id):
                if here.name == listed.name:
                    return ReceivedTests(
                        name=name,
                        test_set_id=here.id,
                        problem="The model line has a test set with this name already, so it "
                        "was not added again.",
                    )
            with extract(listed.path).open(encoding="utf-8") as lines:
                made = self._evaluation.import_test_set(line.id, lines, note=note)
        except (EvaluationError, NotAvailableError, NotAnExportError) as error:
            return ReceivedTests(name=name, test_set_id=None, problem=error.detail)
        except UnicodeDecodeError:
            return ReceivedTests(name=name, test_set_id=None, problem="The file is damaged.")
        return ReceivedTests(name=name, test_set_id=made.id)

    def _drop(self, draft_id: str | None) -> None:
        if draft_id is None:
            return
        try:
            if self._datasets.get_version(draft_id).state is VersionState.DRAFT:
                self._datasets.delete_version(draft_id)
        except (DatasetsError, NotAvailableError) as error:
            _log.warning("The draft %s of an import stays: %s", draft_id, error.detail)


@dataclass(frozen=True, slots=True)
class Arriving:
    """A file that is on its way."""

    import_id: str
    target: Target


class Target(Protocol):
    def write(self, data: bytes, /) -> int: ...


class Inbox:
    """The files that the page sent. Each one waits here for the decision of the user. One that
    is not a complete export, or that no import would take, is removed at once."""

    def __init__(
        self,
        receiver: Receiver,
        folder: Path,
        cipher: Callable[[], artifacts.Cipher | None] = artifacts.cipher,
    ) -> None:
        """``cipher``: what encrypts the files of the workspace. On a team server it is the one for
        everybody, because the project is known only when somebody chooses the model line."""
        self._receiver = receiver
        self._folder = folder
        self._cipher = cipher

    @contextmanager
    def arriving(self) -> Iterator[Arriving]:
        """Write a file into it while it arrives. It stays only when all of it was written. Older
        ones that nobody wanted are removed."""
        self._tidy()
        number = new_id()
        path = self._folder / f"{number}.zip"
        try:
            with path.open("xb") as raw:
                locks = self._cipher()
                sealed = None if locks is None else locks.writer(raw)
                yield Arriving(number, sealed or raw)
                if sealed is not None:
                    sealed.finish(number)
        except BaseException:
            disks.remove(path)
            raise

    def _tidy(self) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        before = (utc_now() - KEEP).timestamp()
        for old in self._folder.glob("*.zip"):
            with suppress(OSError):  # another program may still read it
                if old.stat().st_mtime < before:
                    old.unlink()

    def read(self, import_id: str) -> ReceivedExport:
        with self._removed_when_refused(import_id, NotAnExportError) as file:
            return self._receiver.read(file)

    def look(self, import_id: str) -> ReceivedExport:
        with self._removed_when_refused(import_id, RegistryError) as file:
            return self._receiver.look(file)

    def take_in(
        self,
        import_id: str,
        *,
        line_id: str,
        note: str,
        with_datasets: bool = True,
        with_tests: bool = True,
    ) -> Imported:
        with self._opened(import_id) as file:
            done = self._receiver.take_in(
                file,
                line_id=line_id,
                note=note,
                with_datasets=with_datasets,
                with_tests=with_tests,
            )
        self.forget(import_id)
        return done

    def forget(self, import_id: str) -> None:
        disks.remove(self._path(import_id))

    def drop(self, import_id: str) -> None:
        """Like ``forget``, and it is fine when the file is gone already."""
        with suppress(ImportGoneError):
            self.forget(import_id)

    @contextmanager
    def _removed_when_refused(
        self, import_id: str, refusal: type[RegistryError]
    ) -> Iterator[BinaryIO]:
        try:
            with self._opened(import_id) as file:
                yield file
        except refusal:
            disks.remove(self._path(import_id))
            raise

    @contextmanager
    def _opened(self, import_id: str) -> Iterator[BinaryIO]:
        path = self._path(import_id)
        with path.open("rb") as raw:
            locks = self._cipher()
            if locks is None:
                yield raw
                return
            try:
                file = locks.reader(raw, path.stem)
            except (OSError, ValueError) as error:
                raise NotAnExportError("This file was changed after it arrived.") from error
            with file:
                yield file

    def _path(self, import_id: str) -> Path:
        path = self._folder / f"{UUID(import_id)}.zip"
        if not path.is_file():
            raise ImportGoneError("This file is not here any more.")
        return path


class _Extract:
    """Takes files out of the archive into a folder that is removed afterwards. The names in
    the archive are never used on the disk."""

    def __init__(self, archive: Archive, files: Sequence[ListedFile], folder: Path) -> None:
        self._archive = archive
        self.files = {file.path: file for file in files}
        self._folder = folder
        self._done: dict[str, Path] = {}

    def __call__(self, path: str) -> Path:
        if path not in self._done:
            listed = self.files.get(path)
            if listed is None:
                raise NotAnExportError(f"The list does not name the file “{path[:200]}”.")
            target = self._folder / f"{len(self._done)}.part"
            self._archive.extract(path, listed.sha256, listed.size_bytes, target)
            self._done[path] = target
        return self._done[path]


def _size(file: Path | BinaryIO) -> int:
    if isinstance(file, Path):
        return file.stat().st_size
    return file.seek(0, SEEK_END)


def _read_list(archive: Archive) -> ExportList:
    text = archive.read_list()
    try:
        found = json.loads(text)
        kind = found["format"]
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise NotAnExportError("The list of the content cannot be read.") from error
    if kind != EXPORT_FORMAT:
        if str(kind).startswith("nx.export/"):
            raise NewerExportError(f"This export has the format {str(kind)[:40]}.")
        raise NotAnExportError("This is not an export of a model version.")
    try:
        content = ExportList.model_validate(found)
    except ValidationError as error:
        where = ".".join(str(part) for part in error.errors()[0]["loc"])
        raise NotAnExportError(f"The list of the content is wrong at “{where}”.") from error
    if len({file.path.casefold() for file in content.files}) != len(content.files):
        raise NotAnExportError("The list of the content names a file twice.")
    for file in content.files:
        archive.require(file.path, file.size_bytes)
    return content


def _request(
    content: ExportList, line_id: str, note: str, extract: Callable[[str], Path]
) -> ImportRequest:
    version, signed = content.version, content.signature
    if not version.files:
        raise NotAnExportError(
            "This export holds no adapter and no weights, so there is no version to import.",
            next_step="Ask for an export with the adapter.",
        )
    for name in version.files:
        if not is_plain_path(name):
            raise NotAnExportError(f"The name “{name[:200]}” is not allowed in an export.")
    return ImportRequest(
        line_id=line_id,
        base=BaseModel(
            model_id=version.base.model_id,
            name=version.base.name,
            revision=version.base.revision,
            digest=version.base.digest,
            licence=version.base.licence,
        ),
        files={name: extract(path) for name, path in version.files.items()},
        owner_name=version.owner_name,
        note=note,
        method=version.method,
        datasets=[
            DatasetRef(dataset_version_id=it.version_id, digest=it.digest, role=it.role)
            for it in content.datasets
        ],
        teachers=[
            TeacherRef(model_id=it.model_id, name=it.name, terms_version=it.terms_version)
            for it in version.teachers
        ],
        settings=version.settings,
        precision=version.precision,
        trained_at=version.trained_at,
        signed=None
        if signed is None
        else SignedStatement(
            statement=signed.statement, signature=signed.signature, public_key=signed.public_key
        ),
    )


def _with_datasets(
    request: ImportRequest, listed: Sequence[ListedDataset], found: Sequence[ReceivedDataset]
) -> ImportRequest:
    """The version points to the datasets of this workspace, but only when they are the same
    rows. Otherwise the trace says that the dataset is not here."""
    refs = [
        DatasetRef(
            dataset_version_id=here.version_id
            if here.version_id is not None and here.has_same_digest
            else it.version_id,
            digest=it.digest,
            role=it.role,
        )
        for it, here in zip(listed, found, strict=True)
    ]
    return replace(request, datasets=refs)


def _why_different(listed: ListedDataset) -> str:
    if listed.rows_left_out:
        return (
            f"{listed.rows_left_out} rows are blind test cases, so they were not in the export. "
            "The digest is another one for that reason."
        )
    return "The digest is not the one of the export, so these are not exactly the same rows."


# Rows


def _rows(listed: ListedDataset, extract: _Extract) -> Iterator[NewRow]:
    """The export has one file for each split. The rows go back into the order that they had."""
    paths = [f"{listed.folder}/{split.value}.jsonl" for split in Split]
    readers = [
        _lines(path, extract(path), n * _NO_POSITION)
        for n, path in enumerate(paths, start=1)
        if path in extract.files
    ]
    for _, path, number, record in heapq.merge(*readers, key=itemgetter(0)):
        try:
            yield _NEW_ROW.validate_python(_new_row(record))
        except (ValidationError, KeyError, TypeError, AttributeError) as error:
            raise NotAnExportError(f"Line {number} of “{path}” is not a row.") from error


def _lines(path: str, file: Path, start: int) -> Iterator[tuple[int, str, int, dict[str, Any]]]:
    """An export from before rows had a position gives one split after the other."""
    with file.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, start=1):
            try:
                record = json.loads(line)
                position = int(record.get("position", start + number))
            except (ValueError, TypeError, AttributeError, RecursionError) as error:
                raise NotAnExportError(f"Line {number} of “{path}” is not a row.") from error
            yield position, path, number, record


def _new_row(record: dict[str, Any]) -> dict[str, Any]:
    row = dict(record)
    for part in ("messages", "chosen", "rejected"):
        row[part] = [_message(message) for message in record.get(part, ())]
    if record.get("tools") is not None and not isinstance(record["tools"], str):
        row["tools"] = json.dumps(record["tools"], ensure_ascii=False)
    return row


def _message(message: dict[str, Any]) -> dict[str, Any]:
    calls = message.get("tool_calls") or ()
    return {
        **message,
        "tool_calls": [
            {
                "id": call["id"],
                "name": call["function"]["name"],
                "arguments": call["function"]["arguments"],
            }
            for call in calls
        ],
    }


def receiver() -> Receiver:
    """The receiver of the open workspace."""
    return Receiver(
        registry=for_workspace(),
        files=artifacts,
        projects=modules.get(Projects),
        datasets=modules.get(Datasets),
        evaluation=modules.get(Evaluation),
        folder=_folder(),
    )


def inbox() -> Inbox:
    return Inbox(receiver(), _folder())


def _folder() -> Path:
    return host.workspace().temp / "imports"
