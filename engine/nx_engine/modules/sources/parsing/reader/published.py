"""The OCR models as PaddlePaddle publishes them on Hugging Face, in safetensors.

RapidOCR brings its own copies as Python pickles and ONNX files. They hold the same numbers, but no
pickle may come to a user (NFR-10). `transformers` builds each model from its `config.json`.
"""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import torch
from rapidocr.inference_engine.pytorch.networks.main import ModelLoader
from transformers import (
    AutoConfig,
    PPLCNetForImageClassification,
    PPOCRV5MobileRecForTextRecognition,
    PPOCRV6SmallDetForObjectDetection,
    PPOCRV6SmallRecForTextRecognition,
)

WEIGHTS = "model.safetensors"
LETTERS = "preprocessor_config.json"
KINDS = {
    "pp_lcnet": PPLCNetForImageClassification,
    "pp_ocrv5_mobile_rec": PPOCRV5MobileRecForTextRecognition,
    "pp_ocrv6_small_det": PPOCRV6SmallDetForObjectDetection,
    "pp_ocrv6_small_rec": PPOCRV6SmallRecForTextRecognition,
}


def letters(file: Path) -> list[str]:
    """What a model can read, in its order. RapidOCR adds the first and the last one itself: they
    stand for "nothing" and for a space."""
    found: list[str] = json.loads(file.read_text(encoding="utf-8"))["character_list"]
    if found[0] != "blank" or found[-1] != " ":
        raise ValueError(f"{file.parent.name} has another list of letters than expected")
    return found[1:-1]


class Published(torch.nn.Module):
    """Answers like the models of RapidOCR."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        config = AutoConfig.from_pretrained(folder, local_files_only=True)
        self.turns = config.model_type == "pp_lcnet"
        self.model = KINDS[config.model_type].from_pretrained(
            folder, config=config, local_files_only=True, use_safetensors=True, use_kernels=False
        )

    def forward(self, pixels: torch.Tensor) -> torch.Tensor:
        found = self.model(pixel_values=pixels).last_hidden_state
        return found.softmax(-1) if self.turns else found


class Loader(ModelLoader):
    """Takes the place of RapidOCR's own loader, which opens pickles."""

    def _load_arch_config(self, model_path: Path) -> Any:
        return None

    def _build_and_load_model(self, arch_config: Any, model_path: Path) -> Any:
        return Published(model_path.parent)
