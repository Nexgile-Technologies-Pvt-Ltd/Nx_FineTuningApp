"""Writes `data/model_types.json`: the kinds of model that the training software can load.

For whoever changes the version of Transformers in `workers/trainer`, not for the app:

    uv run --package nx-engine python -m nx_engine.modules.catalogue.model_types <wheel>

`<wheel>` is the file of Transformers in that version. It is only read, and nothing in it runs.
"""

from __future__ import annotations

import ast
import json
import sys
import zipfile
from pathlib import Path

RESULT = Path(__file__).parent / "data" / "model_types.json"
_FOLDER = "transformers/models/auto/"
_CONFIGS = "CONFIG_MAPPING_NAMES"
_WRITERS = (
    "MODEL_FOR_CAUSAL_LM_MAPPING_NAMES",
    "MODEL_FOR_IMAGE_TEXT_TO_TEXT_MAPPING_NAMES",
    "MODEL_FOR_MULTIMODAL_LM_MAPPING_NAMES",
)


def names_in(source: str, table: str) -> set[str]:
    """The keys of a table such as `CONFIG_MAPPING_NAMES`, wherever the file adds to it."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        added: ast.expr | None = None
        if isinstance(node, ast.Assign) and _named(node.targets[0], table):
            added = node.value
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and _named(node.func.value, table)
        ):
            added = node
        if added is not None:
            for part in ast.walk(added):
                if isinstance(part, ast.Tuple) and len(part.elts) == 2:
                    found |= _text(part.elts[0])
                elif isinstance(part, ast.Dict):
                    for key in part.keys:
                        found |= _text(key)
    return found


def _named(node: ast.expr, table: str) -> bool:
    return isinstance(node, ast.Name) and node.id == table


def _text(node: ast.expr | None) -> set[str]:
    is_text = isinstance(node, ast.Constant) and isinstance(node.value, str)
    return {node.value} if is_text else set()  # type: ignore[union-attr, arg-type]


def main(wheel: str) -> None:
    with zipfile.ZipFile(wheel) as archive:
        configs = archive.read(f"{_FOLDER}auto_mappings.py").decode()
        configs_too = archive.read(f"{_FOLDER}configuration_auto.py").decode()
        models = archive.read(f"{_FOLDER}modeling_auto.py").decode()
    types = names_in(configs, _CONFIGS) | names_in(configs_too, _CONFIGS)
    writers = set().union(*(names_in(models, table) for table in _WRITERS)) & types
    data = {
        "transformers": Path(wheel).name.split("-")[1],
        "write_text": sorted(writers),
        "others": sorted(types - writers),
    }
    RESULT.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
