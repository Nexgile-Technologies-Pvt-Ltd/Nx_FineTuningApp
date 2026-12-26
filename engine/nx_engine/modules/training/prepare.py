"""Prepares the run folder that a worker reads.

The worker gets files, never a connection to the database. This is the last place where the
dataset version is compared with the one that somebody chose.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from nx_engine.contracts.datasets import Datasets, RowKind, Split
from nx_engine.contracts.training import (
    DatasetChangedError,
    Method,
    Parent,
    RowsFile,
    RunFolder,
    RunInputs,
    RunSpec,
    Stage,
    StageInputs,
    ToolSet,
    ToolsFile,
    ToolsRef,
    TrainingError,
    dump_run_file,
    write_atomic,
)

from .data import Contents, Form, contents_of, lines_of, name_of
from .pairs import report_of, require_different

_NEEDS: Mapping[Method, tuple[RowKind, str]] = {
    Method.SFT: (RowKind.CHAT, "conversations with an answer"),
    Method.CONTINUED_PRETRAINING: (RowKind.CHAT, "plain text without a question"),
    Method.DPO: (RowKind.PREFERENCE, "pairs of a better and a worse answer"),
    Method.ORPO: (RowKind.PREFERENCE, "pairs of a better and a worse answer"),
    Method.GRPO: (RowKind.CHAT, "questions with an answer that the graders compare with"),
    Method.DISTIL_ON_POLICY: (RowKind.CHAT, "conversations with a question"),
}


def check_dataset(stage: Stage, number: int, datasets: Datasets) -> None:
    """Raises `TrainingError` when the dataset is not exactly the one that was chosen."""
    version = datasets.require_trainable(stage.dataset.version_id)
    name = name_of(version)
    if version.digest is None or version.digest.removeprefix(
        "sha256:"
    ) != stage.dataset.digest.removeprefix("sha256:"):
        raise DatasetChangedError(
            f"“{name}” does not have the content that this run file names. The digests differ."
        )
    contents = contents_of(version, datasets)
    if stage.method is Method.KTO:
        require_both_kinds(name, contents)
        require_different(name, report_of(version, datasets), fewest=1)
        return
    kind, needs = _NEEDS[stage.method]
    is_missing = bool(version.kinds) and kind not in version.kinds
    if is_missing or (contents.rows and not contents.rows_for(stage.method)):
        texts = contents.of(Form.TEXT) and stage.method is Method.SFT
        raise TrainingError(
            f"Stage {number + 1} needs {needs}, and “{name}” has "
            f"{'only plain text without a question' if texts else 'none'}.",
            code="training.dataset_wrong_kind",
            next_step="Choose the method for plain text (continued pretraining), or another "
            "dataset version."
            if texts
            else "Choose another dataset version, or another method.",
        )
    if kind is RowKind.PREFERENCE:
        require_different(name, report_of(version, datasets))


def require_both_kinds(name: str, contents: Contents) -> None:
    """KTO learns the difference between good and bad answers, and needs both."""
    if contents.rows and not contents.of(Form.PAIR):
        raise TrainingError(
            f"“{name}” has only good answers, and no bad ones. This method (KTO) learns the "
            "difference between them.",
            code="training.only_good_answers",
            next_step="Add pairs of a better and a worse answer to the dataset, or choose the "
            "method that learns from good answers alone (SFT).",
        )


def _write_rows(folder: RunFolder, name: str, rows: Iterable[dict[str, Any]]) -> RowsFile | None:
    path = folder.data / name
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    count = 0
    with path.open("wb") as file:
        for row in rows:
            line = json.dumps(row, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
            digest.update(line)
            file.write(line)
            count += 1
    if count == 0:
        path.unlink()
        return None
    return RowsFile(
        path=path.relative_to(folder.path).as_posix(),
        sha256=f"sha256:{digest.hexdigest()}",
        rows=count,
    )


def _write_tools(folder: RunFolder, number: int, tool_set: ToolSet) -> ToolsFile:
    path = folder.data / f"stage-{number}" / "tools.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = tool_set.text().encode("utf-8")
    path.write_bytes(text)
    return ToolsFile(
        path=path.relative_to(folder.path).as_posix(),
        sha256=f"sha256:{hashlib.sha256(text).hexdigest()}",
        tools=len(tool_set.tools),
        answers=tool_set.answer_count,
    )


def prepare_run_folder(
    folder: RunFolder,
    spec: RunSpec,
    datasets: Datasets,
    *,
    code_version: str,
    parent: Parent | None = None,
    start_adapter: str | None = None,
    teacher_adapters: Mapping[int, str] | None = None,
    start_checkpoint: str | None = None,
    base_weights_digest: str | None = None,
    max_seconds: float | None = None,
    tools: Callable[[ToolsRef], ToolSet] | None = None,
) -> RunInputs:
    """Check the datasets, then write the rows, the simulated tools that `tools` gives for a
    stage, `run.yaml` and `inputs.json`.

    `inputs.json` comes last. A folder without it is not ready, so a crash in between can
    never start a run with half of the rows. `teacher_adapters` has the folder of a teacher's
    adapter for each stage that names one.
    """
    for number, stage in enumerate(spec.stages):
        check_dataset(stage, number, datasets)
    stages = []
    sample = False
    for number, stage in enumerate(spec.stages):
        version = datasets.get_version(stage.dataset.version_id)
        sample = sample or version.sample_data
        method = stage.method

        def rows(split: Split, version_id: str = version.id, method: Method = method) -> Any:
            for row in datasets.iter_rows(version_id, split=split):
                yield from lines_of(method, row)

        train = _write_rows(folder, f"stage-{number}/train.jsonl", rows(Split.TRAIN))
        if train is None:
            raise TrainingError(
                f"“{version.dataset_name}” has no rows to train on for stage {number + 1}.",
                code="training.dataset_empty",
                next_step="Choose a dataset version with training rows.",
            )
        validation = _write_rows(folder, f"stage-{number}/validation.jsonl", rows(Split.VALIDATION))
        tools_file = None
        if stage.tools is not None:
            if tools is None:
                raise TrainingError(
                    f"Stage {number + 1} needs simulated tools, and none could be read.",
                    code="training.tools_not_found",
                    next_step="Choose the tools again, then start the run.",
                )
            tools_file = _write_tools(folder, number, tools(stage.tools))
        stages.append(
            StageInputs(
                train=train,
                validation=validation,
                tools=tools_file,
                teacher_adapter=(teacher_adapters or {}).get(number),
            )
        )
    inputs = RunInputs(
        run_id=folder.path.name,
        run_file_digest=spec.digest,
        stages=tuple(stages),
        start_adapter=start_adapter,
        start_checkpoint=start_checkpoint,
        parent=parent,
        code_version=code_version,
        base_weights_digest=base_weights_digest,
        max_seconds=max_seconds,
        sample=sample,
    )
    write_atomic(folder.run_file, dump_run_file(spec))
    write_atomic(folder.inputs, inputs.model_dump_json(by_alias=True, indent=2) + "\n")
    return inputs
