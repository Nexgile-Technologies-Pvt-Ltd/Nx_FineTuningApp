"""An export comes back with the same digests, and a bad one changes nothing."""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.datasets import (
    DatasetExport,
    DatasetVersion,
    ExportFormat,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
    ToolCall,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.contracts.registry import (
    DatasetRef,
    ExportWanted,
    KeyState,
    LoadPurpose,
    NewerExportError,
    NotAnExportError,
    RegistryError,
    SignatureInvalidError,
    Version,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import CLAIMS_LINE_ID, FakeEvaluation
from nx_engine.fakes.registry import SAMPLE_LINE_ID
from nx_engine.modules.registry.imports import UnsafeFileError
from nx_engine.modules.registry.receive import ImportGoneError, Inbox, Receiver
from nx_engine.modules.registry.transfer import Transfer

from .exports_suite import ExportsContractSuite, Pair
from .support import World
from .test_exports import Setting

NOTE = "From the old computer."


class WithPositions(FakeDatasets):
    """Its export names the position of each row, as the real module does."""

    def export(
        self, version_id: str, format: ExportFormat, *, splits: Iterable[Split] | None = None
    ) -> DatasetExport:
        export = super().export(version_id, format, splits=splits)
        position = {row.row_id: row.position for row in self.iter_rows(version_id)}
        files = []
        for file in export.files:
            lines = [json.loads(line) for line in self.files[file.digest].splitlines()]
            data = b"".join(
                json.dumps({**line, "position": position[line["row_id"]]}).encode() + b"\n"
                for line in lines
            )
            digest = hashlib.sha256(data).hexdigest()
            self.files[digest] = data
            files.append(replace(file, digest=digest, size=len(data)))
        return replace(export, files=tuple(files))


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "workspace.db", datasets=WithPositions())


@pytest.fixture
def setting(world: World, tmp_path: Path) -> Setting:
    return Setting(world, tmp_path)


@pytest.fixture
def other(tmp_path: Path) -> World:
    """Another workspace, with its own keys."""
    folder = tmp_path / "another workspace"
    folder.mkdir()
    return World(folder / "workspace.db")


def inbox_of(world: World, tmp_path: Path, evaluation: FakeEvaluation | None = None) -> Inbox:
    return Inbox(receiver(world, tmp_path, evaluation), tmp_path / "imports")


def receiver(world: World, tmp_path: Path, evaluation: FakeEvaluation | None = None) -> Receiver:
    return Receiver(
        registry=world.service,
        files=world.files,
        projects=world.projects,
        datasets=world.datasets,
        evaluation=evaluation or FakeEvaluation(),
        folder=tmp_path / "imports",
    )


def put(inbox: Inbox, data: bytes) -> str:
    with inbox.arriving() as arriving:
        arriving.target.write(data)
    return arriving.import_id


def exported(setting: Setting, version: Version) -> bytes:
    export = setting.exporter().prepare(version.id, ExportWanted())
    return b"".join(setting.exporter().stream(export.id))


def changed(data: bytes, change: Callable[[dict[str, bytes]], None]) -> bytes:
    """The same ZIP file with other content, as somebody could make it by hand."""
    with zipfile.ZipFile(BytesIO(data)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    change(files)
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return out.getvalue()


def change_list(change: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, bytes]], None]:
    def apply(files: dict[str, bytes]) -> None:
        content = json.loads(files["export.json"])
        change(content)
        files["export.json"] = json.dumps(content).encode()

    return apply


def rows() -> list[NewRow]:
    """Splits that are mixed, letters of other alphabets, and a call of a tool."""
    call = ToolCall(id="1", name="limit", arguments='{"policy":  "A 1"}')
    found = [
        NewRow(
            kind=RowKind.CHAT,
            messages=(
                Message(role="user", content=f"Sample question {n}: gilt das für Glas? 保険"),
                Message(role="assistant", content="Yes.\u2028It does."),
            ),
            origin=RowOrigin.TEACHER,
            split=[Split.TRAIN, Split.VALIDATION, Split.TRAIN][n % 3],
            category="Sample: Household",
        )
        for n in range(7)
    ]
    with_tool = Message(role="assistant", content=None, tool_calls=(call,))
    return [*found, replace(found[0], messages=(found[0].messages[0], with_tool))]


