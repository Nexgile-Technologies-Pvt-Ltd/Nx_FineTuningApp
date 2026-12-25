"""The engine says before a launch which models MLX-LM can load. It has no MLX-LM, but a list."""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found"

from __future__ import annotations

import ast
from importlib import metadata
from pathlib import Path

import pytest
from nx_engine.modules.training.mlx_models import MODEL_TYPES, VERSION


def test_the_list_of_the_engine_is_the_one_of_the_installed_version() -> None:
    pytest.importorskip("mlx_lm", reason="needs the environment of the worker")
    import mlx_lm.models
    import mlx_lm.utils

    found = set(mlx_lm.utils.MODEL_REMAPPING)
    for file in Path(next(iter(mlx_lm.models.__path__))).glob("*.py"):
        code = ast.parse(file.read_text(encoding="utf-8"))
        names = {part.name for part in code.body if isinstance(part, ast.ClassDef)}
        for part in code.body:
            if isinstance(part, ast.ImportFrom):
                names |= {alias.asname or alias.name for alias in part.names}
        if names >= {"Model", "ModelArgs"}:
            found.add(file.stem)
    assert metadata.version("mlx-lm") == VERSION
    assert sorted(found) == sorted(MODEL_TYPES)
