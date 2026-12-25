"""What a Mac with Apple Silicon can train, and what needs a GPU server (DSK-7).

The worker there uses MLX-LM. Its guide lists what it can train:
https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.catalogue import ModelEntry
from nx_engine.contracts.compute import GpuVendor, Machine, OperatingSystem, Target
from nx_engine.contracts.training import TrainingError

from .mlx_models import MODEL_TYPES


class Limit(BaseModel):
    """One thing that a computer cannot do."""

    model_config = ConfigDict(frozen=True)

    choice: str
    """Stable, for programs: `dpo`, `on_policy_distillation` or `bitsandbytes`."""
    name: str
    reason: str


DPO = Limit(
    choice="dpo",
    name="Learning from good and bad answers (DPO, KTO and ORPO)",
    reason="MLX-LM, which trains on a Mac, has none of these methods. They need a server with an "
    "NVIDIA GPU.",
)
"""`dpo` stays the name for programs, so that older screens still find it."""

REINFORCEMENT = Limit(
    choice="reinforcement",
    name="Reinforcement tuning (GRPO)",
    reason="MLX-LM, which trains on a Mac, has no reinforcement tuning. It needs a computer with an "
    "NVIDIA GPU.",
)
ON_POLICY = Limit(
    choice="on_policy_distillation",
    name="On-policy distillation",
    reason="The teacher scores each token while the student answers, and the software for that "
    "is made for NVIDIA GPUs. It needs a GPU server.",
)

ON_A_MAC = (
    DPO,
    REINFORCEMENT,
    ON_POLICY,
    Limit(
        choice="bitsandbytes",
        name="Loading weights with bitsandbytes",
        reason="That library is for NVIDIA GPUs. 8 and 4 bits still work here, because MLX makes "
        "the weights smaller in its own way.",
    ),
)

MLX_ADAPTER = (
    "On a Mac the result is an adapter in the format of MLX. The chat on this Mac uses it as it "
    "is, and other model servers get a copy that the app converts by itself. A DoRA adapter from "
    "a Mac cannot be converted yet: for other servers, train DoRA on a GPU server."
)
"""`serving/from_mlx.py` converts adapters of the kind `lora`, and refuses others (#14, dev223)."""


def is_apple(target: Target) -> bool:
    return any(gpu.can_train and gpu.vendor is GpuVendor.APPLE for gpu in target.gpus)


def limits_of(target: Target) -> tuple[Limit, ...]:
    return ON_A_MAC if is_apple(target) else ()


def mlx_problem(model: ModelEntry, folder: Path | None) -> str | None:
    """Why MLX cannot load this model. None when it can, or when nobody knows its type yet.

    `folder` holds the files of the model when they are on this computer. They say the type
    exactly. Before that, the name of its architecture has to do.
    """
    kind = _type_in(folder) if folder else None
    if kind is not None:
        known = kind in MODEL_TYPES
    elif model.architecture is not None:
        kind = model.architecture.name
        known = _plain(re.sub(r"For[A-Z]\w+$", "", kind)) in _PLAIN_TYPES
    else:
        return None
    if known:
        return None
    return f"MLX, which trains on a Mac, does not support this type of model ({kind})."


def _type_in(folder: Path) -> str | None:
    try:
        config = json.loads((folder / "config.json").read_bytes())
    except (OSError, ValueError):
        return None
    kind = config.get("model_type") if isinstance(config, dict) else None
    return kind if isinstance(kind, str) else None


def _plain(name: str) -> str:
    """`Qwen3_5` and `qwen3_5` are the same, and so are `GptOss` and `gpt_oss`."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


_PLAIN_TYPES = frozenset(_plain(kind) for kind in MODEL_TYPES)


def check_mac(machine: Machine) -> None:
    """For a Mac without a GPU that can train. There is no training on its processor either."""
    if machine.os is not OperatingSystem.MACOS:
        return
    problem = next((gpu for gpu in machine.gpus if gpu.problem), None)
    if problem is not None and problem.problem:
        detail, step = problem.problem, problem.next_step
    else:
        detail = (
            "This Mac has an Intel processor, and it cannot train. The training software for the "
            "Mac, MLX, needs Apple Silicon, which is an M1 or a later chip."
        )
        step = None
    raise TrainingError(
        detail,
        code="training.mac_cannot_train",
        next_step=step or "Add a GPU server under Compute, and choose it here.",
    )
