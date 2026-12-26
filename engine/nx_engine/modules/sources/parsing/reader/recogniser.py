"""The PP-OCRv5 models for single scripts, such as Arabic, as PyTorch modules.

RapidOCR publishes them for ONNX only. For PyTorch it has older ones, and the Arabic one among them
does not read at all (RapidOCR 3.10.1, see docs/decisions/E08.5.md). All of them have the shape of
the Chinese PP-OCRv5 model, which RapidOCR can build, so `prepare_models.py` puts their weights
into that shape.
"""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

from pathlib import Path
from typing import Any

from omegaconf import OmegaConf
from rapidocr.inference_engine.pytorch.networks.architectures.base_model import BaseModel
from rapidocr.inference_engine.pytorch.networks.backbones.rec_lcnetv3 import LearnableRepLayer
from rapidocr.inference_engine.pytorch.networks.main import ModelLoader
from safetensors.torch import load_file
from torch import nn

ENDING = "_PP-OCRv5_rec_mobile"
HEAD = "head.ctc_head.fc.weight"


def build(classes: int) -> BaseModel:
    """The model without weights. Its branches for training are one layer here, as in the files."""
    shapes = OmegaConf.load(ModelLoader.DEFAULT_CFG_PATH)[f"ch{ENDING}"]
    shapes.Head.out_channels_list.CTCLabelDecode = classes
    model = BaseModel(shapes)
    for layer in model.modules():
        if isinstance(layer, LearnableRepLayer):
            layer.reparam_conv = nn.Conv2d(
                layer.in_channels,
                layer.out_channels,
                layer.kernel_size,
                layer.stride,
                padding=layer.padding,
                groups=layer.groups,
            )
            layer.is_repped = True
            layer.conv_kxk = layer.conv_1x1 = layer.identity = None
    return model.eval()


class Loader(ModelLoader):
    """Takes the place of RapidOCR's own loader, which builds the shape for training."""

    def _load_arch_config(self, model_path: Path) -> Any:
        if model_path.stem.endswith(ENDING):
            return None
        return super()._load_arch_config(model_path)

    def _build_and_load_model(self, arch_config: Any, model_path: Path) -> Any:
        if arch_config is not None:
            return super()._build_and_load_model(arch_config, model_path)
        weights = load_file(str(model_path))
        model = build(weights[HEAD].shape[0])
        model.load_state_dict(weights)
        return model