def frozen(world: World) -> DatasetVersion:
    line = world.projects.get_line(SAMPLE_LINE_ID)
    draft = world.datasets.create_draft(project_id=line.project_id, name="Sample: Mixed")
    world.datasets.add_rows(draft.id, rows())
    return world.datasets.freeze(draft.id)


class TestForOtherModules(ExportsContractSuite):
    @pytest.fixture
    def pair(self, world: World, setting: Setting, other: World, tmp_path: Path) -> Pair:
        dataset = frozen(world)
        assert dataset.digest is not None
        ref = DatasetRef(dataset_version_id=dataset.id, digest=dataset.digest)
        exporter = setting.exporter()
        return Pair(
            here=Transfer(exporter, receiver(world, tmp_path / "here")),
            there=Transfer(exporter, receiver(other, tmp_path / "there")),  # it only takes in
            version_id=setting.add(datasets=[ref]).id,
            folder=tmp_path,
        )


def test_what_comes_back_has_the_same_digests(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    dataset = frozen(setting.world)
    assert dataset.digest is not None
    ref = DatasetRef(dataset_version_id=dataset.id, digest=dataset.digest)
    before = setting.add(datasets=[ref])
    inbox = inbox_of(other, tmp_path)
    done = inbox.take_in(put(inbox, exported(setting, before)), line_id=SAMPLE_LINE_ID, note=NOTE)
    after = done.version
    assert after.files == before.files
    assert (after.base, after.method, after.settings) == (
        before.base,
        before.method,
        before.settings,
    )
    assert (after.trained_at, after.precision) == (before.trained_at, before.precision)
    assert (after.origin, after.status) == (VersionOrigin.IMPORT, VersionStatus.CANDIDATE)
    assert after.note == NOTE
    [received] = done.datasets
    assert received.problem is None
    assert received.has_same_digest
    assert received.version_id is not None
    assert after.datasets == (
        DatasetRef(dataset_version_id=received.version_id, digest=dataset.digest),
    )
    here = other.datasets.get_version(received.version_id)
    assert (here.digest, here.state) == (dataset.digest, VersionState.FROZEN)
    assert [r.messages for r in other.datasets.iter_rows(here.id)] == [r.messages for r in rows()]


def test_the_same_export_twice_is_one_version_and_one_dataset(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    data = exported(setting, setting.add())
    inbox = inbox_of(other, tmp_path)
    first = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    count = len(other.datasets.list_versions())
    second = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    assert second.version.id == first.version.id
    assert len(other.datasets.list_versions()) == count


def test_the_test_sets_come_along_and_only_once(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    data = exported(setting, setting.add(line_id=CLAIMS_LINE_ID))
    exam = FakeEvaluation()
    exam.test_sets.clear()
    inbox = inbox_of(other, tmp_path, exam)
    first = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    names = [it.name for it in exam.list_test_sets(SAMPLE_LINE_ID)]
    assert names and len(set(names)) == len(names)
    assert {it.test_set_id for it in first.tests} == set(exam.test_sets)
    assert all(it.problem is None for it in first.tests)
    second = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    assert [it.name for it in exam.list_test_sets(SAMPLE_LINE_ID)] == names
    assert all("already" in (it.problem or "") for it in second.tests)


def test_without_the_test_sets_none_is_made(setting: Setting, other: World, tmp_path: Path) -> None:
    data = exported(setting, setting.add(line_id=CLAIMS_LINE_ID))
    exam = FakeEvaluation()
    exam.test_sets.clear()
    inbox = inbox_of(other, tmp_path, exam)
    done = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE, with_tests=False)
    assert (done.tests, exam.test_sets) == ((), {})


@pytest.mark.parametrize("cases", [b"no JSON", b"\xff\xfe{}"])
def test_a_test_set_that_cannot_be_read_says_why_and_the_version_comes(
    setting: Setting, other: World, tmp_path: Path, cases: bytes
) -> None:
    def damage(files: dict[str, bytes]) -> None:
        content = json.loads(files["export.json"])
        for listed in content["files"]:
            if listed["path"].startswith("tests/"):
                files[listed["path"]] = cases
                listed["sha256"] = hashlib.sha256(cases).hexdigest()
                listed["size_bytes"] = len(cases)
        files["export.json"] = json.dumps(content).encode()

    data = changed(exported(setting, setting.add(line_id=CLAIMS_LINE_ID)), damage)
    exam = FakeEvaluation()
    exam.test_sets.clear()
    inbox = inbox_of(other, tmp_path, exam)
    done = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    assert done.version.status is VersionStatus.CANDIDATE
    assert done.tests and all(it.problem and it.test_set_id is None for it in done.tests)
    assert exam.test_sets == {}


def test_it_loads_only_after_the_user_confirmed_the_key(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    inbox = inbox_of(other, tmp_path)
    number = put(inbox, exported(setting, setting.add()))
    look = inbox.look(number)
    assert look.key_state is KeyState.UNKNOWN
    [own] = setting.world.service.signer.list_keys()
    assert look.key_fingerprint == own.fingerprint
    version = inbox.take_in(number, line_id=SAMPLE_LINE_ID, note=NOTE).version

    def load() -> None:
        other.service.check_load(
            version.id, LoadPurpose.EVALUATION, base_digest=version.base.digest
        )

    with pytest.raises(RegistryError, match="key"):
        load()
    other.service.signer.decide_key(own.id, trust=True, reason="Compared by phone.", label="Dana")
    load()


def test_looking_changes_nothing_and_a_file_can_be_forgotten(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    inbox = inbox_of(other, tmp_path)
    number = put(inbox, exported(setting, setting.add()))
    look = inbox.look(number)
    assert look.content.version.line_name == "Sample: Claims triage"
    assert other.service.list_versions(SAMPLE_LINE_ID).items == ()
    inbox.forget(number)
    with pytest.raises(ImportGoneError):
        inbox.read(number)


def test_a_file_that_was_cut_off_is_refused_and_removed(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    data = exported(setting, setting.add())
    inbox = inbox_of(other, tmp_path)
    number = put(inbox, data[: len(data) // 2])
    with pytest.raises(NotAnExportError, match="complete"):
        inbox.read(number)
    with pytest.raises(ImportGoneError):
        inbox.read(number)


def test_an_unsafe_file_is_refused_before_the_user_decides(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    config = b'{"r": 12, "auto_map": {"AutoModel": "code.Model"}}'
    digest = setting.world.files.put(BytesIO(config), "model_config")
    new = setting.new()
    files = [
        replace(it, digest=digest, size_bytes=len(config)) if it.name.endswith(".json") else it
        for it in new.files
    ]
    data = exported(setting, setting.world.service.register(replace(new, files=files)))
    inbox = inbox_of(other, tmp_path)
    number = put(inbox, data)
    with pytest.raises(UnsafeFileError, match=r"adapter_config\.json"):
        inbox.look(number)
    with pytest.raises(ImportGoneError):
        inbox.read(number)


def _other_weights(files: dict[str, bytes]) -> None:
    name = "adapter/adapter_model.safetensors"
    files[name] = files[name][:-1] + b"\1"


def _no_list(files: dict[str, bytes]) -> None:
    del files["export.json"]


def _missing_file(files: dict[str, bytes]) -> None:
    del files["adapter/adapter_config.json"]


def _way_out(content: dict[str, Any]) -> None:
    content["files"][0]["path"] = "../../evil.safetensors"


def _bad_name(content: dict[str, Any]) -> None:
    files = content["version"]["files"]
    files["../run.sh"] = files.pop("adapter_config.json")


def _twice(content: dict[str, Any]) -> None:
    content["files"].append(content["files"][0])


def _another_kind(content: dict[str, Any]) -> None:
    content["format"] = "something/else"


def _wrong_list(content: dict[str, Any]) -> None:
    content["version"]["number"] = "three"


def _not_listed(content: dict[str, Any]) -> None:
    content["version"]["files"]["adapter_config.json"] = "adapter/other.json"


@pytest.mark.parametrize(
    "change",
    [
        _other_weights,
        _no_list,
        _missing_file,
        change_list(_way_out),
        change_list(_bad_name),
        change_list(_twice),
        change_list(_another_kind),
        change_list(_wrong_list),
        change_list(_not_listed),
    ],
)
def test_an_export_that_was_changed_brings_nothing_in(
    setting: Setting,
    other: World,
    tmp_path: Path,
    change: Callable[[dict[str, bytes]], None],
) -> None:
    data = changed(exported(setting, setting.add()), change)
    inbox = inbox_of(other, tmp_path)
    count = len(other.datasets.list_versions())
    with pytest.raises(NotAnExportError):
        inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    assert other.service.list_versions(SAMPLE_LINE_ID).items == ()
    assert len(other.datasets.list_versions()) == count


def test_other_weights_with_a_list_that_fits_do_not_have_the_signature(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    def swap(files: dict[str, bytes]) -> None:
        _other_weights(files)
        digest = hashlib.sha256(files["adapter/adapter_model.safetensors"]).hexdigest()
        content = json.loads(files["export.json"])
        for file in content["files"]:
            if file["path"] == "adapter/adapter_model.safetensors":
                file["sha256"] = digest
        files["export.json"] = json.dumps(content).encode()

    inbox = inbox_of(other, tmp_path)
    data = changed(exported(setting, setting.add()), swap)
    with pytest.raises(SignatureInvalidError):
        inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    assert other.service.list_versions(SAMPLE_LINE_ID).items == ()


def test_an_export_of_a_newer_app_says_so(setting: Setting, other: World, tmp_path: Path) -> None:
    def newer(content: dict[str, Any]) -> None:
        content["format"] = "nx.export/v2"

    inbox = inbox_of(other, tmp_path)
    data = changed(exported(setting, setting.add()), change_list(newer))
    with pytest.raises(NewerExportError) as caught:
        inbox.read(put(inbox, data))
    assert "Update the app" in caught.value.next_step


def test_a_row_that_cannot_be_read_leaves_no_half_dataset(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    dataset = frozen(setting.world)
    ref = DatasetRef(dataset_version_id=dataset.id, digest=dataset.digest or "")
    data = exported(setting, setting.add(datasets=[ref]))

    def break_row(files: dict[str, bytes]) -> None:
        [name] = [it for it in files if it.endswith("/train.jsonl")]
        files[name] += b'{"kind": "poem"}\n'
        content = json.loads(files["export.json"])
        for file in content["files"]:
            if file["path"] == name:
                file["sha256"] = hashlib.sha256(files[name]).hexdigest()
                file["size_bytes"] = len(files[name])
        files["export.json"] = json.dumps(content).encode()

    inbox = inbox_of(other, tmp_path)
    count = len(other.datasets.list_versions())
    done = inbox.take_in(put(inbox, changed(data, break_row)), line_id=SAMPLE_LINE_ID, note=NOTE)
    [received] = done.datasets
    assert received.version_id is None
    assert received.problem is not None and "is not a row" in received.problem
    assert len(other.datasets.list_versions()) == count
    assert done.version.datasets[0].dataset_version_id == dataset.id


def test_a_dataset_that_cannot_be_frozen_says_why(
    setting: Setting, other: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = frozen(setting.world)
    ref = DatasetRef(dataset_version_id=dataset.id, digest=dataset.digest or "")
    data = exported(setting, setting.add(datasets=[ref]))

    def refuse(version_id: str) -> DatasetVersion:
        raise VersionNotReadyError("2 rows are also in the test set.", next_step="Remove them.")

    monkeypatch.setattr(other.datasets, "freeze", refuse)
    inbox = inbox_of(other, tmp_path)
    done = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE)
    assert [it.problem for it in done.datasets] == ["2 rows are also in the test set."]


def test_without_the_datasets_only_the_version_comes(
    setting: Setting, other: World, tmp_path: Path
) -> None:
    data = exported(setting, setting.add())
    inbox = inbox_of(other, tmp_path)
    count = len(other.datasets.list_versions())
    done = inbox.take_in(put(inbox, data), line_id=SAMPLE_LINE_ID, note=NOTE, with_datasets=False)
    assert done.datasets == ()
    assert len(other.datasets.list_versions()) == count
