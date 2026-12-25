"""Runs a converter of llama.cpp with the Python of the add-on pack.

    <pack python> -I convert.py <pack>/convert/convert_hf_to_gguf.py <its arguments>

The converters of llama.cpp ask `transformers` to run code from the model's folder for some
models, and read pickle files when there are no safetensors. Neither may ever happen here,
so both are closed before the converter starts. It needs only the pack."""

from __future__ import annotations

import importlib
import runpy
import sys
from pathlib import Path
from typing import Any, NoReturn

REFUSED = "nx-refused:"
"""The engine looks for this mark in the log."""


def refuse_code(*args: object, **settings: object) -> NoReturn:
    raise RuntimeError(f"{REFUSED} code")


def refuse_pickle(*args: object, **settings: object) -> NoReturn:
    raise RuntimeError(f"{REFUSED} pickle")


def without_code(
    trust: object, name: object, has_local: bool, *rest: object, **more: object
) -> Any:
    """Stands in for `resolve_trust_remote_code`: use the library's own class, or stop."""
    return False if has_local else refuse_code()


def close_doors() -> None:
    # Before anything else is imported from `transformers`, because its other files copy these names.
    remote: Any = importlib.import_module("transformers.dynamic_module_utils")
    remote.resolve_trust_remote_code = without_code
    remote.get_class_from_dynamic_module = refuse_code
    remote.get_cached_module_file = refuse_code
    torch: Any = importlib.import_module("torch")
    torch.load = refuse_pickle


def main() -> None:
    converter = Path(sys.argv[1])
    sys.argv = sys.argv[1:]
    # `-I` leaves this folder out, and the converter imports its neighbours.
    sys.path.insert(0, str(converter.parent))
    close_doors()
    runpy.run_path(str(converter), run_name="__main__")


if __name__ == "__main__":
    main()
