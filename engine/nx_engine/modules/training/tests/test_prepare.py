"""The run folder that the engine prepares."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nx_engine.contracts.datasets import OverlapOpenError, Split, VersionNotReadyError
from nx_engine.contracts.training import (
    DatasetChangedError,
    DatasetRef,
    Method,
    RunFolder,
    RunInputs,
    RunSpec,
    Settings,
    Stage,
    TrainingError,
    file_digest,
    load_run_file,
)
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.training import sample_spec
from nx_engine.modules.training.prepare import prepare_run_folder


def spec_for(datasets: FakeDatasets, *, frozen: bool = True) -> RunSpec:
    """A run on the first chat dataset of the fake, and on its preference pairs if there are any."""
    versions = [v for v in datasets.list_versions() if (v.digest is not None) is frozen]
    stages = []
    for method, kind in ((Method.SFT, "chat"), (Method.DPO, "preference")):
        version = next((v for v in versions if kind in v.kinds), None)
        if version is not None:
            stages.append(
                Stage(
                    method=method,
                    dataset=DatasetRef(version_id=version.id, digest=version.digest or "0" * 64),
                    settings=Settings(beta=0.1 if method is Method.DPO else None),
                )
            )
    return sample_spec().model_copy(update={"stages": tuple(stages)})


def test_the_folder_holds_the_rows_with_their_digests(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    spec = spec_for(datasets)
    folder = RunFolder(tmp_path / "run ä 1")
    inputs = prepare_run_folder(folder, spec, datasets, code_version="0.1.0+abc")

    assert load_run_file(folder.run_file) == spec
    assert RunInputs.model_validate_json(folder.inputs.read_bytes()) == inputs
    assert inputs.sample  # the fake's rows are made up
    for stage, files in zip(spec.stages, inputs.stages, strict=True):
        path = folder.resolve(files.train.path)
        assert file_digest(path) == files.train.sha256
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        assert len(rows) == files.train.rows
        expected = {
            row.row_id for row in datasets.iter_rows(stage.dataset.version_id, split=Split.TRAIN)
        }
        assert {row["row_id"] for row in rows} <= expected


def test_test_rows_never_reach_the_worker(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    spec = spec_for(datasets)
    folder = RunFolder(tmp_path / "run")
    prepare_run_folder(folder, spec, datasets, code_version="x")
    written = {
        json.loads(line)["row_id"]
        for path in folder.data.rglob("*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    }
    test_rows = {
        row.row_id
        for stage in spec.stages
        for row in datasets.iter_rows(stage.dataset.version_id, split=Split.TEST)
    }
    assert test_rows
    assert not written & test_rows


def test_a_wrong_digest_stops_the_run_before_anything_is_written(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    spec = spec_for(datasets)
    stage = spec.stages[0]
    wrong = stage.model_copy(
        update={"dataset": DatasetRef(version_id=stage.dataset.version_id, digest="f" * 64)}
    )
    folder = RunFolder(tmp_path / "run")
    with pytest.raises(DatasetChangedError, match="digests differ"):
        prepare_run_folder(
            folder, spec.model_copy(update={"stages": (wrong,)}), datasets, code_version="x"
        )
    assert not folder.path.exists()


def test_a_draft_cannot_be_trained_on(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    draft = datasets.create_draft(name="Sample draft", project_id="p")
    stage = Stage(method=Method.SFT, dataset=DatasetRef(version_id=draft.id, digest="0" * 64))
    spec = sample_spec().model_copy(update={"stages": (stage,)})
    with pytest.raises(VersionNotReadyError, match="still a draft"):
        prepare_run_folder(RunFolder(tmp_path / "run"), spec, datasets, code_version="x")


def test_a_version_that_overlaps_with_the_test_data_waits_for_a_decision(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    spec = spec_for(datasets)
    datasets.overlapping.add(spec.stages[0].dataset.version_id)
    with pytest.raises(OverlapOpenError):
        prepare_run_folder(RunFolder(tmp_path / "run"), spec, datasets, code_version="x")
    assert not (tmp_path / "run" / "inputs.json").exists()


def test_rows_of_the_wrong_kind_are_refused(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    chat = spec_for(datasets).stages[0]
    stage = Stage(method=Method.DPO, dataset=chat.dataset, settings=Settings(beta=0.1))
    spec = sample_spec().model_copy(update={"stages": (stage,)})
    with pytest.raises(TrainingError, match="better and a worse answer"):
        prepare_run_folder(RunFolder(tmp_path / "run"), spec, datasets, code_version="x")
