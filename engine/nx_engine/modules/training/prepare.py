"""Prepares the run folder that a worker reads.

The worker gets files, never a connection to the database. This is the last place where the
dataset version is compared with the one that somebody chose.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from nx_engine.contracts.datasets import DatasetRow, Datasets, Message, RowKind, Split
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
    TrainingError,
    dump_run_file,
    write_atomic,
)

from .pairs import report_of, require_different

ROW_KINDS: Mapping[Method, RowKind] = {
    Method.SFT: RowKind.CHAT,
    Method.DPO: RowKind.PREFERENCE,
}


def message_json(message: Message) -> dict[str, Any]:
    """The shape that chat templates read."""
    out: dict[str, Any] = {"role": message.role, "content": message.content or ""}
    if message.name is not None:
        out["name"] = message.name
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if message.role == "assistant" and not message.learn:
        out["learn"] = False
    return out


def row_json(row: DatasetRow) -> dict[str, Any]:
    """Only what a model learns from. The trail and the names of people stay here."""
    out: dict[str, Any] = {"row_id": row.row_id}
    messages = [message_json(message) for message in row.messages]
    if row.kind is RowKind.PREFERENCE:
        out["prompt"] = messages
        out["chosen"] = [message_json(message) for message in row.chosen]
        out["rejected"] = [message_json(message) for message in row.rejected]
    else:
        out["messages"] = messages
    if row.tools is not None:
        out["tools"] = json.loads(row.tools)
    return out


def check_dataset(stage: Stage, number: int, datasets: Datasets) -> None:
    """Raises `TrainingError` when the dataset is not exactly the one that was chosen."""
    version = datasets.require_trainable(stage.dataset.version_id)
    name = f"{version.dataset_name}, version {version.number}"
    if version.digest is None or version.digest.removeprefix(
        "sha256:"
    ) != stage.dataset.digest.removeprefix("sha256:"):
        raise DatasetChangedError(
            f"“{name}” does not have the content that this run file names. The digests differ."
        )
    kind = ROW_KINDS[stage.method]
    if version.kinds and kind not in version.kinds:
        needs = (
            "pairs of a better and a worse answer"
            if kind is RowKind.PREFERENCE
            else "conversations with an answer"
        )
        raise TrainingError(
            f"Stage {number + 1} needs {needs}, and “{name}” has none.",
            code="training.dataset_wrong_kind",
            next_step="Choose another dataset version, or another method.",
        )
    if stage.method is Method.DPO:
        require_different(name, report_of(version, datasets))


def _write_rows(folder: RunFolder, name: str, rows: Iterable[DatasetRow]) -> RowsFile | None:
    path = folder.data / name
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    count = 0
    with path.open("wb") as file:
        for row in rows:
            line = json.dumps(row_json(row), ensure_ascii=False).encode("utf-8", "replace") + b"\n"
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


def prepare_run_folder(
    folder: RunFolder,
    spec: RunSpec,
    datasets: Datasets,
    *,
    code_version: str,
    parent: Parent | None = None,
    start_adapter: str | None = None,
    start_checkpoint: str | None = None,
    base_weights_digest: str | None = None,
    max_seconds: float | None = None,
) -> RunInputs:
    """Check the datasets, then write the rows, `run.yaml` and `inputs.json`.

    `inputs.json` comes last. A folder without it is not ready, so a crash in between can
    never start a run with half of the rows.
    """
    for number, stage in enumerate(spec.stages):
        check_dataset(stage, number, datasets)
    stages = []
    sample = False
    for number, stage in enumerate(spec.stages):
        version = datasets.get_version(stage.dataset.version_id)
        sample = sample or version.sample_data
        kind = ROW_KINDS[stage.method]

        def rows(split: Split, version_id: str = version.id, kind: RowKind = kind) -> Any:
            return (r for r in datasets.iter_rows(version_id, split=split) if r.kind is kind)

        train = _write_rows(folder, f"stage-{number}/train.jsonl", rows(Split.TRAIN))
        if train is None:
            raise TrainingError(
                f"“{version.dataset_name}” has no rows to train on for stage {number + 1}.",
                code="training.dataset_empty",
                next_step="Choose a dataset version with training rows.",
            )
        validation = _write_rows(folder, f"stage-{number}/validation.jsonl", rows(Split.VALIDATION))
        stages.append(StageInputs(train=train, validation=validation))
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
