"""Turns the published OCR weights into safetensors. It runs once, when the parser pack is built.

    python prepare_models.py <folder with .pth and .onnx files>

It needs the package `onnx`, which is not part of the pack.

- `.pth` files are Python pickles, which can run code when they are opened (NFR-10). They are opened
  with a list of the few names that a table of numbers needs. Anything else stops the script.
- `.onnx` files are the PP-OCRv5 models that are not published for PyTorch. Their numbers are put
  into the same model for PyTorch, layer by layer, and their letters into a text file beside it.

The app itself only ever gets the safetensors and text files.
"""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

import pickle
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import onnx
import torch
from onnx.numpy_helper import to_array
from rapidocr.inference_engine.pytorch.networks.backbones.rec_lcnetv3 import LearnableAffineBlock
from recogniser import build
from safetensors.torch import save_file
from torch import nn

ALLOWED = {
    ("collections", "OrderedDict"),
    ("torch._utils", "_rebuild_tensor_v2"),
    ("torch", "FloatStorage"),
    ("torch", "LongStorage"),
}

WEIGHTS = ("learnable_affine_block", "linear", "helper.reshape")
"""How the exported files name the numbers that were trained. Other numbers are part of a formula."""


class NumbersOnly(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in ALLOWED:
            raise pickle.UnpicklingError(f"{module}.{name} is not part of a table of numbers")
        return super().find_class(module, name)


def _load(file: Any, **options: Any) -> Any:
    return NumbersOnly(file, **options).load()


def convert_pickle(source: Path) -> Path:
    reader = SimpleNamespace(Unpickler=NumbersOnly, load=_load, __name__="numbers_only")
    weights = torch.load(source, map_location="cpu", weights_only=False, pickle_module=reader)
    return _save(weights, source)


def convert_onnx(source: Path) -> Path:
    graph = onnx.load(source)
    letters = next(entry.value for entry in graph.metadata_props if entry.key == "character")
    source.with_suffix(".txt").write_text(letters.rstrip("\n") + "\n", encoding="utf-8")
    steps = list(_steps(graph.graph))
    classes = steps[-1][1][0].shape[0]
    if (
        classes != letters.rstrip("\n").count("\n") + 3
    ):  # The two others are "nothing" and the space.
        raise ValueError(f"{source.name} has {classes} classes, but not as many letters")
    model = build(classes)
    waiting = iter(steps)
    for layer in _in_order(model):
        for kind, targets in _targets(layer):
            found, values = next(waiting)
            if found != kind or len(values) != len(targets):
                raise ValueError(f"{source.name} has another shape: {found} in place of {kind}")
            for target, value in zip(targets, values, strict=True):
                _fill(target, value, turned=kind == "matmul")
    if next(waiting, None) is not None:
        raise ValueError(f"{source.name} has more layers than the model")
    return _save(model.state_dict(), source)


def _steps(graph: Any) -> Iterator[tuple[str, list[np.ndarray]]]:
    """Every step that has numbers of its own, in the order in which the model runs."""
    known = {entry.name: to_array(entry) for entry in graph.initializer}
    convolution: list[np.ndarray] | None = None
    for node in graph.node:
        if node.op_type == "Constant":
            for entry in node.attribute:
                if entry.name == "value":
                    known[node.output[0]] = to_array(entry.t)
            continue
        values = [known[name] for name in node.input if name in known]
        if convolution is not None:
            # The bias of a convolution is a step of its own.
            if node.op_type == "Add" and values and values[0].ndim == 4:
                convolution.append(values[0].reshape(-1))
                yield "conv", convolution
                convolution = None
                continue
            yield "conv", convolution
            convolution = None
        if node.op_type == "Conv":
            convolution = values
        elif node.op_type == "BatchNormalization":
            yield "batch", values
        elif node.op_type == "MatMul" and values:
            yield "matmul", values
        elif node.op_type in {"Mul", "Add"} and any(
            name.startswith(WEIGHTS) for name in node.input
        ):
            yield node.op_type.lower(), values


def _in_order(model: nn.Module) -> list[nn.Module]:
    """The layers in the order in which they run, seen in a run with an empty picture."""
    kinds = (nn.Conv2d, nn.BatchNorm2d, nn.Linear, nn.LayerNorm, LearnableAffineBlock)
    seen: list[nn.Module] = []
    hooks = [
        layer.register_forward_hook(lambda layer, *_: seen.append(layer))
        for layer in model.modules()
        if isinstance(layer, kinds)
    ]
    with torch.no_grad():
        model(torch.zeros(1, 3, 48, 320))
    for hook in hooks:
        hook.remove()
    return seen


def _targets(layer: Any) -> list[tuple[str, list[torch.Tensor]]]:
    if isinstance(layer, nn.Conv2d):
        return [("conv", [layer.weight] if layer.bias is None else [layer.weight, layer.bias])]
    if isinstance(layer, nn.BatchNorm2d):
        return [("batch", [layer.weight, layer.bias, layer.running_mean, layer.running_var])]
    if isinstance(layer, LearnableAffineBlock):
        return [("mul", [layer.scale]), ("add", [layer.bias])]
    first = "matmul" if isinstance(layer, nn.Linear) else "mul"
    return [(first, [layer.weight]), ("add", [layer.bias])]


def _fill(target: torch.Tensor, value: np.ndarray, *, turned: bool) -> None:
    numbers = torch.from_numpy(np.array(value.T if turned else value, dtype=np.float32))
    if target.ndim == 4 and target.shape[2:] == (3, 3) and numbers.shape[2:] == (1, 3):
        # RapidOCR builds this layer larger. Rows of zeros give the same result.
        numbers = nn.functional.pad(numbers, (0, 0, 1, 1))
    if numbers.shape != target.shape:
        raise ValueError(f"{tuple(numbers.shape)} does not fit {tuple(target.shape)}")
    target.data.copy_(numbers)


def _save(weights: Any, source: Path) -> Path:
    target = source.with_suffix(".safetensors")
    save_file({name: value.contiguous().clone() for name, value in weights.items()}, target)
    return target


def main() -> None:
    folder = Path(sys.argv[1])
    for source in sorted([*folder.glob("*.pth"), *folder.glob("*.onnx")]):
        target = convert_pickle(source) if source.suffix == ".pth" else convert_onnx(source)
        sys.stdout.write(f"{target}\n")
        source.unlink()


if __name__ == "__main__":
    main()
