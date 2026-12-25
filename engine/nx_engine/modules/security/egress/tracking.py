"""Turn off the usage tracking of the libraries that we ship or start.

Several of them count their users, and do so without asking. ONNX Runtime sends from its
own C++ code, where the guard cannot see it, so its switch has to be set before it is
loaded. docs/decisions/E20.4.md names the source for each line. Add a line there and
here before you add a library that tracks its use.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping

NO_TRACKING: Mapping[str, str] = {
    "DO_NOT_TRACK": "1",  # huggingface_hub, TRL, vLLM, MLflow and others
    "HF_HUB_DISABLE_TELEMETRY": "1",  # huggingface_hub, TRL, transformers
    "HF_UPDATE_DOWNLOAD_COUNTS": "0",  # datasets, evaluate
    "ORT_DISABLE_TELEMETRY": "1",  # ONNX Runtime
    "VLLM_NO_USAGE_STATS": "1",
    "MLFLOW_DISABLE_TELEMETRY": "true",
    "AXOLOTL_DO_NOT_TRACK": "1",  # not used by us, but a user's own server may have it
    "RAY_USAGE_STATS_ENABLED": "0",
    "GRADIO_ANALYTICS_ENABLED": "False",
    "WANDB_MODE": "disabled",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
}

OFFLINE: Mapping[str, str] = {
    "HF_HUB_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "USE_HUB_KERNELS": "NO",  # Transformers would load compiled code from a public hub
}
"""Libraries then use only files that are on the computer already. Workers get their model
and their data as files, so they never have to fetch anything."""


def stop_tracking_here(environment: MutableMapping[str, str]) -> None:
    """For the engine itself. Call it before anything else is imported."""
    environment.update(NO_TRACKING)
