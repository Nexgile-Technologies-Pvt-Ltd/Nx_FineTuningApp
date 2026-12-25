"""`import nx_script`: what a custom script gets from the app (TRN-16).

```python
import nx_script

model = load(nx_script.base_model)            # a folder of safetensors, read only
for step, row in enumerate(nx_script.rows(), start=1):
    loss = train_on(row)
    nx_script.step(step, loss, total_steps=1000, learning_rate=2e-4)
    if step % 100 == 0:
        nx_script.check(step, validation_loss())
    if nx_script.should_stop():
        save_checkpoint(nx_script.checkpoints / f"step-{step}")
        nx_script.saved(step)
        break
save(nx_script.output)                        # safetensors only
```

The result in `output` is either a PEFT adapter (`adapter_model.safetensors` with
`adapter_config.json`) or a whole model (`*.safetensors` with `config.json` and the tokenizer).
Other files with weights, such as pickle files, are refused.

Everything that the script reports goes into a file in its work folder, and the worker turns it
into the events of the run. A script that reports nothing for `silence_minutes` is ended.

This module imports only the standard library, so that it is quick to load.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPORTS = "reports.jsonl"
CONTROL = "control"
"""In the work folder. The worker writes `pause`, `cancel` or `time` into it."""

settings: dict[str, Any] = {}
"""The settings of the first stage of the run file, such as `learning_rate` and `epochs`."""
base_model = Path()
data: tuple[Path, ...] = ()
"""The training rows of each stage, as JSON lines."""
validation: tuple[Path | None, ...] = ()
"""The validation rows of each stage, when there are any."""
work = Path()
"""The folder that the script may write. It holds `output` and `checkpoints`."""
output = Path()
checkpoints = Path()
"""Checkpoints of the script, which the next part of a paused run gets in `resume_from`."""
resume_from: Path | None = None
step_saved: int | None = None
"""The step of `resume_from`."""
seed = 0
gpus = 1

_reports: Any = None


def configure(values: dict[str, Any]) -> None:
    """Called by the worker before the script starts."""
    global settings, base_model, data, validation, work, output, checkpoints
    global resume_from, step_saved, seed, gpus, _reports
    settings = dict(values["settings"])
    base_model = Path(values["base_model"])
    data = tuple(Path(path) for path in values["data"])
    validation = tuple(Path(path) if path else None for path in values["validation"])
    work = Path(values["work"])
    output = work / "output"
    checkpoints = work / "checkpoints"
    output.mkdir(parents=True, exist_ok=True)
    checkpoints.mkdir(parents=True, exist_ok=True)
    resume_from = Path(values["resume_from"]) if values.get("resume_from") else None
    step_saved = values.get("step_saved")
    seed = int(values.get("seed", 0))
    gpus = int(values.get("gpus", 1))
    _reports = (work / REPORTS).open("a", encoding="utf-8")


def _report(kind: str, **values: Any) -> None:
    if _reports is None:
        raise RuntimeError("nx_script works only inside a run of the app.")
    _reports.write(json.dumps({"kind": kind, **values}, allow_nan=False) + "\n")
    _reports.flush()


def _number(value: float | None) -> float | None:
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def rows(stage: int = 0, *, of: str = "train") -> Iterator[dict[str, Any]]:
    """The rows of a stage, one dictionary each. `of="validation"` gives the validation rows."""
    path = data[stage] if of == "train" else validation[stage]
    if path is None:
        return
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                yield json.loads(line)


def step(
    step: int,
    loss: float | None,
    *,
    total_steps: int | None = None,
    learning_rate: float | None = None,
    tokens: int | None = None,
    epoch: float | None = None,
) -> None:
    """After each training step. A loss that is not a number is reported as such."""
    _report(
        "step",
        step=int(step),
        loss=_number(loss),
        not_finite=loss is not None and _number(loss) is None,
        total_steps=None if total_steps is None else int(total_steps),
        learning_rate=_number(learning_rate),
        tokens=None if tokens is None else int(tokens),
        epoch=_number(epoch),
    )


def check(step: int, loss: float | None) -> None:
    """The validation loss at a step."""
    _report("check", step=int(step), loss=_number(loss), not_finite=_number(loss) is None)


def saved(step: int) -> None:
    """The script wrote a checkpoint into `checkpoints / f"step-{step}"`, and a later part of
    the run can go on from it."""
    _report("saved", step=int(step))


def note(message: str) -> None:
    """Something the user should know. It is shown on the run page."""
    _report("note", message=str(message)[:500])


def should_stop() -> str | None:
    """`pause` or `cancel` when the user asked for it: save a checkpoint, call `saved`, and
    end. `time` when the time of the run is nearly up: write the result into `output` now, and
    end."""
    try:
        told = (work / CONTROL).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return told if told in ("pause", "cancel", "time") else None


def alive() -> None:
    """For long work without steps, such as loading a large model: tells the worker that the
    script has not hung."""
    _report("alive", pid=os.getpid())
