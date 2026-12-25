"""The run folder that the engine prepares."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.datasets import (
    DatasetVersion,
    Message,
    NewRow,
    OverlapOpenError,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    VersionNotReadyError,
)
from nx_engine.contracts.training import (
    BaseModelRef,
    DatasetChangedError,
    DatasetRef,
    Method,
    RunFolder,
    RunInputs,
    RunSpec,
    Settings,
    Stage,
    Teacher,
    TrainingError,
    file_digest,
    load_run_file,
)
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.training import sample_spec
from nx_engine.modules.training.data import contents_of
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


# The other methods: docs/decisions/E14.9.md


def said(role: str, text: str, *, learn: bool = True) -> Message:
    return Message(role=role, content=text, learn=learn)


def new_row(
    *messages: Message, chosen: tuple[Message, ...] = (), rejected: tuple[Message, ...] = ()
) -> NewRow:
    return NewRow(
        kind=RowKind.PREFERENCE if chosen else RowKind.CHAT,
        messages=messages,
        origin=RowOrigin.IMPORT,
        chosen=chosen,
        rejected=rejected,
    )


QUESTION = said("user", "Sample question?")
TALK = new_row(QUESTION, said("assistant", "First."), QUESTION, said("assistant", "Good answer."))
PLAIN = new_row(said("assistant", "Sample text without a question."))
PAIR = new_row(
    QUESTION,
    chosen=(said("assistant", "Good answer."),),
    rejected=(said("assistant", "Bad reply."),),
)


def version_of(datasets: FakeDatasets, *rows: NewRow) -> DatasetVersion:
    draft = datasets.create_draft(project_id="p", name="Sample rows")
    datasets.add_rows(draft.id, list(rows))
    return datasets.freeze(draft.id)


def lines_for(method: Method, version: DatasetVersion, datasets: FakeDatasets, place: Path) -> Any:
    settings = Settings(beta=0.1 if method.compares else None)
    dataset = DatasetRef(version_id=version.id, digest=version.digest or "")
    model = BaseModelRef(id="sample/teacher", commit="0" * 40)
    teacher = Teacher(model=model) if method is Method.DISTIL_ON_POLICY else None
    stage = Stage(method=method, dataset=dataset, settings=settings, teacher=teacher)
    spec = sample_spec().model_copy(update={"stages": (stage,)})
    folder = RunFolder(place / f"{method.value} {version.id}")
    inputs = prepare_run_folder(folder, spec, datasets, code_version="t")
    text = folder.resolve(inputs.stages[0].train.path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_each_method_gets_the_rows_that_it_can_use(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    mixed = version_of(datasets, TALK, PLAIN, *[PAIR] * 10)
    rows = {method: lines_for(method, mixed, datasets, tmp_path) for method in Method}
    question = {"role": "user", "content": "Sample question?"}
    good = [{"role": "assistant", "content": "Good answer."}]
    bad = [{"role": "assistant", "content": "Bad reply."}]
    assert [len(one["messages"]) for one in rows[Method.SFT]] == [4], "text is no answer"
    assert [one["text"] for one in rows[Method.CONTINUED_PRETRAINING]] == [
        "Sample text without a question."
    ]
    assert rows[Method.ORPO] == rows[Method.DPO]
    assert len(rows[Method.DPO]) == 10
    talk, first, second, *others = rows[Method.KTO]
    assert len(others) == 18
    assert (talk["answer"], talk["good"]) == (good, True)
    assert len(talk["prompt"]) == 3, "only the last answer is judged"
    assert (first["prompt"], first["answer"], first["good"]) == ([question], good, True)
    assert (second["prompt"], second["answer"], second["good"]) == ([question], bad, False)
    assert first["row_id"] == second["row_id"]
    [asked] = rows[Method.DISTIL_ON_POLICY]
    assert asked["prompt"] == talk["prompt"], "the model writes the last answer itself"
    assert set(asked) == {"row_id", "prompt"}
    contents = contents_of(mixed, datasets)
    assert {method: contents.rows_for(method) for method in Method} == {
        method: len(lines) for method, lines in rows.items()
    }


def test_a_row_that_only_asks_is_for_on_policy_distillation(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    asks = replace(new_row(QUESTION), purpose=RowPurpose.QUESTION)
    version = version_of(datasets, *[asks] * 3)
    lines = lines_for(Method.DISTIL_ON_POLICY, version, datasets, tmp_path)
    assert [line["prompt"] for line in lines] == [
        [{"role": "user", "content": QUESTION.content}]
    ] * 3
    with pytest.raises(TrainingError) as caught:
        lines_for(Method.SFT, version, datasets, tmp_path)
    assert caught.value.code == "training.dataset_wrong_kind"


def test_data_that_does_not_fit_a_method_is_refused(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    only_good = version_of(datasets, *[TALK] * 12)
    only_text = version_of(datasets, *[PLAIN] * 12)
    cases = [
        (Method.KTO, only_good, "training.only_good_answers"),
        (Method.CONTINUED_PRETRAINING, only_good, "training.dataset_wrong_kind"),
        (Method.ORPO, only_good, "training.dataset_wrong_kind"),
        (Method.SFT, only_text, "training.dataset_wrong_kind"),
        (Method.DISTIL_ON_POLICY, only_text, "training.dataset_wrong_kind"),
        (Method.ORPO, version_of(datasets, *[PAIR] * 9), "training.too_few_pairs"),
    ]
    for method, version, code in cases:
        with pytest.raises(TrainingError) as caught:
            lines_for(method, version, datasets, tmp_path)
        assert caught.value.code == code, method
        assert caught.value.next_step


def test_an_answer_that_is_only_context_is_not_a_good_one(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    context = new_row(
        QUESTION, said("assistant", "A"), QUESTION, said("assistant", "B", learn=False)
    )
    version = version_of(datasets, context, *[PAIR] * 5)
    assert len(lines_for(Method.KTO, version, datasets, tmp_path)) == 10
