"""Decides which files of a repository are taken. Everything that is not on the list stays there."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from nx_engine.modules.catalogue.weights.problems import ModelFilesError, NotSafeError

INDEX = "model.safetensors.index.json"
WEIGHTS = "model.safetensors"
CONFIG = "config.json"
TOKENIZER_SETTINGS = "tokenizer_config.json"
TEMPLATE = "chat_template.jinja"

TOKENIZERS = ("tokenizer.json", "tokenizer.model", "tekken.json")
"""One of these holds the whole vocabulary."""

_TOKENIZER_PARTS = (
    *TOKENIZERS,
    TOKENIZER_SETTINGS,
    TEMPLATE,
    "chat_template.json",
    "special_tokens_map.json",
    "added_tokens.json",
    "vocab.json",
    "vocab.txt",
    "merges.txt",
)
_TAKEN = frozenset(
    {
        CONFIG,
        "generation_config.json",
        INDEX,
        *_TOKENIZER_PARTS,
        "preprocessor_config.json",
        "processor_config.json",
        "video_preprocessor_config.json",
        "modules.json",
        "sentence_bert_config.json",
        "config_sentence_transformers.json",
        "README.md",
    }
)
_ALSO_TAKEN = re.compile(r"\d_Pooling/config\.json|additional_chat_templates/[\w-]+\.jinja")
_LICENCE = re.compile(
    r"(licen[cs]e|copying|notice|usage_policy|use_policy)([ ._-][\w.-]*)?", re.IGNORECASE
)
_CODE = (".py", ".sh", ".so", ".dll", ".dylib", ".exe", ".js")
_PICKLES = (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".npy", ".npz", ".joblib")
_OTHER_WEIGHTS = (".gguf", ".onnx", ".onnx_data", ".h5", ".msgpack", ".tflite", ".mlmodel", ".nemo")


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceFile:
    """A file as the source describes it."""

    name: str
    size: int | None
    sha256: str | None = None
    git_id: str | None = None
    """The ID that Git gives the content: SHA-1 over its length and its bytes."""


@dataclass(frozen=True, slots=True)
class LeftOut:
    """Files that are not taken, and why."""

    names: tuple[str, ...]
    reason: str


def is_licence(name: str) -> bool:
    return "/" not in name and _LICENCE.fullmatch(name) is not None


def is_tokenizer_part(name: str) -> bool:
    return name in _TOKENIZER_PARTS or name.startswith("additional_chat_templates/")


def weight_files(names: Iterable[str], index: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The safetensors files that belong to the model. Raises when it offers none that fit."""
    names = set(names)
    if index is not None:
        parts = index.get("weight_map")
        if not isinstance(parts, dict) or not parts:
            raise ModelFilesError(f"“{INDEX}” does not name any weights.")
        wanted = sorted({str(name) for name in parts.values()})
        wrong = [n for n in wanted if not n.endswith(".safetensors") or not _plain(n)]
        if wrong:
            raise NotSafeError(f"“{INDEX}” names a file that is not a safetensors file: {wrong[0]}")
        missing = [name for name in wanted if name not in names]
        if missing:
            raise ModelFilesError(
                f"The model is not complete. {len(missing)} of its {len(wanted)} weight files are "
                f"missing, for example “{missing[0]}”.",
                next_step="Load or copy the whole model, then try again.",
            )
        return tuple(wanted)
    if WEIGHTS in names:
        return (WEIGHTS,)
    raise _no_weights(names)


def _no_weights(names: set[str]) -> ModelFilesError:
    if "adapter_config.json" in names:
        return ModelFilesError(
            "This is an adapter, and not a whole model.",
            next_step="Import the base model that the adapter was made for.",
        )
    found = [name for name in sorted(names) if name.endswith(".safetensors")]
    if found:
        return ModelFilesError(
            f"The weights are in “{found[0]}”, and the training software reads only “{WEIGHTS}”.",
            next_step="Look for a version of this model in the format of the Transformers library.",
        )
    if any(name.lower().endswith(_PICKLES) for name in names):
        return NotSafeError(
            "This model offers its weights only as pickle files. Such a file can run code when it "
            "is opened, so the app never loads one."
        )
    if any(name.lower().endswith(_OTHER_WEIGHTS) for name in names):
        return ModelFilesError(
            "This model does not offer its weights as safetensors.",
            next_step="Import the original model that this one was converted from.",
        )
    return ModelFilesError("There are no weights here.")


def choose(names: Iterable[str], weights: Iterable[str]) -> tuple[list[str], list[LeftOut]]:
    """Split the files into those that the app takes and those that it leaves out."""
    weights = set(weights)
    taken: list[str] = []
    seen: set[str] = set()
    left: dict[str, list[str]] = {}
    for name in sorted(names):
        wanted = (
            name in weights
            or name in _TAKEN
            or _ALSO_TAKEN.fullmatch(name) is not None
            or is_licence(name)
        )
        if wanted and name.casefold() not in seen:
            seen.add(name.casefold())  # Windows and macOS keep only one of two such names
            taken.append(name)
        elif not wanted and name != ".gitattributes":
            left.setdefault(_why_not(name), []).append(name)
    return taken, [LeftOut(tuple(found), reason) for reason, found in sorted(left.items())]


def _why_not(name: str) -> str:
    low = name.lower()
    if low.endswith(_PICKLES):
        return "Pickle and other files that can run code when they are opened"
    if low.endswith(_CODE):
        return "Program code"
    if low.endswith((*_OTHER_WEIGHTS, ".safetensors")):
        return "Weights in another form that this app does not need"
    return "Files that this app does not need"


def _plain(name: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9][\w.-]*", name) is not None
