"""What this computer and this software are, for the run record (TRN-9)."""

from __future__ import annotations

import platform
from importlib import metadata

from nx_engine.contracts.training import ComputeEstimate, DeviceInfo, Environment

SETTINGS = {
    # The worker reads only files that the engine put in place. Nothing is downloaded, and
    # nothing is reported to anybody (NFR-3).
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    # Transformers would otherwise look for compiled code on a public hub, and run it.
    "USE_HUB_KERNELS": "NO",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_PROGRESS_BARS": "1",
    "DO_NOT_TRACK": "1",
    "WANDB_MODE": "disabled",
    "TOKENIZERS_PARALLELISM": "false",
}
"""Set before any training library is imported, because they read it only once."""


def packages() -> dict[str, str]:
    """Every installed package. The same list gives the same digest."""
    found = {}
    for item in metadata.distributions():
        name = item.metadata["Name"]
        if name:
            found[name.lower().replace("_", "-")] = item.version
    return dict(sorted(found.items()))


def environment(
    code_version: str, container_digest: str | None, devices: tuple[DeviceInfo, ...]
) -> Environment:
    return Environment(
        code_version=code_version,
        python=platform.python_version(),
        system=f"{platform.system()} {platform.release()} {platform.machine()}",
        packages=packages(),
        container_digest=container_digest,
        devices=devices,
    )


def compute_estimate(
    parameters: int,
    tokens: int,
    forward_tokens: int,
    teacher_parameters: int = 0,
    teacher_tokens: int = 0,
) -> ComputeEstimate | None:
    """An upper estimate of the calculations, from the number of parameters and tokens.

    One pass forward takes about 2 calculations for each parameter and token, and the pass
    back about 4: https://arxiv.org/abs/2001.08361. With an adapter most parameters are frozen,
    so the pass back takes less than that. We count it in full, to stay on the safe side of a
    legal limit.
    """
    if parameters <= 0:
        return None
    flops = 6 * parameters * tokens + 2 * parameters * forward_tokens
    method = (
        f"Upper estimate: 6 x {parameters} parameters x {tokens} trained tokens "
        f"+ 2 x {parameters} parameters x {forward_tokens} tokens that were only read"
    )
    if teacher_tokens:
        flops += 2 * teacher_parameters * teacher_tokens
        method += (
            f" + 2 x {teacher_parameters} parameters of the teacher x {teacher_tokens} tokens that "
            "it read"
        )
    return ComputeEstimate(flops=flops, method=method)
