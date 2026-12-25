"""What a custom script may hand back: safetensors, and the small text files around them.

Weights in any other form are refused, above all pickle files (`.bin`, `.pt`, `.pth`, `.pkl`,
`.ckpt`), because loading one can run any code (NFR-10). The safetensors files are checked here
without loading them: the header is JSON, and its tensors fill the file exactly.
"""

from __future__ import annotations

import json
import shutil
import struct
from dataclasses import dataclass
from pathlib import Path

from nx_engine.contracts.training import TOKENIZER_FILES, AdapterFormat

from nx_trainer.failures import WorkerFailure

ADAPTER = ("adapter_model.safetensors", "adapter_config.json")
MODEL = ("model.safetensors", "config.json")
TEXT_FILES = frozenset({*TOKENIZER_FILES, "generation_config.json", "README.md"})
_PICKLE_MAGIC = (b"\x80\x02", b"\x80\x03", b"\x80\x04", b"\x80\x05")
_ZIP_MAGIC = b"PK\x03\x04"
_MAX_HEADER = 100 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Found:
    format: AdapterFormat
    weights_file: str
    files: tuple[str, ...]


def _refuse(message: str, next_step: str | None = None) -> WorkerFailure:
    return WorkerFailure(
        "script_result_refused",
        message,
        next_step
        or "Let the script save its result with safetensors (for example save_pretrained with "
        "safe_serialization=True) into nx_script.output.",
    )


def check_safetensors(path: Path) -> None:
    """Raises `WorkerFailure` unless the file is a whole, well-formed safetensors file."""
    size = path.stat().st_size
    with path.open("rb") as file:
        start = file.read(8)
        if start[:4] == _ZIP_MAGIC or start[:2] in _PICKLE_MAGIC:
            raise _refuse(f"{path.name} is a pickle file with a safetensors name.")
        if len(start) < 8:
            raise _refuse(f"{path.name} is not a safetensors file.")
        (length,) = struct.unpack("<Q", start)
        if length == 0 or length > min(_MAX_HEADER, size - 8):
            raise _refuse(f"{path.name} is not a safetensors file.")
        try:
            header = json.loads(file.read(length))
        except (UnicodeDecodeError, ValueError):
            raise _refuse(f"{path.name} is not a safetensors file.") from None
    if not isinstance(header, dict):
        raise _refuse(f"{path.name} is not a safetensors file.")
    end = 0
    for name, tensor in header.items():
        if name == "__metadata__":
            continue
        try:
            first, last = tensor["data_offsets"]
            assert isinstance(tensor["dtype"], str)
            assert all(isinstance(n, int) and n >= 0 for n in (first, last, *tensor["shape"]))
            assert first <= last
        except (TypeError, KeyError, ValueError, AssertionError):
            raise _refuse(f"{path.name} has a damaged tensor: {str(name)[:80]}.") from None
        end = max(end, last)
    if 8 + length + end != size:
        raise _refuse(f"{path.name} is cut off or has more bytes than its tensors.")
    # The library checks the rest, such as the types and that the tensors do not overlap. It
    # reads only the header here.
    try:
        from safetensors import safe_open  # type: ignore[import-not-found,unused-ignore]
    except ImportError:  # only in the environment of the engine's tests: the worker has it
        return

    try:
        with safe_open(str(path), framework="numpy") as opened:
            opened.keys()
    except Exception as error:
        raise _refuse(f"{path.name} is not a valid safetensors file: {str(error)[:120]}") from None


def check_output(folder: Path) -> Found:
    """Which kind of result the script wrote, after every file was checked."""
    names = sorted(
        path.relative_to(folder).as_posix() for path in folder.rglob("*") if not path.is_dir()
    )
    if not names:
        raise _refuse("The script ended without writing a result into nx_script.output.")
    links = [name for name in names if (folder / name).is_symlink()]
    if links:
        raise _refuse(f"{links[0]} is a link. The result must hold the files themselves.")
    weights = [name for name in names if name.endswith(".safetensors")]
    others = [
        name
        for name in names
        if not name.endswith(".safetensors")
        and name not in TEXT_FILES
        and name not in ADAPTER
        and name not in MODEL
    ]
    if others:
        listed = ", ".join(others[:5]) + (f" and {len(others) - 5} more" if len(others) > 5 else "")
        raise _refuse(
            f"The result holds files that are not allowed: {listed}. Weights are taken only as "
            "safetensors, never as pickle files such as .bin, .pt or .ckpt."
        )
    if all(name in names for name in ADAPTER):
        found = Found(AdapterFormat.PEFT, ADAPTER[0], tuple(names))
    elif all(name in names for name in MODEL):
        found = Found(AdapterFormat.MODEL, MODEL[0], tuple(names))
    else:
        raise _refuse(
            "The result is neither a PEFT adapter (adapter_model.safetensors with "
            "adapter_config.json) nor a whole model (model.safetensors with config.json).",
            "Save a whole model as one model.safetensors file, or an adapter with PEFT.",
        )
    extra = [name for name in weights if name != found.weights_file]
    if extra:
        raise _refuse(f"The result has more than one weights file: {', '.join(extra[:3])}.")
    for name in names:
        path = folder / name
        if name.endswith(".safetensors"):
            check_safetensors(path)
        elif name.endswith(".json"):
            try:
                json.loads(path.read_bytes())
            except (UnicodeDecodeError, ValueError):
                raise _refuse(f"{name} is not JSON.") from None
        else:
            start = path.read_bytes()[:4]
            if start[:2] in _PICKLE_MAGIC or start == _ZIP_MAGIC:
                raise _refuse(f"{name} is a pickle file.")
    return found


def copy_output(folder: Path, found: Found, target: Path) -> None:
    """Copies the checked files, and nothing else, into the folder of the result."""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for name in found.files:
        shutil.copyfile(folder / name, target / name, follow_symlinks=False)
