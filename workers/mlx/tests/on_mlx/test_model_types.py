"""The engine says before a launch which models MLX-LM can load. It has no MLX-LM, but a list."""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found"

from __future__ import annotations

import ast
import runpy
from importlib import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[4]
LIST = ROOT / "engine" / "nx_engine" / "modules" / "training" / "mlx_models.py"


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
    # A worker imports nothing from the engine except its contract, so this reads the file.
    ours = runpy.run_path(str(LIST))
    assert metadata.version("mlx-lm") == ours["VERSION"]
    assert sorted(found) == sorted(ours["MODEL_TYPES"])
