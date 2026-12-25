"""Makes one ZIP file of a version with everything that belongs to it (REG-9).

First everything is put together and stored, so that the size and all digests are known before
the user chooses a place. Then the file is sent. The base model is not copied for this, because
it can be very large. It is read from its folder, and compared with its digests on the way.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import BinaryIO, cast

import yaml
from pydantic import TypeAdapter
from sqlalchemy.orm import Session

from nx_engine import __version__
from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    Licence,
    LicenceClass,
    LocalModel,
    ModelEntry,
)
from nx_engine.contracts.datasets import (
    Datasets,
    DatasetsError,
    ExportFormat,
    FormatNotPossibleError,
)
from nx_engine.contracts.evaluation import (
    BlindState,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    TestSet,
)
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import (
    DatasetRef,
    FileRole,
    Health,
    InvalidVersionError,
    RegistryError,
    Version,
    VersionDamagedError,
)
from nx_engine.contracts.security import LOCAL_USER, Actor, Audit, AuditCategory, Security
from nx_engine.core import artifacts, db
from nx_engine.core import registry as modules
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.registry import export_texts
from nx_engine.modules.registry.archive import LIST_NAME, Entry, zip_stream
from nx_engine.modules.registry.export_list import (
    FORMAT,
    ExportList,
    FileKind,
    ListedBase,
    ListedDataset,
    ListedFile,
    ListedLicence,
    ListedSignature,
    ListedTeacher,
    ListedTests,
    ListedVersion,
    NotInExport,
)
from nx_engine.modules.registry.export_texts import folder_name
from nx_engine.modules.registry.imports import MAX_CONFIG_BYTES
from nx_engine.modules.registry.models import ExportRow
from nx_engine.modules.registry.ports import Clock, FileStore, OpenSession, TestSetFiles, one_line
from nx_engine.modules.registry.service import RegistryService, for_workspace

_KIND = "exports"
_MAX_RUNS = 200
_IN_MEMORY = 8 * 1024 * 1024


class ExportNotFoundError(RegistryError):
    code = "registry.export_not_found"
    status = 404
    next_step = "Open the version and make the export again."


@dataclass(frozen=True, slots=True, kw_only=True)
class Wanted:
    """The adapter, the results and the settings are always in an export."""

    base: bool = False
    datasets: bool = True
    tests: bool = True
    blind_reason: str | None = None
    """Set only after the user was warned. The blind cases are then used up for good."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Part:
    """What the user can choose, and why something cannot be in the export."""

    name: str
    size_bytes: int | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Choice:
    """What an export of a version can hold."""

    model: tuple[Part, ...]
    base: Part
    datasets: tuple[Part, ...]
    tests: tuple[TestSet, ...]
    tests_reason: str | None
    can_open_blind: bool
    licences: tuple[ListedLicence, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Export:
    id: str
    version_id: str
    file_name: str
    size_bytes: int
    """Of all files together. The ZIP file is not larger, apart from its list of names."""
    content: ExportList
    made_at: datetime


@dataclass(slots=True)
class _Bundle:
    """The files of an export while it is put together."""

    store: FileStore
    files: list[ListedFile] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    """For each file "store", or the name of a file in the folder of the base model."""
    left_out: list[NotInExport] = field(default_factory=list)

    def add(self, path: str, digest: str, size: int, kind: FileKind, place: str = "store") -> None:
        self.files.append(ListedFile(path=path, sha256=digest, size_bytes=size, kind=kind))
        self.places.append(place)

    def add_bytes(self, path: str, content: bytes, kind: FileKind) -> None:
        self.add(path, self.store.put(BytesIO(content), _KIND), len(content), kind)

    def add_lines(self, path: str, lines: Iterable[str], kind: FileKind) -> None:
        with SpooledTemporaryFile(max_size=_IN_MEMORY) as file:
            for line in lines:
                file.write(line.encode() + b"\n")
            size = file.tell()
            file.seek(0)
            self.add(path, self.store.put(cast(BinaryIO, file), _KIND, size=size), size, kind)

    def leave_out(self, what: str, reason: str) -> None:
        self.left_out.append(NotInExport(what=what, reason=reason))


class Exporter:
    def __init__(
        self,
        *,
        registry: RegistryService,
        session: OpenSession,
        read_session: OpenSession,
        files: FileStore,
        projects: Projects,
        catalogue: Catalogue,
        datasets: Datasets,
        evaluation: Evaluation,
        audit: Audit,
        clock: Clock = utc_now,
    ) -> None:
        self._registry = registry
        self._session = session
        self._read = read_session
        self._files = files
        self._projects = projects
        self._catalogue = catalogue
        self._datasets = datasets
        self._evaluation = evaluation
        self._audit = audit
        self._clock = clock

    # What can be in it

    def choice(self, version_id: str) -> Choice:
        version = self._registry.get(version_id)
        entry = self._entry(version)
        base, base_reason = self._base(version, entry)
        weights_reason = _why_no_weights(entry)
        return Choice(
            model=tuple(
                Part(
                    name=file.name,
                    size_bytes=file.size_bytes,
                    reason=weights_reason if file.role is FileRole.WEIGHTS else None,
                )
                for file in version.files
            ),
            base=Part(
                name=version.base.name,
                size_bytes=sum(size for _, size in _sizes(base)) if base else None,
                reason=base_reason,
            ),
            datasets=tuple(self._dataset_part(ref) for ref in version.datasets),
            tests=tuple(self._test_sets(version, self._runs(version))),
            tests_reason=None if self._test_files() else _NO_TESTS,
            can_open_blind=self._can_open_blind(),
            licences=tuple(self._licences(version, entry)),
        )

    def _dataset_part(self, ref: DatasetRef) -> Part:
        try:
            found = self._datasets.get_version(ref.dataset_version_id)
        except (DatasetsError, NotAvailableError) as error:
            return Part(name=ref.dataset_version_id, reason=error.detail)
        return Part(name=f"{found.dataset_name}, version {found.number}")

    def _test_files(self) -> TestSetFiles | None:
        """The calls that hand out test cases, when ``evaluation`` has them."""
        found = getattr(self._evaluation, "export_test_set", None)
        return cast(TestSetFiles, self._evaluation) if callable(found) else None

    def _can_open_blind(self) -> bool:
        return callable(getattr(self._test_files(), "open_blind", None))

    def _entry(self, version: Version) -> ModelEntry | None:
        try:
            return self._catalogue.get_model(version.base.model_id)
        except (CatalogueError, NotAvailableError):
            return None

    def _base(
        self, version: Version, entry: ModelEntry | None
    ) -> tuple[LocalModel | None, str | None]:
        """The base model on this computer, or why it is not in the export."""
        if reason := _why_no_weights(entry):
            return None, reason
        try:
            local = self._catalogue.local_files(version.base.model_id)
        except (CatalogueError, NotAvailableError) as error:
            return None, error.detail
        if local.weights_digest.removeprefix("sha256:") != version.base.digest:
            return None, "The base model on this computer is not the one of the training."
        return local, None

    def _runs(self, version: Version) -> list[EvaluationRun]:
        try:
            runs = self._evaluation.list_runs(
                version.line_id, version_id=version.id, limit=_MAX_RUNS
            )
        except (EvaluationError, NotAvailableError):
            return []
        return [run for run in runs if run.is_finished]

    def _test_sets(self, version: Version, runs: Iterable[EvaluationRun]) -> list[TestSet]:
        """Those that this version was tested with, and those that its line uses now."""
        found: dict[tuple[str, int], TestSet] = {}
        try:
            for run in runs:
                key = (run.test_set_id, run.test_set_version)
                if key not in found:
                    found[key] = self._evaluation.get_test_set(key[0], version=key[1])
            for test_set in self._evaluation.list_test_sets(version.line_id):
                found.setdefault((test_set.id, test_set.version), test_set)
        except (EvaluationError, NotAvailableError):
            pass
        return sorted(found.values(), key=lambda t: (t.name, t.version))

    def _licences(self, version: Version, entry: ModelEntry | None) -> Iterator[ListedLicence]:
        if entry is None:
            return
        for step in self._catalogue.licence_chain(entry.id):
            for licence, what in (
                (step.weights_licence, "the weights"),
                (step.code_licence, "the code"),
            ):
                if licence is not None:
                    yield _licence(licence, f"{step.model_name}, {what}")
        for licence in entry.further_terms:
            yield _licence(licence, f"{entry.name}, further terms")

    # Making it

    def prepare(self, version_id: str, wanted: Wanted, *, actor: Actor = LOCAL_USER) -> Export:
        """Puts everything together. Nothing is sent yet, and the size is known afterwards."""
        if wanted.blind_reason is not None and not (wanted.tests and wanted.blind_reason.strip()):
            raise InvalidVersionError(
                "The blind cases need the test sets and a reason.",
                next_step="Write why the blind cases have to leave the app.",
            )
        if wanted.blind_reason is not None and not self._can_open_blind():
            raise InvalidVersionError(
                "The part for tests cannot open its blind cases for an export yet.",
                next_step="Make the export without them. The open cases can be in it.",
            )
        version = self._registry.check_files(version_id)
        if version.health is Health.DAMAGED:
            raise VersionDamagedError(f"{version.name} cannot be exported. {version.health_reason}")
        line = self._projects.get_line(version.line_id)
        entry = self._entry(version)
        at = self._clock()
        bundle = _Bundle(self._files)
        names = self._add_model(bundle, version, entry)
        has_base = wanted.base and self._add_base(bundle, version, entry)
        datasets = [self._add_dataset(bundle, ref, wanted.datasets) for ref in version.datasets]
        runs = self._runs(version)
        for run in runs:
            result = TypeAdapter(EvaluationRun).dump_json(run, indent=2)
            bundle.add_bytes(f"evaluations/{run.id}.json", result, FileKind.EVALUATION)
        # Opening the blind cases cannot be taken back, so everything that can fail comes first.
        tests = self._add_tests(bundle, self._test_sets(version, runs), wanted)
        signed = self._registry.signer.newest_signature(version.id)
        content = ExportList(
            format=FORMAT,
            made_at=at,
            made_with=f"Nx FineTuningApp {__version__}",
            sample_data=(entry is not None and entry.sample_data)
            or bool(version.settings.get("sample"))
            or self._has_sample_rows(version),
            version=_listed(version, line, entry, names),
            signature=signed
            and ListedSignature(
                statement=signed.statement, signature=signed.signature, public_key=signed.public_key
            ),
            datasets=datasets,
            tests=tests,
            licences=list(self._licences(version, entry)),
            left_out=bundle.left_out,
            files=bundle.files,
        )
        self._add_settings(bundle, content.version)
        bundle.add_bytes(
            "README.md",
            export_texts.guide(content, has_base=has_base, rank=self._rank(version)).encode(),
            FileKind.GUIDE,
        )
        bundle.add_bytes("LICENCES.md", export_texts.licences(content).encode(), FileKind.GUIDE)
        content = content.model_copy(update={"files": bundle.files})
        return self._save(version, line, content, bundle, wanted, at, actor)

    def _has_sample_rows(self, version: Version) -> bool:
        for ref in version.datasets:
            try:
                if self._datasets.get_version(ref.dataset_version_id).sample_data:
                    return True
            except (DatasetsError, NotAvailableError):
                continue
        return False

    def _rank(self, version: Version) -> int | None:
        """The rank of the adapter. A server has to know it before it starts."""
        for file in version.files:
            if file.role is FileRole.ADAPTER_CONFIG:
                with self._files.open(file.digest) as stream:
                    try:
                        rank = json.loads(stream.read(MAX_CONFIG_BYTES)).get("r")
                    except (ValueError, AttributeError):
                        break
                return rank if isinstance(rank, int) else None
        return None

    def _add_model(
        self, bundle: _Bundle, version: Version, entry: ModelEntry | None
    ) -> dict[str, str]:
        """Returns where each file of the version is. The files of an adapter stay together,
        because that is the folder that other tools open."""
        folder, kind = (
            ("adapter", FileKind.ADAPTER) if version.is_adapter else ("model", FileKind.MODEL)
        )
        reason = _why_no_weights(entry)
        names = {}
        for file in version.files:
            if file.role is FileRole.WEIGHTS and reason:
                bundle.leave_out(file.name, f"These weights hold the base model. {reason}")
                continue
            path = f"{folder}/{file.name}"
            if file.role is FileRole.RUN_FILE:
                path = f"settings/{file.name}"
                bundle.add(path, file.digest, file.size_bytes, FileKind.SETTINGS)
            else:
                bundle.add(path, file.digest, file.size_bytes, kind)
            names[file.name] = path
        return names

    def _add_base(self, bundle: _Bundle, version: Version, entry: ModelEntry | None) -> bool:
        local, reason = self._base(version, entry)
        if local is None:
            bundle.leave_out(f"The base model {version.base.name}", reason or "")
            return False
        for name, size in _sizes(local):
            bundle.add(f"base/{name}", local.files[name], size, FileKind.BASE, place=name)
        return True

    def _add_dataset(self, bundle: _Bundle, ref: DatasetRef, wanted: bool) -> ListedDataset:
        listed = ListedDataset(
            version_id=ref.dataset_version_id,
            name=ref.dataset_version_id,
            number=0,
            role=ref.role,
            digest=ref.digest,
            row_count=0,
            folder=None,
        )
        try:
            found = self._datasets.get_version(ref.dataset_version_id)
        except (DatasetsError, NotAvailableError) as error:
            bundle.leave_out(f"The dataset {ref.dataset_version_id}", error.detail)
            return listed
        name = f"{found.dataset_name}, version {found.number}"
        listed = listed.model_copy(
            update={
                "name": found.dataset_name,
                "number": found.number,
                "row_count": found.row_count,
            }
        )
        if not wanted:
            bundle.leave_out(name, "The person who made the export did not want it in there.")
            return listed
        folder = f"datasets/{folder_name(found.dataset_name, found.number)}"
        while any(file.path.startswith(f"{folder}/") for file in bundle.files):
            folder += "-2"
        rows = self._datasets.export(ref.dataset_version_id, ExportFormat.ROWS)
        exports = [rows]
        try:
            exports.append(self._datasets.export(ref.dataset_version_id, ExportFormat.PARQUET))
        except FormatNotPossibleError as error:
            bundle.leave_out(f"{name}, as Parquet", error.detail)
        for export in exports:
            for file in export.files:
                with self._datasets.open_export(file.digest) as stream:
                    digest = self._files.put(stream, _KIND, size=file.size)
                bundle.add(f"{folder}/{file.name}", digest, file.size, FileKind.DATASET)
        bundle.add_bytes(f"{folder}/description.json", _json(rows.description), FileKind.DATASET)
        written = sum(file.row_count for file in rows.files)
        return listed.model_copy(
            update={"folder": folder, "rows_left_out": found.row_count - written}
        )

    def _add_tests(
        self, bundle: _Bundle, test_sets: Iterable[TestSet], wanted: Wanted
    ) -> list[ListedTests]:
        source = self._test_files()
        listed = []
        for test_set in test_sets:
            name = f"The test set {test_set.name}, version {test_set.version}"
            is_open = test_set.blind_state is not BlindState.BLIND
            path = None
            if not wanted.tests:
                bundle.leave_out(name, "The person who made the export did not want it in there.")
            elif source is None:
                bundle.leave_out(name, _NO_TESTS)
            else:
                if wanted.blind_reason is not None and not is_open:
                    source.open_blind(
                        test_set.id, test_set.version, reason=wanted.blind_reason.strip()
                    )
                    is_open = True
                path = f"tests/{folder_name(test_set.name, test_set.version)}.jsonl"
                while any(file.path == path for file in bundle.files):
                    path = path.replace(".jsonl", "-2.jsonl")
                lines = source.export_test_set(test_set.id, test_set.version)
                bundle.add_lines(path, lines, FileKind.TESTS)
                if not is_open:
                    count = test_set.blind_cases
                    bundle.leave_out(
                        f"{count} blind {'case' if count == 1 else 'cases'} of {test_set.name}",
                        "They count as blind only as long as nobody has seen them.",
                    )
            listed.append(
                ListedTests(
                    test_set_id=test_set.id,
                    name=test_set.name,
                    version=test_set.version,
                    path=path,
                    open_cases=test_set.open_cases,
                    blind_cases=test_set.blind_cases,
                    has_blind_cases=path is not None and is_open and test_set.blind_cases > 0,
                )
            )
        return listed

    def _add_settings(self, bundle: _Bundle, version: ListedVersion) -> None:
        settings = version.model_dump(mode="json")
        bundle.add_bytes("settings/version.json", _json(settings), FileKind.SETTINGS)
        text = yaml.safe_dump(settings, allow_unicode=True, sort_keys=False)
        bundle.add_bytes("settings/version.yaml", text.encode(), FileKind.SETTINGS)

    def _save(
        self,
        version: Version,
        line: ModelLine,
        content: ExportList,
        bundle: _Bundle,
        wanted: Wanted,
        at: datetime,
        actor: Actor,
    ) -> Export:
        text = content.model_dump_json(indent=2).encode()
        contents = [
            {**file.model_dump(mode="json"), "place": place}
            for file, place in zip(bundle.files, bundle.places, strict=True)
        ]
        contents.append(
            {
                "path": LIST_NAME,
                "sha256": self._files.put(BytesIO(text), _KIND),
                "size_bytes": len(text),
                "kind": FileKind.GUIDE,
                "place": "store",
            }
        )
        row = ExportRow(
            id=new_id(),
            version_id=version.id,
            file_name=f"{folder_name(line.name, version.number)}.zip",
            size_bytes=sum(int(str(item["size_bytes"])) for item in contents),
            contents=contents,
            made_by=actor.name,
            made_at=at,
        )
        with self._session() as session:
            session.add(row)
            session.flush()
            self._audit.record(
                "registry.version_exported",
                "model_version",
                version.id,
                {
                    "number": version.number,
                    "file_count": len(contents),
                    "size_bytes": row.size_bytes,
                    "datasets": sum(it.folder is not None for it in content.datasets),
                    "test_sets": sum(it.path is not None for it in content.tests),
                    "blind_cases": sum(
                        it.blind_cases for it in content.tests if it.has_blind_cases
                    ),
                    "base_model": any(file.kind is FileKind.BASE for file in content.files),
                    "reason": one_line(wanted.blind_reason or ""),
                },
                category=AuditCategory.DATA_READ,
                project_id=version.project_id,
                actor=actor,
                session=session,
            )
            return _export(row, content)

    # Sending it

    def get(self, export_id: str) -> Export:
        with self._read() as session:
            row = _load(session, export_id)
        with self._files.open(row.contents[-1]["sha256"]) as stream:
            return _export(row, ExportList.model_validate_json(stream.read()))

    def stream(self, export_id: str) -> Iterator[bytes]:
        """The ZIP file. It breaks off when a file changed since ``prepare``."""
        with self._read() as session:
            row = _load(session, export_id)
        folder = None
        if any(item["place"] != "store" for item in row.contents):
            version = self._registry.get(row.version_id)
            folder = self._catalogue.local_files(version.base.model_id).folder
        entries = [
            Entry(
                item["path"],
                item["sha256"],
                item["size_bytes"],
                self._opener(item["sha256"], item["place"], folder),
            )
            for item in row.contents
        ]
        return zip_stream(entries, row.made_at)

    def _opener(self, digest: str, place: str, folder: Path | None) -> Callable[[], BinaryIO]:
        if place == "store":
            return lambda: self._files.open(digest)
        path = cast(Path, folder) / place
        return lambda: path.open("rb")


_NO_TESTS = "The part for tests cannot hand out its cases yet."


def _why_no_weights(entry: ModelEntry | None) -> str | None:
    """Only a licence without conditions lets the base model travel with the export."""
    if entry is None:
        return "The base model is not in the catalogue, so its licence is not known."
    licence = entry.weights_licence
    if licence is None:
        return "The licence of the base model is not known."
    if licence.licence_class is not LicenceClass.PERMISSIVE:
        return (
            f"The licence of the base model, {licence.name}, has conditions. "
            "Get the base model from its publisher."
        )
    return None


def _sizes(local: LocalModel) -> list[tuple[str, int]]:
    return [(name, (local.folder / name).stat().st_size) for name in sorted(local.files)]


def _licence(licence: Licence, applies_to: str) -> ListedLicence:
    return ListedLicence(
        applies_to=applies_to,
        name=licence.name,
        version=licence.version,
        url=licence.url,
        read_on=licence.read_on,
        summary=licence.summary,
        conditions=[condition.text for condition in licence.conditions],
    )


def _listed(
    version: Version, line: ModelLine, entry: ModelEntry | None, names: dict[str, str]
) -> ListedVersion:
    base = version.base
    return ListedVersion(
        id=version.id,
        line_name=line.name,
        number=version.number,
        run_id=version.run_id,
        origin=version.origin,
        method=version.method,
        base=ListedBase(
            model_id=base.model_id,
            name=base.name,
            revision=base.revision,
            digest=base.digest,
            licence=base.licence,
            repository=entry.repository if entry else None,
        ),
        owner_name=version.owner_name,
        teachers=[
            ListedTeacher(model_id=t.model_id, name=t.name, terms_version=t.terms_version)
            for t in version.teachers
        ],
        settings=dict(version.settings),
        precision=version.precision,
        trained_at=version.trained_at,
        note=version.note,
        files=names,
    )


def _json(value: object) -> bytes:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str).encode() + b"\n"


def _load(session: Session, export_id: str) -> ExportRow:
    row = session.get(ExportRow, export_id)
    if row is None:
        raise ExportNotFoundError("This export does not exist.")
    return row


def _export(row: ExportRow, content: ExportList) -> Export:
    return Export(
        id=row.id,
        version_id=row.version_id,
        file_name=row.file_name,
        size_bytes=row.size_bytes,
        content=content,
        made_at=row.made_at,
    )


def exporter() -> Exporter:
    """The exporter of the open workspace."""
    return Exporter(
        registry=for_workspace(),
        session=db.session,
        read_session=db.read_session,
        files=artifacts,
        projects=modules.get(Projects),
        catalogue=modules.get(Catalogue),
        datasets=modules.get(Datasets),
        evaluation=modules.get(Evaluation),
        audit=modules.get(Security).audit,
    )
