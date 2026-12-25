"""Everything of a version leaves the app in open formats, and comes back the same (REG-9)."""

from __future__ import annotations

import hashlib
import json
import struct
import zipfile
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
import yaml

from nx_engine.contracts.catalogue import Licence, LicenceClass, LicenceCondition
from nx_engine.contracts.evaluation import BlindState, Evaluation, Subject
from nx_engine.contracts.registry import (
    BaseModel,
    DatasetRef,
    Export,
    ExportNotFoundError,
    ExportWanted,
    FileRole,
    InvalidVersionError,
    NewVersion,
    Version,
    VersionDamagedError,
    VersionFile,
)
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, FakeCatalogue
from nx_engine.fakes.evaluation import CLAIMS_LINE_ID, CLAIMS_TEST_SET_ID, FakeEvaluation
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.registry import crypto
from nx_engine.modules.registry.archive import ExportChangedError
from nx_engine.modules.registry.exports import Exporter

from .support import World


def safetensors(content: bytes = b"\0" * 64) -> bytes:
    """The smallest file that is really in this format."""
    shape = [len(content) // 4]
    tensor = {"dtype": "F32", "shape": shape, "data_offsets": [0, len(content)]}
    header = json.dumps({"layer.lora_A.weight": tensor}).encode()
    return struct.pack("<Q", len(header)) + header + content


class Setting:
    """A version with real files, a base model in a folder, and an exporter."""

    def __init__(self, world: World, folder: Path) -> None:
        self.world = world
        self.catalogue = FakeCatalogue()
        self.evaluation = FakeEvaluation()
        self.base_folder = folder / "base model ä"
        self.base_folder.mkdir()
        (self.base_folder / "model.safetensors").write_bytes(safetensors(b"base" * 16))
        (self.base_folder / "config.json").write_text('{"model_type": "sample"}')
        self.catalogue.put_local_files(OPEN_STUDENT_ID, self.base_folder)

    def exporter(self) -> Exporter:
        world = self.world
        return Exporter(
            registry=world.service,
            session=world.database.session,
            read_session=world.database.read_session,
            files=world.files,
            projects=world.projects,
            catalogue=self.catalogue,
            datasets=world.datasets,
            evaluation=cast(Evaluation, self.evaluation),
            audit=world.security.audit,
            who=world.security.identity.current,
        )

    def new(self, **changes: object) -> NewVersion:
        files = []
        for name, content, role in (
            ("adapter_model.safetensors", safetensors(), FileRole.ADAPTER),
            ("adapter_config.json", b'{"r": 12, "peft_type": "LORA"}', FileRole.ADAPTER_CONFIG),
            ("run.yaml", b"seed: 7\n", FileRole.RUN_FILE),
        ):
            digest = self.world.files.put(BytesIO(content), "weights")
            files.append(VersionFile(name=name, digest=digest, size_bytes=len(content), role=role))
        entry = self.catalogue.get_model(OPEN_STUDENT_ID)
        local = self.catalogue.local_files(OPEN_STUDENT_ID)
        base = BaseModel(
            model_id=entry.id,
            name=entry.name,
            revision=local.revision,
            digest=local.weights_digest.removeprefix("sha256:"),
            licence="Apache-2.0",
        )
        return replace(sample_new_version(), base=base, files=files, **changes)  # type: ignore[arg-type]

    def add(self, **changes: object) -> Version:
        return self.world.service.register(self.new(**changes))

    def zip(self, export: Export) -> zipfile.ZipFile:
        return zipfile.ZipFile(BytesIO(b"".join(self.exporter().stream(export.id))))

    def restrict_base(self) -> None:
        licence = Licence(
            name="Sample Community Licence",
            licence_class=LicenceClass.CONDITIONAL,
            version="1",
            url="https://example.com/licence",
            read_on=date(2026, 12, 1),
            conditions=(
                LicenceCondition(
                    id="c", text="Sample: at most 100 users.", source_url="https://example.com"
                ),
            ),
        )
        entry = self.catalogue.models[OPEN_STUDENT_ID]
        self.catalogue.models[OPEN_STUDENT_ID] = replace(entry, weights_licence=licence)


@pytest.fixture
def setting(world: World, tmp_path: Path) -> Setting:
    return Setting(world, tmp_path)


def test_an_export_holds_everything_in_open_formats(setting: Setting) -> None:
    version = setting.add()
    run = setting.evaluation.run(CLAIMS_TEST_SET_ID, Subject.version(version.id))
    export = setting.exporter().prepare(version.id, ExportWanted(base=True))
    assert export.file_name == "sample-claims-triage-v1.zip"
    archive = setting.zip(export)
    names = set(archive.namelist())
    assert archive.testzip() is None
    assert {
        "README.md",
        "LICENCES.md",
        "export.json",
        "adapter/adapter_model.safetensors",
        "adapter/adapter_config.json",
        "base/model.safetensors",
        "base/config.json",
        "settings/run.yaml",
        "settings/version.json",
        "settings/version.yaml",
    } <= names
    assert archive.namelist()[-1] == "export.json"
    assert any(name.startswith("datasets/") and name.endswith("/train.jsonl") for name in names)
    settings = json.loads(archive.read("settings/version.json"))
    assert settings == yaml.safe_load(archive.read("settings/version.yaml"))
    assert settings["settings"]["seed"] == 7
    if setting.evaluation.list_runs(version.line_id, version_id=version.id):
        assert f"evaluations/{run.id}.json" in names


def test_the_list_has_the_digest_of_every_file_and_the_signature(setting: Setting) -> None:
    version = setting.add()
    archive = setting.zip(setting.exporter().prepare(version.id, ExportWanted(base=True)))
    listed = json.loads(archive.read("export.json"))
    assert listed["format"] == "nx.export/v1"
    digests = {file["path"]: file["sha256"] for file in listed["files"]}
    assert digests.keys() == set(archive.namelist()) - {"export.json"}
    for path, digest in digests.items():
        assert hashlib.sha256(archive.read(path)).hexdigest() == digest
    signed = listed["signature"]
    assert crypto.is_valid(
        signed["public_key"], crypto.VERSION_STATEMENT, signed["statement"], signed["signature"]
    )
    adapter = listed["version"]["files"]["adapter_model.safetensors"]
    assert adapter == "adapter/adapter_model.safetensors"
    assert digests[adapter] == version.files[0].digest


def test_the_guide_has_the_command_for_vllm(setting: Setting) -> None:
    version = setting.add()
    with_base = setting.zip(setting.exporter().prepare(version.id, ExportWanted(base=True)))
    text = with_base.read("README.md").decode()
    # The adapter has rank 12, and vLLM takes only certain values.
    assert (
        "vllm serve ./base --enable-lora --max-lora-rank 16 "
        "--lora-modules sample-claims-triage=./adapter"
    ) in text
    assert "Tried with vLLM 0.35.0 on Linux." in text
    assert "Without a GPU, add `--dtype float32`" in text
    without = setting.zip(setting.exporter().prepare(version.id, ExportWanted()))
    assert "vllm serve ./base" not in without.read("README.md").decode()
    assert not any(name.startswith("base/") for name in without.namelist())


def test_the_licence_of_the_base_model_travels_along(setting: Setting) -> None:
    setting.restrict_base()
    version = setting.add()
    archive = setting.zip(setting.exporter().prepare(version.id, ExportWanted()))
    text = archive.read("LICENCES.md").decode()
    assert "Sample Community Licence" in text
    assert "https://example.com/licence" in text
    assert "Sample: at most 100 users." in text
    assert "SAMPLE open teacher" in text
    [first, *_] = json.loads(archive.read("export.json"))["licences"]
    assert (first["name"], first["read_on"]) == ("Sample Community Licence", "2026-12-01")


def test_a_base_model_with_conditions_is_not_passed_on(setting: Setting) -> None:
    setting.restrict_base()
    version = setting.add()
    choice = setting.exporter().choice(version.id)
    assert choice.base.reason is not None and "has conditions" in choice.base.reason
    archive = setting.zip(setting.exporter().prepare(version.id, ExportWanted(base=True)))
    assert not any(name.startswith("base/") for name in archive.namelist())
    assert "adapter/adapter_model.safetensors" in archive.namelist()
    listed = json.loads(archive.read("export.json"))
    assert any("base model" in item["what"] for item in listed["left_out"])


def test_merged_weights_hold_the_base_model_too(setting: Setting) -> None:
    setting.restrict_base()
    content = safetensors(b"full" * 8)
    digest = setting.world.files.put(BytesIO(content), "weights")
    file = VersionFile(
        name="model.safetensors", digest=digest, size_bytes=len(content), role=FileRole.WEIGHTS
    )
    version = setting.world.service.register(replace(setting.new(), files=[file]))
    archive = setting.zip(setting.exporter().prepare(version.id, ExportWanted()))
    assert not any(name.endswith(".safetensors") for name in archive.namelist())
    [item] = [
        it
        for it in json.loads(archive.read("export.json"))["left_out"]
        if it["what"] == "model.safetensors"
    ]
    assert "hold the base model" in item["reason"]


def test_another_base_model_on_this_computer_is_not_taken(setting: Setting) -> None:
    version = setting.add()
    (setting.base_folder / "model.safetensors").write_bytes(safetensors(b"new!" * 16))
    reason = setting.exporter().choice(version.id).base.reason
    assert reason == "The base model on this computer is not the one of the training."


def test_an_adapter_from_mlx_says_where_it_works(setting: Setting) -> None:
    new = setting.new()
    files = [replace(new.files[0], name="adapters.safetensors"), *new.files[1:]]
    version = setting.world.service.register(replace(new, files=files))
    text = (
        setting.zip(setting.exporter().prepare(version.id, ExportWanted()))
        .read("README.md")
        .decode()
    )
    assert "Apple Silicon" in text and "mlx_lm.server --model" in text
    assert "Tried with MLX-LM 0.32.2 on Linux, not on a Mac." in text
    assert "vllm serve" not in text


def test_a_whole_model_from_mlx_needs_no_adapter(setting: Setting) -> None:
    new = setting.new()
    files = [replace(new.files[0], name="model.safetensors", role=FileRole.WEIGHTS)]
    settings = {**new.settings, "adapter_format": "mlx_model"}
    version = setting.world.service.register(replace(new, files=files, settings=settings))
    text = (
        setting.zip(setting.exporter().prepare(version.id, ExportWanted()))
        .read("README.md")
        .decode()
    )
    assert "mlx_lm.server --model ./model\n" in text
    assert "--adapter-path" not in text and "vllm serve" not in text


def test_blind_cases_leave_only_with_a_reason_and_are_then_used_up(setting: Setting) -> None:
    version = setting.add(line_id=CLAIMS_LINE_ID)

    def state() -> BlindState:
        return setting.evaluation.get_test_set(CLAIMS_TEST_SET_ID).blind_state

    normal = setting.zip(setting.exporter().prepare(version.id, ExportWanted()))
    path = "tests/sample-claims-triage-cases-v2.jsonl"
    open_cases = normal.read(path).splitlines()
    assert json.loads(open_cases[0])["blind_cases_left_out"] == 100
    assert "100 blind cases" in normal.read("export.json").decode()
    with pytest.raises(InvalidVersionError, match="reason"):
        setting.exporter().prepare(version.id, ExportWanted(blind_reason="  "))
    assert state() is BlindState.BLIND
    export = setting.exporter().prepare(version.id, ExportWanted(blind_reason="We leave the app."))
    assert state() is BlindState.OPENED
    all_cases = setting.zip(export).read(path).splitlines()
    assert json.loads(all_cases[0])["blind_cases_left_out"] == 0
    assert len(all_cases) > len(open_cases)
    assert any(it.has_blind_cases and it.blind_cases == 100 for it in export.content.tests)
    entry = setting.world.security.audit.entries[-1]
    assert (entry.action, entry.details["reason"]) == (
        "registry.version_exported",
        "We leave the app.",
    )


def test_the_size_is_known_before_the_file_is_sent(setting: Setting) -> None:
    version = setting.add()
    export = setting.exporter().prepare(version.id, ExportWanted(base=True))
    archive = setting.zip(export)
    assert export.size_bytes == sum(info.file_size for info in archive.infolist())


@pytest.mark.parametrize("cut", [0.1, 0.5, 0.9, 0.999])
def test_an_export_that_was_cut_off_is_no_zip_file(setting: Setting, cut: float) -> None:
    export = setting.exporter().prepare(setting.add().id, ExportWanted(base=True))
    data = b"".join(setting.exporter().stream(export.id))
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(BytesIO(data[: int(len(data) * cut)]))


def test_a_file_that_changed_breaks_the_export_off(setting: Setting) -> None:
    export = setting.exporter().prepare(setting.add().id, ExportWanted(base=True))
    (setting.base_folder / "config.json").write_text('{"model_type": "simple"}')
    sent = []
    with pytest.raises(ExportChangedError, match=r"base/config\.json"):
        for block in setting.exporter().stream(export.id):
            sent.append(block)
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(BytesIO(b"".join(sent)))


def test_a_damaged_version_is_not_exported(setting: Setting) -> None:
    version = setting.add()
    setting.world.files.changed.add(version.files[0].digest)
    with pytest.raises(VersionDamagedError, match="adapter_model"):
        setting.exporter().prepare(version.id, ExportWanted())


def test_an_unknown_export_is_a_clear_error(setting: Setting) -> None:
    with pytest.raises(ExportNotFoundError):
        setting.exporter().stream("01900000-0000-7000-8000-00000000dead")


def test_a_dataset_that_is_gone_is_named(setting: Setting) -> None:
    ref = DatasetRef(dataset_version_id="01900000-0000-7000-8000-00000000dead", digest="a" * 64)
    export = setting.exporter().prepare(setting.add(datasets=[ref]).id, ExportWanted())
    [listed] = export.content.datasets
    assert listed.folder is None and listed.digest == "a" * 64
    assert any(ref.dataset_version_id in it.what for it in export.content.left_out)
